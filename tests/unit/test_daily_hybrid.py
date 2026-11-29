"""The daily hybrid cascade on AKS: which units it runs, how it hands them to the cascade, and
what one day's history line records.

The cascade itself (scripts/eval/hybrid.py, dendro_inspector.evaluation.hybrid) is tested in
test_hybrid.py; this file covers the daily wrapper only, with no network and no model.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]


def _daily() -> ModuleType:
    path = REPO / "scripts" / "batch" / "run_daily_hybrid.py"
    spec = importlib.util.spec_from_file_location("_daily_hybrid", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


daily = _daily()


def _unit(unit_id: str, photos: int = 2, genus: str = "pinus") -> dict[str, Any]:
    return {
        "unit_id": unit_id,
        "genus": genus,
        "field_context": True,
        "photos": [
            {"file": f"{unit_id}/photo-{n}.jpg", "sha256": f"{n:064x}"}
            for n in range(1, photos + 1)
        ],
    }


def _write(dataset: Path, units: list[dict[str, Any]]) -> None:
    dataset.mkdir(parents=True, exist_ok=True)
    (dataset / "units.json").write_text(json.dumps(units), encoding="utf-8")


def test_the_wrapper_runs_the_cascade_script_shipped_beside_it():
    assert daily.HYBRID == REPO / "scripts" / "eval" / "hybrid.py"
    assert daily.HYBRID.is_file()


def test_units_are_checked_before_anything_runs(tmp_path):
    _write(tmp_path / "ok", [_unit("u01"), _unit("u02", photos=12)])
    assert [u["unit_id"] for u in daily.load_units(tmp_path / "ok")] == ["u01", "u02"]
    for bad in (
        _unit("../u01"),
        _unit("u01", photos=0),
        _unit("u01", photos=13),
        {**_unit("u01"), "photos": [{"file": "../escape.jpg", "sha256": "0" * 64}]},
    ):
        _write(tmp_path / "bad", [bad])
        with pytest.raises(ValueError):
            daily.load_units(tmp_path / "bad")


def test_the_order_is_every_unit_and_the_same_for_both_arms_of_a_day():
    units = [_unit(f"u{n:02d}") for n in range(1, 21)]
    first = daily.unit_order(units, "20261130")
    again = daily.unit_order(list(reversed(units)), "20261130")
    other = daily.unit_order(units, "20261201")
    assert [u["unit_id"] for u in first] == [u["unit_id"] for u in again]
    assert sorted(u["unit_id"] for u in first) == [u["unit_id"] for u in units]
    assert [u["unit_id"] for u in first] != [u["unit_id"] for u in other]


def test_the_cascade_gets_absolute_paths_with_their_hashes_and_no_label(tmp_path):
    [entry] = daily.units_file(tmp_path, [_unit("u07", photos=1, genus="betula")])
    assert entry == {
        "unit_id": "u07",
        "field_context": True,
        "photos": [{"path": str(tmp_path / "u07" / "photo-1.jpg"), "sha256": f"{1:064x}"}],
    }
    assert "genus" not in json.dumps(entry)


def test_a_history_line_sums_requests_and_tokens_and_marks_a_quota_stop():
    report = {
        "overall": {"correct": 2, "no_name": 1},
        "by_final_stage": {
            "fast": {"correct": 1},
            "verify": {"correct": 1},
            "deep": {"no_name": 1},
        },
        "units": [
            {"state": "decided", "plantnet_requests": 3, "plantnet_reused": 0},
            {
                "state": "decided",
                "plantnet_requests": 0,
                "plantnet_reused": 2,
                "verify_usage": {"calls": 2, "input_tokens": 100, "output_tokens": 10},
            },
            {
                "state": "decided",
                "plantnet_requests": 1,
                "plantnet_reused": 0,
                "verify_usage": {"calls": 2, "input_tokens": 50, "output_tokens": 5},
                "deep_usage": {"calls": 6, "input_tokens": 900, "output_tokens": 90},
            },
            {"state": "not_run"},
        ],
    }
    line = daily.history_line(
        report, day="20261130", run_id="hd20261130-f", arm="foundry", dataset="hk", exit_code=5
    )
    assert line["stopped_on_quota"] is True
    assert line["states"] == {"decided": 3, "failed": 0, "not_run": 1}
    assert (line["plantnet_sent"], line["plantnet_reused"]) == (4, 2)
    assert line["tokens"] == {
        "verify_calls": 4,
        "verify_input_tokens": 150,
        "verify_output_tokens": 15,
        "deep_calls": 6,
        "deep_input_tokens": 900,
        "deep_output_tokens": 90,
    }
    assert line["overall"] == {"correct": 2, "no_name": 1}


def test_an_unknown_arm_or_run_id_is_refused_before_anything_runs(tmp_path):
    env = {"RUN_ID": "hd20261130-f", "RESULTS_DIR": str(tmp_path), "HYBRID_ARM": "claude"}
    with pytest.raises(ValueError):
        daily.main(env)
    with pytest.raises(ValueError):
        daily.main({**env, "RUN_ID": "../x", "HYBRID_ARM": "vibe"})
