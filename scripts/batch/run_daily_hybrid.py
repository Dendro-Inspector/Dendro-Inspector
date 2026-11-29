"""Daily hybrid cascade on AKS: Pl@ntNet, then the cards, then one Deep arm, on a labelled set.

The control function starts one Job per Deep arm and day (timers after Pl@ntNet's 00:00 UTC
quota reset), each with its pod's routes set for the arm: Foundry from the live ConfigMap,
Vibe through the agent bridge. This script runs scripts/eval/hybrid.py (the evaluation-only
cascade, dendro_inspector.evaluation.hybrid) over the dataset's units in an order seeded by
the day, then grades the run against the dataset's labels.

Pl@ntNet: one request per photograph. Replies are kept by photograph hash in
RESULTS_DIR/_hybrid/plantnet-cache/ and reused, so a photograph is identified once: the
second arm of a day, and later days on the same photographs, spend nothing. The service's
daily quota (500 identifications on the free plan) is the hard stop: a refusal (HTTP 429)
ends the run, leaves the remaining units not run, and is recorded.

Output, per run: RESULTS_DIR/_hybrid/<RUN_ID>/ (cases/, plan.json, plantnet/, labels.json,
report.json, daily.json), and one line in RESULTS_DIR/_daily/hybrid-history.jsonl. The folder
name starts with "_" so the results archive, which reads <run>/cases/ into Azure SQL as
inspection records, leaves these records alone; report.json grades them with the graph's
scorer.

Dataset, RESULTS_DIR/_datasets/<HYBRID_DATASET>/units.json, with neutral names (no genus in
any path: an agent bridge's prompt can carry photo paths):
    [{"unit_id": "u01", "genus": "acer", "field_context": false,
      "photos": [{"file": "u01/photo-1.jpg", "sha256": "<hex>"}, ...]}, ...]

Environment:
    RUN_ID               hd<yyyymmdd>-<arm> (set by the control function)
    RESULTS_DIR          default /results
    HYBRID_DATASET       directory under _datasets (default hybrid-known)
    HYBRID_ARM           foundry | vibe; recorded (the models come from the pod's routes)
    HYBRID_MAX_UNITS     0 = every unit (default), else the first N in the day's order
    HYBRID_STAGES        default fast,verify,deep
    HYBRID_CONCURRENCY   default 1
    PLANTNET_API_KEY     from the dendro-plantnet secret
"""

from __future__ import annotations

import json
import os
import random
import re
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HYBRID = Path(__file__).resolve().parents[1] / "eval" / "hybrid.py"
RUN_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
UNIT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,60}$")
SAFE_FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,200}$")
ARMS = ("foundry", "vibe")


def load_units(dataset: Path) -> list[dict[str, Any]]:
    """The dataset's units, checked: usable IDs and file names, 1-12 photographs, a genus."""
    units: list[dict[str, Any]] = json.loads((dataset / "units.json").read_text(encoding="utf-8"))
    for unit in units:
        if not UNIT_ID.fullmatch(str(unit.get("unit_id", ""))):
            raise ValueError(f"unusable unit id: {unit.get('unit_id')!r}")
        if not 1 <= len(unit.get("photos") or ()) <= 12:
            raise ValueError(f"{unit['unit_id']}: 1-12 photos")
        for photo in unit["photos"]:
            if not SAFE_FILE.fullmatch(photo["file"]) or ".." in photo["file"]:
                raise ValueError(f"{unit['unit_id']}: unusable file {photo['file']!r}")
    return units


def unit_order(units: list[dict[str, Any]], day: str) -> list[dict[str, Any]]:
    """Every unit, in an order seeded by the day (both arms of a day see the same order)."""
    order = sorted(units, key=lambda unit: str(unit["unit_id"]))
    random.Random(f"hybrid:{day}").shuffle(order)
    return order


def units_file(dataset: Path, units: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The units in hybrid.py's --units form: absolute paths, each with its SHA-256."""
    return [
        {
            "unit_id": unit["unit_id"],
            "field_context": unit.get("field_context") is True,
            "photos": [
                {"path": str(dataset / photo["file"]), "sha256": photo["sha256"]}
                for photo in unit["photos"]
            ],
        }
        for unit in units
    ]


def history_line(
    report: dict[str, Any], *, day: str, run_id: str, arm: str, dataset: str, exit_code: int
) -> dict[str, Any]:
    """One line of _daily/hybrid-history.jsonl from the run's report.json."""
    rows = report.get("units") or []
    tokens: dict[str, int] = {}
    for row in rows:
        for stage in ("verify", "deep"):
            for key, value in (row.get(f"{stage}_usage") or {}).items():
                tokens[f"{stage}_{key}"] = tokens.get(f"{stage}_{key}", 0) + int(value)
    return {
        "day": day,
        "run_id": run_id,
        "arm": arm,
        "dataset": dataset,
        "exit_code": exit_code,
        "stopped_on_quota": exit_code == 5,
        "units": len(rows),
        "states": {
            state: sum(row.get("state") == state for row in rows)
            for state in ("decided", "failed", "not_run")
        },
        "overall": report.get("overall") or {},
        "by_final_stage": report.get("by_final_stage") or {},
        "plantnet_sent": sum(int(row.get("plantnet_requests") or 0) for row in rows),
        "plantnet_reused": sum(int(row.get("plantnet_reused") or 0) for row in rows),
        "tokens": tokens,
        "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }


def main(env: dict[str, str]) -> int:
    run_id = env["RUN_ID"]
    if not RUN_ID.fullmatch(run_id):
        raise ValueError(f"unusable RUN_ID {run_id!r}")
    arm = env.get("HYBRID_ARM", "foundry")
    if arm not in ARMS:
        raise ValueError(f"HYBRID_ARM must be one of {', '.join(ARMS)}")
    results = Path(env.get("RESULTS_DIR", "/results"))
    name = env.get("HYBRID_DATASET", "hybrid-known")
    dataset = results / "_datasets" / name
    day = datetime.now(UTC).strftime("%Y%m%d")
    units = unit_order(load_units(dataset), day)
    if (cap := int(env.get("HYBRID_MAX_UNITS", "0") or 0)) > 0:
        units = units[:cap]
    base = results / "_hybrid"
    out = base / run_id
    out.mkdir(parents=True, exist_ok=True)
    spec = Path(tempfile.gettempdir()) / f"{run_id}-units.json"  # /tmp in the pod
    spec.write_text(json.dumps(units_file(dataset, units)), encoding="utf-8")
    labels = out / "labels.json"
    labels.write_text(json.dumps({u["unit_id"]: u.get("genus") for u in units}), encoding="utf-8")
    print(f"{run_id}: {arm} arm, {len(units)} units of {name}, day {day}", flush=True)

    command = [
        sys.executable,
        str(HYBRID),
        "--units",
        str(spec),
        "--out",
        str(out),
        "--plantnet-cache",
        str(base / "plantnet-cache"),
        "--stages",
        env.get("HYBRID_STAGES", "fast,verify,deep"),
        "--concurrency",
        env.get("HYBRID_CONCURRENCY", "1"),
    ]
    exit_code = subprocess.run(command, check=False).returncode
    print(f"{run_id}: cascade exit {exit_code}", flush=True)
    subprocess.run(
        [sys.executable, str(HYBRID), "--report", str(out), "--labels", str(labels)], check=False
    )
    report_path = out / "report.json"
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else {}
    line = history_line(report, day=day, run_id=run_id, arm=arm, dataset=name, exit_code=exit_code)
    (out / "daily.json").write_text(json.dumps(line, indent=1) + "\n", encoding="utf-8")
    history = results / "_daily" / "hybrid-history.jsonl"
    history.parent.mkdir(parents=True, exist_ok=True)
    with history.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(line) + "\n")
    print(json.dumps(line), flush=True)
    # A quota stop (5) or a failed unit (4) is recorded, not a failed Job: the day is done.
    return 0 if exit_code in (0, 4, 5) else exit_code


if __name__ == "__main__":
    try:
        sys.exit(main(dict(os.environ)))
    except (KeyError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
