"""Correction worker.

Starts the backward step a review asked for. It spends one unit of the retry budget, hands the
accepted corrections to the extractor, and clears the derived state from the failed pass so
the second attempt cannot quietly inherit the first attempt's conclusions.

With an investigation enabled the corrections go to the investigator instead. The evidence
then stays: a new extraction replaces the packet, and in nine of the ten correction rounds
recorded in November 2026 it came back without readings the first one had. The candidates
stay with it, because they are what the looks are meant to tell apart, and are derived anew
as soon as a look changes the evidence. Only the review that asked is cleared.

The retry budget is checked in :mod:`dendro_inspector.graph.routing`, not here — routing
owns termination, this node owns the correction payload.
"""

from __future__ import annotations

from dendro_inspector.config import InvestigationMode
from dendro_inspector.graph.executor import NodeContext
from dendro_inspector.graph.state import GraphState
from dendro_inspector.nodes.final_decision import decide_subject
from dendro_inspector.observability.logging import get_logger

NODE = "correction_worker"


async def run(state: GraphState, ctx: NodeContext) -> GraphState:
    synthesis = state.synthesis
    corrections = synthesis.required_corrections if synthesis else ()
    baseline = tuple(
        decide_subject(state, ctx, candidate_set) for candidate_set in state.candidate_sets
    )

    ctx.recorder.record_retry()
    get_logger(NODE).info(
        "retry_scheduled",
        extra={
            "case_id": state.case.case_id,
            "attempt": state.retries + 1,
            "corrections": [directive.action.value for directive in corrections],
        },
    )

    # Everything derived from the rejected extraction is dropped on purpose.
    derived: dict[str, object] = (
        {}
        if ctx.config.graph.investigation is InvestigationMode.ENABLED
        else {"proposed_candidate_sets": (), "candidate_sets": (), "quality": None}
    )
    return state.evolve(
        retries=state.retries + 1,
        corrections=corrections,
        pre_correction_decisions=state.pre_correction_decisions or baseline,
        reviews=(),
        routing_assessment=None,
        synthesis=None,
        **derived,
    )
