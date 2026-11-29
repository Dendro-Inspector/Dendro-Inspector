"""Run the hybrid cascade (evaluation only): Pl@ntNet, then the cards on the graph's evidence,
then the graph. See dendro_inspector.evaluation.hybrid for the rules.

Per unit, through the configured providers exactly as an inspection reaches them:

* Fast: one Pl@ntNet request per photograph (v2/identify/all, organs=auto, nb-results=5; a
  copy at most 1600 px on its long edge with no embedded metadata). The key is read from the
  environment variable named by ``--plantnet-key-env`` (default PLANTNET_API_KEY) at request
  time and is never written, printed or recorded. Each reply is kept in
  ``<out>/plantnet/<photo sha256>.json``; ``--plantnet-cache DIR`` reads earlier replies from
  ``DIR/<photo sha256>.json`` first and adds new replies there, so a photograph is never
  sent twice, also across runs that share the cache.
* Verify: the graph up to candidate generation on the primary model, then the card check.
* Deep: the full graph, as an unchanged inspection, on the configured models. Run the script
  once per Deep arm (e.g. Foundry, then Vibe) with a separate ``--out``; never merge arms.

Production settings are whatever the environment holds; this script changes none. Units as
for model_alone.py (``--manifest`` or ``--units``). Writes ``<out>/cases/<unit_id>.json`` for
every planned unit (decided, failed, or refused at setup). Resumable: a decided unit is kept
unless ``--force``; a failed one is tried again; a quota refusal (HTTP 429) stops the run and
leaves the remaining units not run.

``--replay DIR`` re-decides the Fast and Verify stages of every record offline.
``--report DIR --labels FILE`` grades every planned record (labels: JSON ``{unit_id: genus}``)
and prints the outcomes by the stage that answered, with Pl@ntNet requests and tokens.

Usage:
  hybrid.py (--manifest M [--release-only] | --units U) --out DIR
            [--threshold 0.7] [--floor 0.0] [--any-organism] [--stages fast,verify,deep]
            [--plantnet-cache DIR] [--plantnet-key-env NAME] [--concurrency 2] [--force]
            [unit_id ...]
  hybrid.py --replay DIR
  hybrid.py --report DIR --labels FILE
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import mimetypes
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# The arm M script's unit loader, so every arm reads units and photographs the same way.
from model_alone import ROOT, check_photos, commit_sha, load_units
from validated import case_id_for

PLANTNET_URL = "https://my-api.plantnet.org/v2/identify/all"


class PlantNetQuotaError(RuntimeError):
    """HTTP 429: the day's identifications are used up."""


def _prepared_jpeg(path: Path, max_edge: int) -> bytes:
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:
        msg = "the Fast stage needs Pillow: pip install '.[images]'"
        raise SystemExit(msg) from exc
    with Image.open(path) as im:
        img = ImageOps.exif_transpose(im).convert("RGB")
    img.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=92, subsampling=0)  # saved without EXIF
    return out.getvalue()


class PlantNet:
    """Pl@ntNet over HTTP, one photograph per request, with a reply cache by photo hash."""

    def __init__(self, *, key_env: str, out: Path, cache: Path | None, gate: asyncio.Lock) -> None:
        self.key_env = key_env
        self.out = out
        self.cache = cache
        self.gate = gate  # one request at a time: the service's "remaining" count lags
        self.sent = 0
        self.reused = 0

    def _cached(self, sha: str) -> dict[str, Any] | None:
        for folder in (self.out, self.cache):
            if folder is not None and (folder / f"{sha}.json").is_file():
                reply: dict[str, Any] = json.loads(
                    (folder / f"{sha}.json").read_text(encoding="utf-8")
                )
                return reply
        return None

    def _post(self, body: bytes, boundary: str) -> dict[str, Any]:
        key = os.environ.get(self.key_env)
        if not key:
            msg = f"environment variable {self.key_env} is not set"
            raise RuntimeError(msg)
        from dendro_inspector.evaluation.hybrid import PLANTNET_REQUEST

        query = urllib.parse.urlencode(
            {"api-key": key, "nb-results": PLANTNET_REQUEST["nb_results"], "lang": "en"}
        )
        request = urllib.request.Request(
            f"{PLANTNET_URL}?{query}",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                return {"http": response.status, "data": json.loads(response.read())}
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                raise PlantNetQuotaError("Pl@ntNet HTTP 429: quota exhausted") from None
            text = exc.read().decode("utf-8", errors="replace")
            try:
                data = json.loads(text)
            except ValueError:
                data = None
            if exc.code == 404 and data is not None:  # "Species not found": an answer
                return {"http": 404, "data": data}
            # The message names the status and the body, never the URL (which holds the key).
            raise RuntimeError(f"Pl@ntNet HTTP {exc.code}: {text[:300]}") from None

    async def identify(self, path: Path) -> dict[str, Any]:
        from dendro_inspector.evaluation.hybrid import PLANTNET_REQUEST

        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        cached = self._cached(sha)
        if cached is not None:
            self.reused += 1
            return {**cached, "cached": True}
        jpeg = _prepared_jpeg(path, int(PLANTNET_REQUEST["image_max_edge_px"]))
        boundary = uuid.uuid4().hex
        body = b"".join(
            [
                f'--{boundary}\r\nContent-Disposition: form-data; name="organs"\r\n\r\n'.encode(),
                str(PLANTNET_REQUEST["organs"]).encode(),
                f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="images"; '
                f'filename="photo.jpg"\r\nContent-Type: image/jpeg\r\n\r\n'.encode(),
                jpeg,
                f"\r\n--{boundary}--\r\n".encode(),
            ]
        )
        async with self.gate:
            reply = await asyncio.to_thread(self._post, body, boundary)
            self.sent += 1
        text = json.dumps(reply, ensure_ascii=False) + "\n"
        # The run's own copy, and the shared cache when one is given, so another run (a
        # second Deep arm the same day) reuses the reply instead of sending the photo again.
        for folder in (self.out, self.cache):
            if folder is None:
                continue
            folder.mkdir(parents=True, exist_ok=True)
            temp = folder / f"{sha}.{uuid.uuid4().hex}.writing"
            temp.write_text(text, encoding="utf-8")
            temp.replace(folder / f"{sha}.json")
        return reply


def _photo_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "missing"


def _knowledge() -> Any:
    from dendro_inspector.config import load_config
    from dendro_inspector.knowledge.loader import KnowledgeBase

    return KnowledgeBase(load_config().knowledge, root=ROOT)


def replay(directory: Path) -> int:
    from dendro_inspector.evaluation import hybrid

    knowledge = _knowledge()
    print(hybrid.progress(directory).line(), flush=True)
    summary = hybrid.replay_run(directory, knowledge)
    for name in summary.differing:
        print(f"{name}: replayed decisions differ from the record", flush=True)
    if not summary.checked:
        print(f"no hybrid record with a decision in {directory / 'cases'}: nothing was replayed")
    else:
        print(
            f"replayed {summary.checked} records: "
            f"{summary.checked - len(summary.differing)} identical, {len(summary.differing)} differ"
        )
    return summary.exit_code


def report(directory: Path, labels_path: Path) -> int:
    from dendro_inspector.evaluation import hybrid, validated
    from dendro_inspector.evaluation.label_scoring import ReferenceLabel

    knowledge = _knowledge()
    labels = {
        unit: ReferenceLabel(str(genus).lower())
        for unit, genus in json.loads(labels_path.read_text(encoding="utf-8")).items()
        if genus
    }
    records = validated.planned_records(directory).records
    summary = hybrid.report(records, labels, knowledge)
    print(hybrid.progress(directory).line())
    print("overall:", json.dumps(summary["overall"]))
    for stage, counts in sorted(summary["by_final_stage"].items()):
        print(f"  answered by {stage}: {json.dumps(counts)}")
    requests = sum(row.get("plantnet_requests") or 0 for row in summary["units"])
    reused = sum(row.get("plantnet_reused") or 0 for row in summary["units"])
    tokens: dict[str, int] = {}
    for row in summary["units"]:
        for stage in ("verify_usage", "deep_usage"):
            for key, value in (row.get(stage) or {}).items():
                tokens[f"{stage.removesuffix('_usage')}_{key}"] = (
                    tokens.get(f"{stage.removesuffix('_usage')}_{key}", 0) + value
                )
    print(f"Pl@ntNet requests sent: {requests}, replies reused: {reused}")
    print(f"tokens: {json.dumps(tokens)}")
    (directory / "report.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    return 0


async def run(args: argparse.Namespace) -> int:
    from dendro_inspector.config import Role, load_config
    from dendro_inspector.evaluation import hybrid
    from dendro_inspector.observability.identity import runtime_identity
    from dendro_inspector.prompts.library import load_domain_prompt, resolve_prompt_path
    from dendro_inspector.runner import build_context
    from dendro_inspector.schemas.input import CaseInput, ImageRef

    stages = tuple(hybrid.Stage(s.strip()) for s in args.stages.split(",") if s.strip())
    units = load_units(args, check=False)
    planned = [unit["unit_id"] for unit in units]
    if args.unit_ids:
        wanted = set(args.unit_ids)
        units = [unit for unit in units if unit["unit_id"] in wanted]
        missing = wanted - {unit["unit_id"] for unit in units}
        if missing:
            raise SystemExit(f"not in the unit list: {sorted(missing)}")
    out = args.out / "cases"
    out.mkdir(parents=True, exist_ok=True)

    config = load_config()
    domain = load_domain_prompt(resolve_prompt_path(ROOT, config.prompts.domain_prompt_path))
    # Inside the batch image there is no .git; the image records its commit in the env.
    sha = commit_sha() or os.environ.get("DENDRO_CODE_COMMIT_SHA") or None
    probe = build_context(config, root=ROOT, case_id="identity")
    primary = probe.providers.get(Role.PRIMARY)
    extractor = f"{primary.adapter_name}:{primary.model}"
    deep = ",".join(
        f"{role.value}={p.adapter_name}:{p.model}"
        for role in (Role.PRIMARY, Role.REVIEWER, Role.ARBITER)
        for p in [probe.providers.get(role)]
    )
    await probe.providers.aclose()
    settings = runtime_identity(config, root=ROOT)
    identity = hybrid.run_identity(
        code_commit_sha=sha,
        config_sha256=settings.config_sha256,
        knowledge_sha256=settings.knowledge_sha256,
        domain_prompt_sha256=domain.sha256,
        image_max_edge_px=config.graph.image_max_edge_px,
        extractor=extractor,
        deep=deep,
        threshold=args.threshold,
        floor=args.floor,
        one_organism=not args.any_organism,
        stages=stages,
    )

    todo, conflicts = [], []
    for unit in units:
        path = out / f"{unit['unit_id']}.json"
        if args.force or not hybrid.decided(path):
            todo.append(unit)
            continue
        differ = hybrid.resume_conflicts(
            json.loads(path.read_text(encoding="utf-8")),
            identity,
            photo_sha256=[_photo_sha256(p) for p in unit["photos"]],
            field_context=unit["field_context"],
        )
        from dendro_inspector.evaluation import validated

        action = validated.resume_action(differ)
        if action == "rerun":
            print(f"{unit['unit_id']}: {', '.join(differ)} changed since its record", flush=True)
            todo.append(unit)
        elif action == "refuse":
            conflicts.append(f"{unit['unit_id']}: {', '.join(differ)}")
    if conflicts:
        shown = "\n  ".join(conflicts[:10])
        raise SystemExit(
            f"{out} holds decided records from another run ({len(conflicts)} units):\n"
            f"  {shown}\nUse a new --out, or --force to run every unit again."
        )
    hybrid.write_plan(args.out, planned, identity)
    print(
        f"{len(units)} units, {len(todo)} to run, {args.concurrency} at a time; rules "
        f"v{hybrid.RULES_VERSION}; stages {','.join(s.value for s in stages)}; threshold "
        f"{args.threshold}; floor {args.floor}; one organism {not args.any_organism}; "
        f"deep {deep}",
        flush=True,
    )
    plantnet = PlantNet(
        key_env=args.plantnet_key_env,
        out=args.out / "plantnet",
        cache=args.plantnet_cache,
        gate=asyncio.Lock(),
    )
    gate = asyncio.Semaphore(max(1, args.concurrency))
    quota = asyncio.Event()
    failures = 0

    async def one(unit: dict[str, Any]) -> None:
        nonlocal failures
        async with gate:
            if quota.is_set():
                return  # left not run; the next run resumes it
            started = datetime.now(UTC).isoformat(timespec="seconds")
            target = out / f"{unit['unit_id']}.json"
            try:
                check_photos(unit)
                case_id = case_id_for(unit["unit_id"])
                photos = [
                    {"name": p.name, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                    for p in unit["photos"]
                ]
                case = CaseInput(
                    case_id=case_id,
                    images=tuple(
                        ImageRef(
                            image_id=f"img-{n}",
                            path=p,
                            media_type=mimetypes.guess_type(p.name)[0] or "image/jpeg",
                        )
                        for n, p in enumerate(unit["photos"], start=1)
                    ),
                    user_has_field_context=unit["field_context"],
                    metadata={"locale": "en"},
                )
            except Exception as exc:  # a unit that cannot start fails alone, with a record
                failures += 1
                stored = validated_setup_failure(unit["unit_id"], exc, started, sha)
                target.write_text(json.dumps(stored, indent=2) + "\n", encoding="utf-8")
                print(f"{unit['unit_id']}: SETUP FAILED {stored['error']}"[:300], flush=True)
                return

            def contexts(stage: hybrid.Stage) -> Any:
                return build_context(config, root=ROOT, case_id=f"{case_id}-{stage.value}")

            stored = await hybrid.run_unit(
                case,
                contexts,
                plantnet,
                unit_id=unit["unit_id"],
                photos=photos,
                field_context=unit["field_context"],
                code_commit_sha=sha,
                started_at=started,
                threshold=args.threshold,
                floor=args.floor,
                one_organism=not args.any_organism,
                stages=stages,
                identity=identity,
            )
            if "result" not in stored and "HTTP 429" in str(stored.get("error")):
                quota.set()  # no record: the unit stays not run, and resumes tomorrow
                print(f"{unit['unit_id']}: Pl@ntNet quota exhausted; stopping", flush=True)
                return
            target.write_text(
                json.dumps(stored, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            if "result" not in stored:
                failures += 1
                print(f"{unit['unit_id']}: FAILED {stored.get('error')}"[:300], flush=True)
                return
            arm = stored["result"][hybrid.ARM]
            said = "; ".join(
                f"{d['subject_id']}={d.get('selected_taxon') or 'abstained'}"
                for d in stored["result"]["response"]["decisions"]
            )
            print(
                f"{unit['unit_id']}: {arm['final_stage']}: {said}  "
                f"{arm['wall_seconds'].get('total')}s",
                flush=True,
            )

    await asyncio.gather(*(one(unit) for unit in todo))
    print(
        f"done: {failures} failed; Pl@ntNet {plantnet.sent} sent, {plantnet.reused} reused"
        + ("; stopped on the Pl@ntNet quota" if quota.is_set() else ""),
        flush=True,
    )
    print(hybrid.progress(args.out).line(), flush=True)
    return 5 if quota.is_set() else (4 if failures else 0)


def validated_setup_failure(unit_id: str, exc: Exception, started: str, sha: str | None) -> Any:
    from dendro_inspector.evaluation import hybrid, validated

    stored = validated.setup_failure(
        unit_id=unit_id,
        error=f"{type(exc).__name__}: {exc}"[:2000],
        started_at=started,
        code_commit_sha=sha,
    )
    stored["arm"] = hybrid.ARM
    return stored


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--manifest", type=Path, help="held-out manifest (YAML)")
    source.add_argument("--units", type=Path, help="JSON list of units")
    source.add_argument("--replay", type=Path, help="re-decide the records in DIR/cases")
    source.add_argument("--report", type=Path, help="grade the records in DIR/cases")
    parser.add_argument("--labels", type=Path, help="with --report: JSON {unit_id: genus}")
    parser.add_argument("--release-only", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--threshold", type=float, default=0.7)
    parser.add_argument("--floor", type=float, default=0.0)
    parser.add_argument("--any-organism", action="store_true")
    parser.add_argument("--stages", default="fast,verify,deep")
    parser.add_argument("--plantnet-cache", type=Path)
    parser.add_argument("--plantnet-key-env", default="PLANTNET_API_KEY")
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("unit_ids", nargs="*")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    if args.replay:
        return replay(args.replay)
    if args.report:
        if args.labels is None:
            parser.error("--report needs --labels")
        return report(args.report, args.labels)
    if args.out is None:
        parser.error("--out is required unless --replay or --report")
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
