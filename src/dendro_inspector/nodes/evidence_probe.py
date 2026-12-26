"""Evidence probe: makes the looks the investigator asked for, without being told why.

The model here sees photographs and questions about features. It is not shown the
hypotheses, the candidates, the evidence packet, whether a question re-tests a reading, the
user's own version or any subject id, and photographs and checks carry neutral names. It is
shown the whole value vocabulary of a feature, not the values that would suit a candidate.
What it reports is therefore the same kind of reading the extractor makes, on fewer
photographs and, where a region was given, on a close-up cut from the original file. With
each check comes another photograph of the same subject, and the question whether both show
one tree.

Code binds each reply to its check and merges it by
:mod:`dendro_inspector.knowledge.evidence_ledger`. When the evidence changed, everything
derived from the old packet is dropped and the graph goes back to the quality gate, so new
evidence passes exactly the gates the first evidence did.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace

from dendro_inspector.config import InvestigationMode, Role
from dendro_inspector.graph.executor import NodeContext
from dendro_inspector.graph.state import GraphState
from dendro_inspector.knowledge.blinding import names_a_taxon, names_to_withhold
from dendro_inspector.knowledge.evidence_hierarchy import project_observation
from dendro_inspector.knowledge.evidence_ledger import (
    merge_results,
    photographs_with_foreign_parts,
    refined_readings,
)
from dendro_inspector.knowledge.taxon_cards import card_value_vocabulary
from dendro_inspector.nodes._support import case_image_inputs, locale_of
from dendro_inspector.nodes.field_attestation import attested_parts
from dendro_inspector.nodes.investigator import call_failed
from dendro_inspector.providers.base import (
    ImageInput,
    ProviderError,
    request_structured,
)
from dendro_inspector.schemas.evidence import (
    AttachmentStatus,
    AttestationOutcome,
    EvidencePacket,
    is_positive_reading,
)
from dendro_inspector.schemas.investigation import (
    CheckResult,
    EvidenceCheck,
    FocusBox,
    InvestigationRecord,
    LedgerEffect,
    ProbeReport,
    StopReason,
    SubjectMatch,
)

NODE = "evidence_probe"

#: Added on each side of a requested box, in thousandths of the frame. Models place boxes
#: loosely, and a reading needs some of what surrounds it.
FOCUS_MARGIN = 50
#: No side of a close-up is narrower than this, in thousandths of the frame.
FOCUS_MIN_SIDE = 150


def close_up_box(focus: FocusBox) -> tuple[int, int, int, int]:
    """The box actually cut: the requested one with a margin, never a sliver."""

    def side(low: int, high: int) -> tuple[int, int]:
        low, high = low - FOCUS_MARGIN, high + FOCUS_MARGIN
        if (short := FOCUS_MIN_SIDE - (high - low)) > 0:
            low, high = low - short // 2, high + (short + 1) // 2
        if low < 0:
            low, high = 0, high - low
        if high > 1000:
            low, high = low - (high - 1000), 1000
        return max(0, low), high

    left, right = side(focus.left, focus.right)
    top, bottom = side(focus.top, focus.bottom)
    return left, top, right, bottom


def _reference_photo(
    evidence: EvidencePacket,
    check: EvidenceCheck,
    image_ids: frozenset[str],
    attestations: tuple[AttestationOutcome, ...] = (),
) -> str | None:
    """Choose another view of the same subject, preferring the most readings.

    A statement ties loose parts to a tree without showing the tree. Only independent
    readings of the tree itself can qualify or rank that photograph as a reference.
    """
    subject = next(s for s in evidence.subjects if s.subject_id == check.subject_id)
    readings = evidence.observations_for(check.subject_id)
    parts = {
        image_id
        for statement in attestations
        if statement.target_subject_id == check.subject_id
        for image_id in statement.part_image_ids
    }
    parts.update(
        o.image_id
        for o in readings
        if o.image_id and o.attachment is AttachmentStatus.USER_ATTESTED
    )
    read = Counter(
        o.image_id
        for o in readings
        if o.image_id
        and (
            o.image_id not in parts
            or (
                o.attachment is not AttachmentStatus.USER_ATTESTED
                and project_observation(o).supports_identification
                and is_positive_reading(o.value)
            )
        )
    )
    others = [
        image_id
        for image_id in dict.fromkeys((*subject.image_ids, *read))
        if image_id != check.image_id
        and image_id in image_ids
        and (image_id not in parts or image_id in read)
    ]
    return max(others, key=lambda image_id: read[image_id], default=None)


def _probe_input(
    checks: tuple[EvidenceCheck, ...],
    evidence: EvidencePacket,
    images: tuple[ImageInput, ...],
    names: frozenset[str],
    attestations: tuple[AttestationOutcome, ...],
) -> tuple[tuple[ImageInput, ...], str, tuple[str, ...]]:
    """The photographs in sending order, the questions, and which checks got a close-up."""
    by_id = {image.image_id: image for image in images}
    sent: dict[str, ImageInput] = {}
    alias: dict[str, str] = {}

    def show(image_id: str) -> str:
        if image_id not in alias:
            alias[image_id] = f"photo-{len(alias) + 1}"
            if image_id in by_id:
                sent[alias[image_id]] = replace(by_id[image_id], image_id=alias[image_id])
        return alias[image_id]

    subjects = {subject.subject_id: subject for subject in evidence.subjects}
    questions: list[dict[str, object]] = []
    close_ups: list[str] = []
    for check in checks:
        subject = subjects[check.subject_id]
        # The extractor's description usually says what the bark and leaves look like, which
        # is what is being asked. It is needed only to tell several subjects apart.
        description = subject.description if len(subjects) > 1 else None
        if description and names_a_taxon(description, names):
            description = None
        photograph = show(check.image_id)
        reference = _reference_photo(evidence, check, frozenset(by_id), attestations)
        question: dict[str, object] = {
            "check_id": check.check_id,
            "photograph": photograph,
            "feature": check.feature,
            "where": check.region,
            "subject": {
                "kind": subject.kind.value,
                "description": description,
                "also_shown_in": show(reference) if reference else None,
            },
        }
        image = by_id.get(check.image_id)
        if check.focus is not None and image is not None and image.can_be_cropped:
            name = f"{check.check_id}-close-up"
            sent[name] = replace(image, image_id=name, crop=close_up_box(check.focus))
            question["close_up"] = name
            close_ups.append(check.check_id)
        questions.append(question)
    body = json.dumps(
        {"images_in_order": list(sent), "checks": questions}, indent=2, ensure_ascii=False
    )
    return tuple(sent.values()), f"## Checks\n\n```json\n{body}\n```", tuple(close_ups)


def _closed_values(ctx: NodeContext) -> dict[str, dict[str, str]]:
    value_sets = ctx.knowledge.value_sets()
    return dict(value_sets.value_sets) if value_sets is not None else {}


def _vocabulary_context(ctx: NodeContext, checks: tuple[EvidenceCheck, ...]) -> str:
    """Every value any card or closed set knows for the features asked about."""
    cards = card_value_vocabulary(ctx.knowledge.taxa(ctx.knowledge.available_taxon_ids()))
    closed = _closed_values(ctx)
    asked = tuple(dict.fromkeys(check.feature for check in checks))
    payload = {
        "closed": {f: dict(sorted(closed[f].items())) for f in asked if f in closed},
        "open": {f: sorted(cards.get(f, frozenset())) for f in asked if f not in closed},
    }
    body = json.dumps(payload, indent=2, ensure_ascii=False)
    return (
        "## Known values for these features (project data)\n\n"
        "Under `closed`, give the listed value whose description fits best, or report the "
        "check as not resolvable. Under `open`, use a listed token when it describes what is "
        "visible and otherwise write your own. Being listed makes a value no likelier.\n\n"
        f"```json\n{body}\n```"
    )


def _by_check(report: ProbeReport) -> dict[str, CheckResult]:
    return {result.check_id: result for result in report.results}


def _reopened(evidence: EvidencePacket) -> dict[str, object]:
    """The changes that put new evidence in and drop what was derived from the old."""
    return {
        "evidence": evidence,
        "quality": None,
        "proposed_candidate_sets": (),
        "candidate_sets": (),
        "open_world_candidates": (),
        "authority_checks": (),
    }


async def run(state: GraphState, ctx: NodeContext) -> GraphState:
    evidence = state.evidence
    record = state.investigations[-1] if state.investigations else None
    if evidence is None or record is None or not record.accepted:  # pragma: no cover
        msg = "evidence probe reached without checks to make"
        raise RuntimeError(msg)

    names = names_to_withhold(ctx.knowledge, state.investigations)
    images, questions, close_ups = _probe_input(
        record.accepted, evidence, case_image_inputs(state, ctx), names, state.attestations
    )

    def finish(record: InvestigationRecord, **changes: object) -> GraphState:
        ctx.recorder.record_investigation(record)
        return state.evolve(investigations=(*state.investigations[:-1], record), **changes)

    try:
        report = await request_structured(
            provider=ctx.providers.get(Role.PRIMARY),
            role=Role.PRIMARY.value,
            node=NODE,
            prompt=ctx.prompts.compose(
                NODE,
                context="\n\n".join((questions, _vocabulary_context(ctx, record.accepted))),
                locale=locale_of(state),
            ),
            images=images,
            response_model=ProbeReport,
            recorder=ctx.recorder,
            cache_prefix_chars=ctx.prompts.cacheable_prefix_chars(locale_of(state)),
            max_retries=ctx.config.provider_for(Role.PRIMARY).max_structured_retries,
        )
    except ProviderError as error:
        stop = call_failed(error, ctx, node=NODE, case_id=state.case.case_id)
        return finish(record.model_copy(update={"stop_reason": stop}))

    vouched = attested_parts(state.attestations, evidence)
    outcome = merge_results(
        evidence,
        record.accepted,
        _by_check(report),
        vocabulary=ctx.knowledge.vocabulary(),
        round_index=record.round_index,
        closed=_closed_values(ctx),
        vouched=vouched,
        foreign_parts={
            image_id
            for past in state.investigations
            if past.report is not None
            for image_id in photographs_with_foreign_parts(
                past.accepted, _by_check(past.report), vouched
            )
        },
        refined={
            detail: origin
            for past in state.investigations
            for detail, origin in refined_readings(past.accepted, past.ledger).items()
        },
    )
    record = record.model_copy(
        update={"report": report, "ledger": outcome.entries, "close_ups": close_ups}
    )
    config = ctx.config.graph
    if config.investigation is not InvestigationMode.ENABLED:
        return finish(record.model_copy(update={"stop_reason": StopReason.SHADOW_ONLY}))
    if not record.changed_evidence:
        return finish(record.model_copy(update={"stop_reason": StopReason.NO_NEW_INFORMATION}))
    if record.round_index >= config.investigation_rounds + state.retries:
        record = record.model_copy(update={"stop_reason": StopReason.ROUND_BUDGET_SPENT})

    merged = outcome.evidence
    foreign = {r.check_id for r in report.results if r.subject_match is SubjectMatch.OTHER}
    if any(
        entry.effect is LedgerEffect.OWNERSHIP_LOWERED and entry.check_id in foreign
        for entry in outcome.entries
    ):
        # A reading of this tree that turned out to be another's: another one is in the frame.
        merged = merged.model_copy(update={"possible_multiple_taxa": True})
    ctx.recorder.record_evidence(merged, retry_index=state.retries, origin="investigation")
    held = {objection.observation_id for objection in state.objections}
    return finish(
        record,
        **_reopened(merged),
        # The first form of a reading is the one the evidence was trusted in.
        objections=(
            *state.objections,
            *(o for o in outcome.objections if o.observation_id not in held),
        ),
    )
