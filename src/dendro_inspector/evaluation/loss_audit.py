"""``dendro loss-audit``: where stored runs lost a hypothesis or a piece of evidence.

Label-free by design. A label can say that an answer was wrong, not where the right one was
lost, and choosing repairs by a label is how a rule set gets fitted to its test photographs.
This reads what each run recorded and counts losses that are visible without knowing the
tree:

* a photograph no observation names, whether or not the extractor said why;
* a trusted reading or a whole photograph that a correction retry did not bring back;
* a hypothesis that was proposed and refused, or that the evidence opened and nobody weighed;
* a feature that would tell hypotheses apart, unread, although its organ was read on a photo;
* a name whose every distinguishing reading comes from one photograph of several;
* readings of one subject that cannot describe one tree.

None of these is an error by itself, and none is a reason to change a verdict. They say what
an investigation could have looked at. Hypotheses are judged by today's cards, so one record
can count differently after a card changes.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any

from dendro_inspector.evaluation.coverage_report import collect_paths
from dendro_inspector.evaluation.trace_replay import (
    ReplayUnavailableError,
    StoredRecord,
    evidence_history_from_trace,
    investigations_from_trace,
    load_record,
    packet_from_trace,
    proposals_from_trace,
    reading_trace,
)
from dendro_inspector.knowledge.candidate_validation import validate_candidate_set
from dendro_inspector.knowledge.differential import build_board
from dendro_inspector.knowledge.evidence_hierarchy import positive_observations_for
from dendro_inspector.knowledge.loader import KnowledgeBase
from dendro_inspector.knowledge.taxon_cards import completed_combinations, match_card
from dendro_inspector.observability.events import RerankRecord
from dendro_inspector.observability.evidence_history import EvidenceRevision
from dendro_inspector.schemas.candidates import CandidateSet
from dendro_inspector.schemas.evidence import EvidencePacket, is_positive_reading
from dendro_inspector.schemas.investigation import HypothesisStatus


@dataclass(frozen=True, slots=True)
class LossReport:
    """What one stored run lost, as tokens. Counts of these are the whole report."""

    case_id: str
    source: str
    #: Subjects given a name, and subjects left without one.
    named: tuple[str, ...]
    unnamed: tuple[str, ...]
    #: None when the trace does not say which photographs were submitted.
    photographs: int | None
    unread_photographs: tuple[str, ...]
    #: ``photograph:feature=value`` for trusted readings a later extraction did not repeat.
    readings_lost_in_correction: tuple[str, ...]
    photographs_lost_in_correction: tuple[str, ...]
    #: ``subject:taxon``.
    proposed_and_refused: tuple[str, ...]
    opened_and_not_proposed: tuple[str, ...]
    #: ``subject:feature``, for organs read on some photograph of that subject.
    open_on_a_visible_organ: tuple[str, ...]
    #: Named subjects whose distinguishing readings all come from one photograph of several.
    named_from_one_photograph: tuple[str, ...]
    #: ``subject:feature``.
    conflicting_readings: tuple[str, ...]
    #: What the looks of an investigation did, by effect. Empty without one.
    looks: tuple[str, ...]


def _trusted_readings(packet: EvidencePacket) -> set[tuple[str, str, str]]:
    """Trusted positive readings by photograph, feature and value: subjects may be renamed."""
    return {
        (observation.image_id, observation.feature, observation.value)
        for subject in packet.subjects
        for observation in positive_observations_for(packet, subject.subject_id)
        if observation.image_id is not None and is_positive_reading(observation.value)
    }


def _photographs(packet: EvidencePacket) -> set[str]:
    return {row.image_id for row in packet.observations if row.image_id is not None}


def _lost_in_corrections(
    history: tuple[EvidenceRevision, ...],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """What re-extraction dropped. A round of looks keeps every reading, so it is skipped."""
    readings: dict[str, None] = {}
    photographs: dict[str, None] = {}
    for before, after in pairwise(history):
        if after.origin == "investigation":
            continue
        gone = _trusted_readings(before.effective) - _trusted_readings(after.effective)
        readings.update(dict.fromkeys(f"{i}:{f}={v}" for i, f, v in sorted(gone)))
        photographs.update(
            dict.fromkeys(sorted(_photographs(before.effective) - _photographs(after.effective)))
        )
    return tuple(readings), tuple(photographs)


def _review_rankings(trace: Mapping[str, Any]) -> dict[str, tuple[str, ...]]:
    """By subject, the ranking of the review a verdict was taken from, where one was."""
    decisive = {
        (row.get("rerank_finding") or {}).get("finding_ref")
        for row in trace.get("decision_derivations") or ()
        if row.get("rerank_source") in ("internal", "arbiter")
    } - {None}
    taken = (
        RerankRecord.model_validate(row)
        for review_round in trace.get("review_rounds") or ()
        for row in review_round.get("reranks") or ()
        if row.get("finding_ref") in decisive
    )
    return {rerank.subject_id: rerank.ranking for rerank in taken}


def _readings_behind(
    name: str | None,
    subject_id: str,
    standing: Mapping[str, HypothesisStatus],
    packet: EvidencePacket,
    knowledge: KnowledgeBase,
) -> set[str]:
    """The distinguishing readings of the cards that carried one subject's name.

    A verdict is often broader than the card that led to it, so a card stands behind every name
    it declares: its own, its genus and its family. The admitted ones count together, for what
    tells a species tells its genus. With none of them, the run went by the name's own card,
    which a review can bring in without an old trace saying so, or by a proposal that today's
    cards refuse. Any other card is left out: the generator did not propose it.
    """
    telling: dict[str, tuple[str, ...]] = {}
    for taxon in standing:
        card = knowledge.try_taxon(taxon)
        if card is None:
            continue
        identities = (card.native_identity, *card.broader_identities)
        if all(identity.taxon_id != name for identity in identities):
            continue
        # Readings a card calls shared one by one can still name it together. They count beside
        # one that tells the card alone: a verdict that did not cite that one went by them.
        together = completed_combinations(card, packet, subject_id)
        readings = (
            *match_card(card, packet, subject_id).strong_hits,
            *(reading for hit in together for reading in hit.evidence_ids),
        )
        if readings:
            telling[taxon] = readings
    behind = (
        [taxon for taxon in telling if standing[taxon] is HypothesisStatus.ADMITTED]
        or [taxon for taxon in telling if taxon == name]
        or [taxon for taxon in telling if standing[taxon] is HypothesisStatus.NOT_ADMITTED]
    )
    return {reading for taxon in behind for reading in telling[taxon]}


def audit_record(record: StoredRecord, knowledge: KnowledgeBase) -> LossReport:
    with reading_trace():
        history = evidence_history_from_trace(record.trace)
        packet = packet_from_trace(record.trace)
        proposed = tuple(
            CandidateSet.model_validate(row) for row in proposals_from_trace(record.trace)
        )
        rankings = _review_rankings(record.trace)
        investigations = investigations_from_trace(record.trace)
    coverage = next((row.photo_coverage for row in history if row.photo_coverage), None)
    submitted = tuple(photo.image_id for photo in coverage.photos) if coverage else None
    board = build_board(
        packet,
        knowledge,
        image_ids=submitted or (),
        proposed=proposed,
        admitted=tuple(validate_candidate_set(row, packet, knowledge) for row in proposed),
        question_limit=None,
    )
    taxon_of = {
        str(row["subject_id"]): row.get("selected_taxon")
        for row in record.decisions
        if row.get("subject_id")
    }
    image_of = {row.observation_id: row.image_id for row in packet.observations}
    several = len(submitted if submitted is not None else set(image_of.values()) - {None}) > 1
    from_one = []
    for subject, taxon in taxon_of.items():
        standing = {v.taxon: v.status for v in board.hypotheses if v.subject_id == subject}
        if subject in rankings:
            # The verdict was taken from this ranking, so no other card carried the name.
            standing = dict.fromkeys(rankings[subject], HypothesisStatus.ADMITTED)
        behind = _readings_behind(taxon, subject, standing, packet, knowledge)
        if several and len({image_of.get(reading) for reading in behind} - {None}) == 1:
            from_one.append(subject)

    def hypotheses(status: HypothesisStatus) -> tuple[str, ...]:
        return tuple(f"{v.subject_id}:{v.taxon}" for v in board.hypotheses if v.status is status)

    readings, photographs = _lost_in_corrections(history)
    return LossReport(
        case_id=record.case_id,
        source=record.source,
        named=tuple(subject for subject, taxon in taxon_of.items() if taxon),
        unnamed=tuple(subject for subject, taxon in taxon_of.items() if not taxon),
        photographs=len(submitted) if submitted is not None else None,
        unread_photographs=board.unread_image_ids,
        readings_lost_in_correction=readings,
        photographs_lost_in_correction=photographs,
        proposed_and_refused=hypotheses(HypothesisStatus.NOT_ADMITTED),
        opened_and_not_proposed=hypotheses(HypothesisStatus.NOT_PROPOSED),
        open_on_a_visible_organ=tuple(
            f"{q.subject_id}:{q.feature}" for q in board.questions if q.organ_seen_on
        ),
        named_from_one_photograph=tuple(from_one),
        conflicting_readings=tuple(f"{c.subject_id}:{c.feature}" for c in board.conflicts),
        looks=tuple(
            entry.effect.value for investigation in investigations for entry in investigation.ledger
        ),
    )


def audit_paths(
    paths: Iterable[Path], knowledge: KnowledgeBase
) -> tuple[tuple[LossReport, ...], tuple[str, ...]]:
    """One report per stored run, and every file that is not a readable one, by name."""
    reports: list[LossReport] = []
    skipped: list[str] = []
    for path in collect_paths(paths):
        try:
            record = load_record(path)
            report = audit_record(record, knowledge) if record is not None else None
        except (OSError, ValueError, ReplayUnavailableError):
            report = None
        if report is None:
            skipped.append(str(path))
        else:
            reports.append(report)
    return tuple(reports), tuple(skipped)


_LOSSES = {
    "unread_photographs": "a photograph no observation names",
    "photographs_lost_in_correction": "a photograph a correction did not bring back",
    "readings_lost_in_correction": "a trusted reading a correction did not bring back",
    "proposed_and_refused": "a hypothesis proposed and refused by its card",
    "opened_and_not_proposed": "a card the evidence opens and nobody proposed",
    "open_on_a_visible_organ": "a telling feature unread on an organ in view",
    "named_from_one_photograph": "a name resting on one photograph of several",
    "conflicting_readings": "readings that cannot describe one tree",
}


def summarise(reports: Iterable[LossReport]) -> dict[str, Any]:
    """Records with each loss, how many of them named nothing, and how often it happened.

    A run that ended before a decision is counted apart: it lost its answer to a failure,
    which says nothing about hypotheses or evidence.
    """
    every = tuple(reports)
    rows = tuple(row for row in every if row.named or row.unnamed)
    unnamed = tuple(row for row in rows if not row.named)
    features = Counter(
        feature
        for row in unnamed
        for feature in {item.split(":", 1)[1] for item in row.open_on_a_visible_organ}
    )
    return {
        "records": len(rows),
        "records_without_a_name": len(unnamed),
        "records_without_a_decision": len(every) - len(rows),
        "photographs": sum(row.photographs or 0 for row in rows),
        "losses": {
            name: {
                "records": sum(bool(getattr(row, name)) for row in rows),
                "records_without_a_name": sum(bool(getattr(row, name)) for row in unnamed),
                "occurrences": sum(len(getattr(row, name)) for row in rows),
            }
            for name in _LOSSES
        },
        # The text report prints the first twelve, so ties must not change with the hash seed.
        "open_features_without_a_name": dict(
            sorted(features.items(), key=lambda item: (-item[1], item[0]))
        ),
        "looks": dict(Counter(effect for row in rows for effect in row.looks).most_common()),
    }


def render_text(reports: tuple[LossReport, ...], skipped: tuple[str, ...]) -> str:
    summary = summarise(reports)
    lines = [
        f"records: {summary['records']} ({summary['records_without_a_name']} without a name)",
        f"photographs submitted, where recorded: {summary['photographs']}",
        f"ended before a decision, not counted: {summary['records_without_a_decision']}",
        f"not a readable stored run: {len(skipped)}",
        "",
        f"{'records':>8} {'unnamed':>8} {'times':>6}  loss",
    ]
    lines += [
        f"{row['records']:>8} {row['records_without_a_name']:>8} {row['occurrences']:>6}  "
        f"{_LOSSES[name]}"
        for name, row in summary["losses"].items()
    ]
    if summary["open_features_without_a_name"]:
        lines += ["", "unread telling features, by unnamed record:"]
        lines += [
            f"{count:>8}  {feature}"
            for feature, count in list(summary["open_features_without_a_name"].items())[:12]
        ]
    if summary["looks"]:
        lines += ["", "what second looks did:"]
        lines += [f"{count:>8}  {effect}" for effect, count in summary["looks"].items()]
    return "\n".join(lines)


def render_json(reports: tuple[LossReport, ...], skipped: tuple[str, ...]) -> str:
    payload = {
        "summary": summarise(reports),
        "skipped": list(skipped),
        "records": [asdict(report) for report in reports],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
