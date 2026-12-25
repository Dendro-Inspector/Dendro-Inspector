"""Investigator: decides what is worth looking at again, and in which photograph.

Reached only with ``GraphConfig.investigation`` on. The extractor reads every photograph
once, before any hypothesis exists; until now nothing could go back to the same photographs
with a question. This node is where a hypothesis gets to choose a question.

The model is shown everything: photographs, evidence, hypotheses, the open differential
derived by code, earlier rounds, and what a review asked for. It may follow the listed
questions, ask others, test a reading it doubts, raise an alternative nobody proposed, or
stop. It cannot report a reading: its response has no field for one. Whoever wants a feature
to be there is not the one who says whether it is.

Code decides only whether a check is about this case and has not been asked, and prepares
what the probe will see: checks are renumbered, and wording that names a taxon is withheld.
"""

from __future__ import annotations

import json

from dendro_inspector.config import InvestigationMode, Role
from dendro_inspector.graph.budget import Stage, affords
from dendro_inspector.graph.executor import NodeContext
from dendro_inspector.graph.state import GraphState
from dendro_inspector.knowledge.blinding import names_a_taxon, names_to_withhold
from dendro_inspector.knowledge.differential import build_board
from dendro_inspector.knowledge.evidence_ledger import admit_checks, question_key
from dendro_inspector.knowledge.taxon_cards import card_value_vocabulary
from dendro_inspector.nodes._support import (
    available_image_ids,
    case_context,
    case_image_inputs,
    evidence_context,
    locale_of,
)
from dendro_inspector.observability.logging import get_logger
from dendro_inspector.providers.base import (
    OUTPUT_SUBJECT_IDS,
    ProviderError,
    StructuredOutputError,
    request_structured,
)
from dendro_inspector.schemas.evidence import EvidencePacket
from dendro_inspector.schemas.investigation import (
    DifferentialBoard,
    EvidenceCheck,
    InvestigationPlan,
    InvestigationRecord,
    InvestigationTrigger,
    RaisedHypothesis,
    StopReason,
)

NODE = "investigator"


def call_failed(error: ProviderError, ctx: NodeContext, *, node: str, case_id: str) -> StopReason:
    """How an investigation ends when one of its two calls failed, or the error again.

    An optional stage that returned nothing usable leaves the evidence as it was. A provider
    that could not be reached fails the run, as it does everywhere else, except in shadow
    mode: the answer does not depend on that call and must not be lost with it.
    """
    if isinstance(error, StructuredOutputError):
        reason = StopReason.UNUSABLE_RESPONSE
    elif ctx.config.graph.investigation is InvestigationMode.ENABLED:
        raise error
    else:
        reason = StopReason.PROVIDER_FAILED
    get_logger(node).warning(f"investigation_{reason}", extra={"case_id": case_id, "node": node})
    return reason


def raised_hypotheses(state: GraphState) -> tuple[RaisedHypothesis, ...]:
    """Every alternative raised in earlier rounds, first mention first."""
    seen: dict[tuple[str, str], RaisedHypothesis] = {}
    for record in state.investigations:
        for hypothesis in record.plan.hypotheses if record.plan else ():
            seen.setdefault((hypothesis.subject_id, hypothesis.taxon), hypothesis)
    return tuple(seen.values())


def _for_the_probe(
    accepted: tuple[EvidenceCheck, ...],
    evidence: EvidencePacket,
    names: frozenset[str],
    round_index: int,
) -> tuple[tuple[EvidenceCheck, ...], tuple[str, ...]]:
    """Renumber the checks and keep only wording that says where, not what.

    A recheck without a region of its own is pointed at the place the earlier reading named.
    """
    regions = {o.observation_id: o.region for o in evidence.observations}
    prepared = []
    withheld = []
    for index, check in enumerate(accepted, start=1):
        check_id = f"c{round_index}-{index}"
        region = check.region or (regions.get(check.rechecks) if check.rechecks else None)
        if region and names_a_taxon(region, names):
            region = None
            withheld.append(check_id)
        prepared.append(check.model_copy(update={"check_id": check_id, "region": region}))
    return tuple(prepared), tuple(withheld)


def _board_context(board: DifferentialBoard) -> str:
    body = json.dumps(board.model_dump(mode="json"), indent=2, ensure_ascii=False)
    return (
        "## Open differential (deterministic)\n\n"
        "Derived by this system from the evidence packet and the taxon cards. `questions` are "
        "features by which these hypotheses differ and that nobody has read; `pivotal` are the "
        "readings the present standing depends on; `conflicts` are readings of one feature "
        "that do not fit each other. It is a starting point and not a checklist: it knows "
        "only what the cards say.\n\n"
        f"```json\n{body}\n```"
    )


def _features_context(ctx: NodeContext) -> str:
    vocabulary = card_value_vocabulary(ctx.knowledge.taxa(ctx.knowledge.available_taxon_ids()))
    return (
        "## Feature paths the cards can use (project data)\n\n"
        "A reading of any other path is recorded, and no card can match it.\n\n"
        f"```json\n{json.dumps(sorted(vocabulary))}\n```"
    )


def _history_context(state: GraphState) -> str:
    """What earlier rounds asked and what came of it. Empty in the first round."""
    if not state.investigations:
        return ""
    rounds = [
        {
            "round": record.round_index,
            "raised": [h.model_dump(mode="json") for h in record.plan.hypotheses]
            if record.plan
            else [],
            "looks": [entry.model_dump(mode="json", exclude_none=True) for entry in record.ledger],
            "refused": [refusal.model_dump(mode="json") for refusal in record.rejected],
        }
        for record in state.investigations
    ]
    body = json.dumps(rounds, indent=2, ensure_ascii=False)
    return f"## Earlier looks in this investigation\n\n```json\n{body}\n```"


def _requests_context(state: GraphState) -> str:
    """What an internal review asked to have read again, when that is why this round runs."""
    if not state.corrections:
        return ""
    lines = [
        f"- {directive.rationale}"
        + (f" (subject `{directive.subject_id}`)" if directive.subject_id else "")
        + (f" (feature `{directive.target_feature}`)" if directive.target_feature else "")
        for directive in state.corrections
    ]
    return "\n".join(
        (
            "## Requests from internal review",
            "",
            "A review of the present evidence asked for these to be looked at again. Turn "
            "each one that a look could settle into checks, first.",
            "",
            *lines,
        )
    )


async def run(state: GraphState, ctx: NodeContext) -> GraphState:
    evidence = state.evidence
    if evidence is None:  # pragma: no cover - routing guarantees this; loud if it breaks
        msg = "investigator reached without an evidence packet"
        raise RuntimeError(msg)

    config = ctx.config.graph
    applied = config.investigation is InvestigationMode.ENABLED
    round_index = len(state.investigations) + 1
    corrected = sum(
        past.trigger is InvestigationTrigger.REVIEW_CORRECTION for past in state.investigations
    )
    images = case_image_inputs(state, ctx)
    image_ids = available_image_ids(state, ctx, images)
    board = build_board(
        evidence,
        ctx.knowledge,
        image_ids=state.case.image_ids,
        proposed=state.proposed_candidate_sets,
        admitted=state.candidate_sets,
        raised=raised_hypotheses(state),
    )
    record = InvestigationRecord(
        round_index=round_index,
        # Corrections stay in the state for the rest of the run; the round they asked for is
        # the first one after the retry was spent.
        trigger=(
            InvestigationTrigger.REVIEW_CORRECTION
            if state.retries > corrected
            else InvestigationTrigger.OPEN_DIFFERENTIAL
        ),
        applied=applied,
        evidence_revision=ctx.recorder.evidence_revision,
        board=board,
    )

    def finish(record: InvestigationRecord, stops: tuple[str, ...] = ()) -> GraphState:
        ctx.recorder.record_investigation(record)
        return state.evolve(
            investigations=(*state.investigations, record),
            budget_stops=tuple(dict.fromkeys((*state.budget_stops, *stops))),
        )

    if not image_ids:
        return finish(record.model_copy(update={"stop_reason": StopReason.NO_PHOTOGRAPHS}))
    # A correction retry was measured against the limit before it was granted.
    if record.trigger is InvestigationTrigger.OPEN_DIFFERENTIAL and not affords(
        config, ctx.recorder.spend(), Stage.INVESTIGATION
    ):
        return finish(
            record.model_copy(update={"stop_reason": StopReason.SPEND_LIMIT_REACHED}),
            # A shadow round that was left out is not something the answer went without.
            (Stage.INVESTIGATION.value,) if applied else (),
        )

    try:
        plan = await request_structured(
            provider=ctx.providers.get(Role.PRIMARY),
            role=Role.PRIMARY.value,
            node=NODE,
            prompt=ctx.prompts.compose(
                NODE,
                context="\n\n".join(
                    section
                    for section in (
                        case_context(state.case),
                        evidence_context(evidence),
                        _board_context(board),
                        _features_context(ctx),
                        _history_context(state),
                        _requests_context(state),
                        f"At most {config.investigation_max_checks} checks are carried out "
                        "this round, in the order you list them.",
                    )
                    if section
                ),
                locale=locale_of(state),
            ),
            images=images,
            response_model=InvestigationPlan,
            metadata={OUTPUT_SUBJECT_IDS: sorted(state.subject_ids)},
            recorder=ctx.recorder,
            cache_prefix_chars=ctx.prompts.cacheable_prefix_chars(locale_of(state)),
            max_retries=ctx.config.provider_for(Role.PRIMARY).max_structured_retries,
        )
    except ProviderError as error:
        ended = call_failed(error, ctx, node=NODE, case_id=state.case.case_id)
        return finish(record.model_copy(update={"stop_reason": ended}))

    record = record.model_copy(update={"plan": plan})
    names = names_to_withhold(ctx.knowledge, (*state.investigations, record))
    accepted, rejected = admit_checks(
        plan.checks,
        evidence,
        image_ids=image_ids,
        # Asked means answered, whatever the answer was. A reply that was unusable answered
        # nothing, and one that left a check out did not answer that check.
        asked={
            question_key(check)
            for past in state.investigations
            if past.report is not None
            for check in past.accepted
            if any(result.check_id == check.check_id for result in past.report.results)
        },
        limit=config.investigation_max_checks,
        names=names,
    )
    checks, withheld = _for_the_probe(accepted, evidence, names, round_index)
    stop = (
        None
        if checks
        else StopReason.ALL_CHECKS_REJECTED
        if plan.checks
        else StopReason.NO_CHECK_REQUESTED
    )
    return finish(
        record.model_copy(
            update={
                "accepted": checks,
                "rejected": rejected,
                "region_withheld": withheld,
                "stop_reason": stop,
            }
        )
    )
