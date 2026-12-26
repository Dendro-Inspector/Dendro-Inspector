"""Compare two sets of stored answers on exactly the same labelled cases."""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dendro_inspector.evaluation.coverage_report import collect_paths, grade_stored
from dendro_inspector.evaluation.label_scoring import (
    Grade,
    Outcome,
    ReferenceLabel,
    summarise_grades,
)
from dendro_inspector.evaluation.trace_replay import record_from_payload
from dendro_inspector.knowledge.loader import KnowledgeBase
from dendro_inspector.schemas.investigation import StopReason


@dataclass(frozen=True, slots=True)
class _Run:
    grade: Grade | None
    image_hash: str | None
    cost: dict[str, int | float | None]


def _cost(trace: Mapping[str, Any]) -> dict[str, int | float | None]:
    """Keep missing accounting distinct from a measured zero, including legacy traces.

    A number that leaves out a call or an attempt makes the run look cheaper than it was, so
    it counts as missing too.
    """

    def measured(value: object) -> int | float | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, int | float) and value >= 0 and math.isfinite(value):
            return value
        return None

    totals: dict[str, int | float | None] = {
        "requests": None,
        "tokens": None,
        "duration_ms": measured(trace.get("duration_ms")),
        "reported_cost_usd": None,
    }
    events = trace.get("events")
    if (
        not isinstance(events, list)
        or not events
        or not all(
            isinstance(event, dict) and isinstance(event.get("provider_calls"), list)
            for event in events
        )
    ):
        return totals
    calls = [call for event in events for call in event["provider_calls"]]
    if not all(isinstance(call, dict) for call in calls):
        return totals
    rounds = trace.get("investigations")
    if (
        isinstance(rounds, list)
        and any(
            isinstance(row, dict) and row.get("stop_reason") == StopReason.PROVIDER_FAILED
            for row in rounds
        )
        and not any(call.get("failure") for call in calls)
    ):
        # Before trace schema 8 a call that failed left no record, and this run went on after one.
        return totals

    def used(call: Mapping[str, Any], counter: str) -> int | float | None:
        partial = call.get("incomplete_usage")
        if isinstance(partial, list):
            return None if counter in partial else measured(call.get(counter))
        # An older trace does not say whether each attempt of a call reported the counter.
        return None if (measured(call.get("attempts")) or 1) > 1 else measured(call.get(counter))

    def total(amounts: Iterable[int | float | None]) -> int | float | None:
        count: int | float = 0
        for amount in amounts:
            if amount is None:
                return None
            count += amount
        return count

    totals["requests"] = total(measured(call.get("attempts", 1)) for call in calls)
    totals["tokens"] = total(
        used(call, counter) for call in calls for counter in ("input_tokens", "output_tokens")
    )
    totals["reported_cost_usd"] = total(used(call, "reported_cost_usd") for call in calls)
    return totals


def _index(
    path: Path, labels: Mapping[str, ReferenceLabel], knowledge: KnowledgeBase
) -> dict[str, _Run]:
    runs = {}
    for source in collect_paths([path]):
        try:
            payload = json.loads(source.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ValueError(f"Cannot read {source}: {exc}") from exc
        if not isinstance(payload, dict):
            continue
        if "arm" in payload and "case_id" in payload:
            # In a hybrid record the graph trace can cover just the last stage.
            raise ValueError(f"Use the {payload['arm']} evaluator for {source}")
        if (
            "trace" in payload
            and "result" not in payload
            and ("response" in payload or "error" in payload)
        ):
            # Direct inspect --json emits either an answer or a partial trace on failure.
            payload = {**payload, "result": payload}
        result = payload.get("result") or {}
        if not isinstance(result, dict):
            if "exit_code" not in payload:
                continue
            raise ValueError(f"invalid batch result in {source}")
        trace = result.get("trace") or {}
        response = result.get("response") or {}
        if not isinstance(trace, dict) or not isinstance(response, dict):
            raise ValueError(f"invalid trace or response in {source}")
        decisions = response.get("decisions") or []
        if not isinstance(decisions, list) or any(not isinstance(row, dict) for row in decisions):
            raise ValueError(f"invalid decisions in {source}")
        record = record_from_payload(payload, source)
        if record is None and "exit_code" not in payload and "error" not in result:
            continue
        ids = [row["case_id"] for row in (payload, trace, response) if "case_id" in row]
        if not ids or any(not isinstance(case, str) or not case.strip() for case in ids):
            raise ValueError(f"missing case ID in {source}")
        case = ids[0]
        if any(other != case for other in ids):
            raise ValueError(f"conflicting case IDs in {source}")
        if case in runs:
            raise ValueError(f"duplicate case ID {case!r} in {path}. Compare one run at a time.")
        if not record or not record.decisions or payload.get("exit_code", 0) != 0:
            runs[case] = _Run(None, None, {})
            continue
        _, _, grade = grade_stored(record, knowledge, labels.get(case))
        image_hash = (payload.get("dataset") or {}).get("sha256")
        runs[case] = _Run(grade, image_hash, _cost(record.trace))
    return runs


def compare(
    baseline: Path, trial: Path, labels: Mapping[str, ReferenceLabel], knowledge: KnowledgeBase
) -> dict[str, Any]:
    """Pair once by case ID. Missing answers and unresolved targets cannot count as gains."""
    before = _index(baseline, labels, knowledge)
    after = _index(trial, labels, knowledge)
    excluded: dict[str, str] = {}
    pairs: dict[str, dict[str, str]] = {}
    id_only = []
    first = []
    second = []
    for case in sorted(before.keys() | after.keys()):
        if case not in before or case not in after:
            excluded[case] = "missing_baseline" if case not in before else "missing_trial"
            continue
        if case not in labels:
            excluded[case] = "missing_label"
            continue
        left, right = before[case].grade, after[case].grade
        if left is None or right is None:
            excluded[case] = "missing_decision"
            continue
        outcomes = (left.outcome, right.outcome)
        if Outcome.MISSING_TARGET in outcomes:
            excluded[case] = "missing_target"
            continue
        if Outcome.UNSCOPED in outcomes:
            excluded[case] = "unscoped"
            continue
        a_hash, b_hash = before[case].image_hash, after[case].image_hash
        if not a_hash or not b_hash:
            id_only.append(case)
        elif a_hash != b_hash:
            excluded[case] = "different_image"
            continue
        pairs[case] = {"baseline": left.outcome.value, "trial": right.outcome.value}
        first.append((case, left, labels[case]))
        second.append((case, right, labels[case]))

    def moved(outcome: Outcome, into: str) -> int:
        return sum(
            pair[into] == outcome and pair["baseline"] != pair["trial"] for pair in pairs.values()
        )

    cost = {}
    for metric in ("requests", "tokens", "duration_ms", "reported_cost_usd"):
        # Each metric has its own matched denominator. A missing token counter
        # does not throw out two good timings or bias one side towards zero.
        rows = [
            (a, b)
            for case in pairs
            if (a := before[case].cost[metric]) is not None
            and (b := after[case].cost[metric]) is not None
        ]
        cost[metric] = {
            "pairs": len(rows),
            "baseline": sum(a for a, _ in rows) if rows else None,
            "trial": sum(b for _, b in rows) if rows else None,
        }
    return {
        "baseline": summarise_grades(first),
        "trial": summarise_grades(second),
        "pairs": pairs,
        "excluded": excluded,
        "paired_by_id_only": id_only,
        "changes": {
            "correct_gained": moved(Outcome.CORRECT, "trial"),
            "correct_lost": moved(Outcome.CORRECT, "baseline"),
            "wrong_added": moved(Outcome.WRONG, "trial"),
            "wrong_removed": moved(Outcome.WRONG, "baseline"),
        },
        "cost": cost,
    }


def render_text(report: dict[str, Any]) -> str:
    changes = report["changes"]
    lines = [
        f"{len(report['pairs'])} paired cases, {len(report['excluded'])} excluded",
        f"Correct genus gained on {changes['correct_gained']}, lost on {changes['correct_lost']}",
        f"Wrong genus added on {changes['wrong_added']}, removed on {changes['wrong_removed']}",
    ]
    for side in ("baseline", "trial"):
        overall = report[side]["all"]
        wrong = overall["outcomes"].get("wrong", 0)
        named = overall["names_with_known_reference_genus"]
        unknown = report[side]["indeterminate_genus"]
        accuracy = f"{wrong}/{named} wrong genus" if named else "no gradable genus names"
        lines.append(f"{side}  {accuracy}")
        if unknown["records"]:
            lines.append(
                f"  genus offered on {unknown['genus_offered']}/{unknown['records']} "
                "indeterminate cases"
            )
    if report["paired_by_id_only"]:
        lines.append(f"{len(report['paired_by_id_only'])} paired by ID without both image hashes")
    for metric, totals in report["cost"].items():
        if totals["pairs"]:
            lines.append(
                f"{metric}  {totals['baseline']} -> {totals['trial']} over {totals['pairs']} pairs"
            )
    lines.extend(f"Excluded {case} ({reason})" for case, reason in report["excluded"].items())
    return "\n".join(lines)
