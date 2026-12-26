"""Two stored runs must be graded on the same cases, including withheld answers."""

from __future__ import annotations

import json
from typing import Any

import pytest
from typer.testing import CliRunner

from dendro_inspector.cli import app
from dendro_inspector.evaluation import compare_runs
from dendro_inspector.evaluation.label_scoring import ReferenceLabel


def _record(folder, case, *names, tokens=10, attempts=1, filename=None):
    folder.mkdir(exist_ok=True)
    decisions = [
        {
            "subject_id": f"tree-{index}",
            "selected_taxon": name,
            "resolution": "genus" if name else "unknown",
        }
        for index, name in enumerate(names, 1)
    ]
    call = {"attempts": attempts, "input_tokens": tokens, "output_tokens": 5}
    trace = {
        "case_id": case,
        "evidence_observations": [],
        "events": [{"provider_calls": [call]}],
        "duration_ms": 42.5,
    }
    payload = {"case_id": case, "result": {"trace": trace, "response": {"decisions": decisions}}}
    (folder / (filename or f"{case}.full.json")).write_text(json.dumps(payload), encoding="utf-8")


def test_pair_by_case_across_filenames_and_count_changes_in_both_directions(tmp_path, knowledge):
    base, trial = tmp_path / "a", tmp_path / "b"
    for case, before, after in [
        ("recovered", None, "fagus"),
        ("lost", "fagus", "betula"),
        ("withdrawn", "acer", None),
        ("same", "fagus", "fagus"),
    ]:
        _record(base, case, before)
        _record(trial, case, after, filename=f"result-{case}.json", attempts=2)
    labels = {case: ReferenceLabel("fagus") for case in ("same", "lost", "recovered", "withdrawn")}
    report = compare_runs.compare(base, trial, labels, knowledge)
    assert list(report["pairs"]) == sorted(labels)
    assert report["changes"] == {
        "correct_gained": 1,
        "correct_lost": 1,
        "wrong_added": 1,
        "wrong_removed": 1,
    }
    assert report["pairs"]["lost"] == {"baseline": "correct", "trial": "wrong"}
    assert report["baseline"]["all"]["wrong_genus_rate"] == 0.333
    assert report["trial"]["all"]["names_with_known_reference_genus"] == 3
    assert report["cost"]["requests"] == {"pairs": 4, "baseline": 4, "trial": 8}
    assert report["cost"]["duration_ms"]["trial"] == 170


def test_pair_exclusions_and_indeterminate_labels_are_explicit(tmp_path, knowledge):
    base, trial = tmp_path / "a", tmp_path / "b"
    _record(base, "only-a", "fagus")
    _record(trial, "only-b", "fagus")
    for folder in (base, trial):
        _record(folder, "unlabelled", "fagus")
        _record(folder, "different", "fagus", "betula")
        _record(folder, "no-target", "acer")
        _record(folder, "empty")
    _record(base, "unknown", None, tokens=None)
    _record(trial, "unknown", "betula")
    labels = {k: ReferenceLabel("fagus") for k in ("only-a", "only-b", "different", "empty")}
    labels["no-target"] = ReferenceLabel("acer", target_subject_ids=("other",))
    labels["unknown"] = ReferenceLabel(None)
    report = compare_runs.compare(base, trial, labels, knowledge)
    assert report["excluded"] == {
        "different": "unscoped",
        "empty": "missing_decision",
        "no-target": "missing_target",
        "only-a": "missing_trial",
        "only-b": "missing_baseline",
        "unlabelled": "missing_label",
    }
    assert report["pairs"] == {"unknown": {"baseline": "no_name", "trial": "unsupported_genus"}}
    assert report["trial"]["all"]["wrong_genus_rate"] is None
    assert report["trial"]["indeterminate_genus"]["genus_offered"] == 1
    assert report["cost"]["tokens"] == {"pairs": 0, "baseline": None, "trial": None}


def test_duplicate_case_never_silently_picks_a_winner(tmp_path, knowledge):
    _record(tmp_path, "case", "fagus")
    _record(tmp_path, "case", "acer", filename="other.json")
    with pytest.raises(ValueError, match="duplicate case"):
        compare_runs.compare(tmp_path, tmp_path, {"case": ReferenceLabel("acer")}, knowledge)


def test_cli_uses_declared_subject_and_reports_incomplete_pairs(tmp_path):
    base, trial = tmp_path / "a", tmp_path / "b"
    _record(base, "mixed", "acer", "fagus")
    _record(trial, "mixed", "betula", "acer")
    labels, out = tmp_path / "labels.json", tmp_path / "compared.json"
    labels.write_text('{"mixed": {"genus":"acer","target_subject_ids":["tree-2"]}}')
    command = [
        "compare-runs",
        str(base),
        str(trial),
        "--labels",
        str(labels),
        "--json-out",
        str(out),
    ]
    result = CliRunner().invoke(app, command)
    assert result.exit_code == 0, result.output
    assert "1 paired" in result.output
    payload = json.loads(out.read_text())
    assert payload["pairs"]["mixed"] == {"baseline": "wrong", "trial": "correct"}
    assert payload["cost"]["tokens"] == {"pairs": 1, "baseline": 15, "trial": 15}
    labels.write_text('{"missing":"acer"}')
    result = CliRunner().invoke(app, command)
    assert result.exit_code == 1
    assert "0 paired" in result.output
    assert json.loads(out.read_text())["excluded"] == {"mixed": "missing_label"}


def test_a_batch_reusing_a_case_id_for_a_different_image_cannot_claim_a_gain(tmp_path, knowledge):
    base, trial = tmp_path / "a", tmp_path / "b"
    for folder, digest, name in ((base, "a", None), (trial, "b", "fagus")):
        _record(folder, "reused", name)
        path = folder / "reused.full.json"
        payload = json.loads(path.read_text())
        payload["dataset"] = {"sha256": digest * 64}
        path.write_text(json.dumps(payload))
        (folder / "failed.json").write_text('{"case_id": "failed", "exit_code": 1}')
    labels = {case: ReferenceLabel("fagus") for case in ("reused", "failed")}
    report = compare_runs.compare(base, trial, labels, knowledge)
    assert report["excluded"] == {"reused": "different_image", "failed": "missing_decision"}
    assert report["changes"]["correct_gained"] == 0
    assert not report["pairs"]


def test_a_filename_is_not_a_case_identifier(tmp_path, knowledge):
    _record(tmp_path, "case", "fagus")
    path = tmp_path / "case.full.json"
    payload = json.loads(path.read_text())
    del payload["case_id"]
    del payload["result"]["trace"]["case_id"]
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="missing case ID"):
        compare_runs.compare(tmp_path, tmp_path, {"case": ReferenceLabel("fagus")}, knowledge)


@pytest.mark.parametrize("arm", ["hybrid", "model_alone", "validated"])
def test_experiment_arms_cannot_be_misread_as_the_total_cost_of_a_graph_run(
    tmp_path, arm, knowledge
):
    _record(tmp_path, "case", "acer")
    path = tmp_path / "case.full.json"
    path.write_text(json.dumps({"arm": arm, **json.loads(path.read_text())}))
    with pytest.raises(ValueError, match=arm):
        compare_runs.compare(tmp_path, tmp_path, {"case": ReferenceLabel("acer")}, knowledge)


def test_missing_usage_does_not_remove_an_answer_or_zero_fill_an_unreported_cost(
    tmp_path, knowledge
):
    base, trial = tmp_path / "a", tmp_path / "b"
    for case in ("old", "measured"):
        _record(base, case, "acer")
        _record(trial, case, "acer")
    old = trial / "old.full.json"
    payload = json.loads(old.read_text())
    payload["result"]["trace"].pop("events")
    old.write_text(json.dumps(payload))
    labels = {case: ReferenceLabel("acer") for case in ("old", "measured")}
    report = compare_runs.compare(base, trial, labels, knowledge)
    assert report["paired_by_id_only"] == ["measured", "old"]
    assert report["cost"]["tokens"] == {"pairs": 1, "baseline": 15, "trial": 15}
    assert report["cost"]["duration_ms"]["pairs"] == 2
    assert report["baseline"]["all"]["records"] == 2


def test_direct_inspect_json_pairs_with_batch_and_checks_response_identity(tmp_path, knowledge):
    _record(tmp_path, "case", "acer")
    batch = tmp_path / "case.full.json"
    direct = tmp_path / "answer.json"
    result = json.loads(batch.read_text())["result"]
    result["response"]["case_id"] = "case"
    direct.write_text(json.dumps(result))
    labels = {"case": ReferenceLabel("acer")}
    report = compare_runs.compare(batch, direct, labels, knowledge)
    assert report["pairs"]["case"] == {"baseline": "correct", "trial": "correct"}
    result["response"]["case_id"] = "unrelated"
    direct.write_text(json.dumps(result))
    with pytest.raises(ValueError, match="conflicting case IDs"):
        compare_runs.compare(batch, direct, labels, knowledge)


def test_direct_failures_stay_in_the_report_even_when_both_runs_failed(tmp_path, knowledge):
    base, trial = tmp_path / "a", tmp_path / "b"
    _record(base, "one", "fagus")
    trial.mkdir()
    for folder, case in ((base, "both"), (trial, "both"), (trial, "one")):
        failure = {"trace": {"case_id": case}, "error": {"type": "TimeoutError"}}
        (folder / f"{case}.json").write_text(json.dumps(failure))
    labels = {case: ReferenceLabel("fagus") for case in ("one", "both")}
    report = compare_runs.compare(base, trial, labels, knowledge)
    assert report["excluded"] == {"both": "missing_decision", "one": "missing_decision"}
    assert not report["pairs"]


def test_costs_require_complete_accounting_on_both_sides(tmp_path, knowledge):
    _record(tmp_path, "sample", "acer")
    base = tmp_path / "sample.full.json"
    trial = tmp_path / "trial.json"
    payload = json.loads(base.read_text())
    events = payload["result"]["trace"]["events"]
    call = events[0]["provider_calls"][0]
    call["reported_cost_usd"] = 0.25
    base.write_text(json.dumps(payload))
    call.update(reported_cost_usd=0.125, attempts=None)
    trial.write_text(json.dumps(payload))
    labels = {"sample": ReferenceLabel("acer")}
    cost = compare_runs.compare(base, trial, labels, knowledge)["cost"]
    assert cost["reported_cost_usd"] == {"pairs": 1, "baseline": 0.25, "trial": 0.125}
    assert cost["requests"]["pairs"] == 0
    assert cost["tokens"]["pairs"] == 1
    events.append({"provider_calls": [None]})
    trial.write_text(json.dumps(payload))
    incomplete = compare_runs.compare(base, trial, labels, knowledge)["cost"]
    assert incomplete["reported_cost_usd"]["pairs"] == 0
    assert incomplete["tokens"]["pairs"] == 0
    assert incomplete["duration_ms"]["pairs"] == 1


_CALL = {"attempts": 1, "input_tokens": 10, "output_tokens": 5, "reported_cost_usd": 0.5}
#: The same call as recorded since trace schema 8, which also records one that failed.
_ANSWERED: dict[str, Any] = {**_CALL, "failure": None, "incomplete_usage": []}
_FAILED = {**_ANSWERED, "failure": "ProviderUnavailableError"}
_SILENT = dict.fromkeys(("input_tokens", "output_tokens", "reported_cost_usd"))


@pytest.mark.parametrize(
    ("second", "stopped", "requests", "tokens", "cost"),
    [
        ({**_ANSWERED, "attempts": 2}, None, 3, 30, 1.0),
        ({**_ANSWERED, "attempts": 2, "incomplete_usage": ["output_tokens"]}, None, 3, None, 1.0),
        (
            {**_ANSWERED, "attempts": 2, "incomplete_usage": ["cached_input_tokens"]},
            None,
            3,
            30,
            1.0,
        ),
        (_FAILED, "provider_failed", 2, 30, 1.0),
        ({**_FAILED, **_SILENT}, "provider_failed", 2, None, None),
        # Before schema 8: a call that failed is missing, and one attempt may hide another.
        (_CALL, "provider_failed", None, None, None),
        (_CALL, "unusable_response", 2, 30, 1.0),
        ({**_CALL, "attempts": 2}, None, 3, None, None),
    ],
)
def test_a_number_that_leaves_out_a_call_or_an_attempt_is_not_a_total(
    tmp_path, knowledge, second, stopped, requests, tokens, cost
):
    _record(tmp_path, "sample", "acer")
    path = tmp_path / "sample.full.json"
    payload = json.loads(path.read_text())
    first = _ANSWERED if "failure" in second else _CALL
    payload["result"]["trace"].update(
        events=[{"provider_calls": [first]}, {"provider_calls": [second]}],
        investigations=[{"round_index": 1, "stop_reason": stopped}],
    )
    path.write_text(json.dumps(payload))
    labels = {"sample": ReferenceLabel("acer")}
    report = compare_runs.compare(path, path, labels, knowledge)["cost"]
    totals = [report[metric]["trial"] for metric in ("requests", "tokens", "reported_cost_usd")]
    assert totals == [requests, tokens, cost]
    assert report["duration_ms"]["trial"] == 42.5


def test_the_report_prints_on_a_windows_console(tmp_path):
    """The code page of one has no arrow, and an error there would lose the whole report."""
    base, trial, labels = tmp_path / "a", tmp_path / "b", tmp_path / "labels.json"
    for folder in (base, trial):
        _record(folder, "sample", "acer")
    labels.write_text('{"sample": "acer"}')
    command = ["compare-runs", str(base), str(trial), "--labels", str(labels)]
    result = CliRunner(charset="cp1252").invoke(app, command)
    assert result.exit_code == 0, result.exception
    assert "requests  1 -> 1 over 1 pairs" in result.output
