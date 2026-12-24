"""Pure routing.

Routing is a total function of ``(current node, state, config)``. It performs no I/O and
holds no state, so every branch in the graph is unit-testable without a provider, and the
termination argument is a property of this module alone:

* ``correction_worker`` starts a backward step. It runs only while
  ``state.retries < config.retry_budget`` and increments ``retries`` on every pass, so it
  runs at most ``retry_budget`` times;
* ``evidence_probe -> evidence_quality`` is the other backward edge, and exists only with an
  investigation enabled. The probe runs only straight after the investigator, and the
  investigator appends one record to ``state.investigations`` on every pass. It is reached
  from ``correction_worker``, which has just raised ``retries``, or from
  ``candidate_generator`` while ``len(investigations) < investigation_rounds + retries``.
  So it runs at most ``investigation_rounds + retry_budget`` times.

Both loops are bounded by configuration and the graph terminates. A spend limit can only
remove a pass, never add one, so the argument is unchanged.
"""

from __future__ import annotations

from dendro_inspector.config import AdaptiveMode, GraphConfig, InvestigationMode
from dendro_inspector.graph.budget import Stage
from dendro_inspector.graph.definition import NodeName
from dendro_inspector.graph.state import GraphState


class RoutingError(RuntimeError):
    """Raised when routing is asked for a next step it cannot determine."""


def route_internal_gate(state: GraphState, config: GraphConfig) -> NodeName:
    """Resolve the ``internal_gate`` decision diamond.

    Precedence matters: an unresolvable finding must not be retried, and a retry request
    that has run out of budget degrades to abstention rather than looping. A retry the
    run's spend limit left no room for degrades the same way.
    """
    synthesis = state.synthesis
    if synthesis is None:
        msg = "internal gate reached without a review synthesis"
        raise RoutingError(msg)

    if synthesis.unresolvable:
        return NodeName.ABSTAIN
    if synthesis.retry_required:
        if (
            state.retries < config.retry_budget
            and Stage.CORRECTION_RETRY.value not in state.budget_stops
        ):
            return NodeName.CORRECTION_WORKER
        return NodeName.ABSTAIN
    return NodeName.ESCALATION_GATE


def investigation_due(state: GraphState, config: GraphConfig) -> bool:
    """Whether the present candidates should be investigated before they are reviewed.

    In shadow mode once, on the first candidates. Enabled, until a round says it is the last
    or the rounds are used up; a correction retry brings a round of its own.
    """
    if config.investigation is InvestigationMode.OFF:
        return False
    if not state.investigations:
        return True
    return (
        config.investigation is InvestigationMode.ENABLED
        and state.investigations[-1].stop_reason is None
        and len(state.investigations) < config.investigation_rounds + state.retries
    )


def route_candidate_generator(state: GraphState, config: GraphConfig) -> NodeName:
    """Investigate the candidates first when that is on and due, else take them to review."""
    if investigation_due(state, config):
        return NodeName.INVESTIGATOR
    return route_to_review(state, config)


def route_investigation(state: GraphState, config: GraphConfig) -> NodeName:
    """After the investigator or the probe: look, re-derive, or go on to review.

    ``quality`` is dropped exactly when the evidence changed, and then everything that was
    derived from the old evidence is derived again by the nodes that derived it before.
    """
    record = state.investigations[-1] if state.investigations else None
    if record is None:
        msg = "investigation produced no record"
        raise RoutingError(msg)
    if record.accepted and record.report is None and record.stop_reason is None:
        return NodeName.EVIDENCE_PROBE
    if state.quality is None:
        return NodeName.EVIDENCE_QUALITY
    return route_to_review(state, config)


def route_to_review(state: GraphState, config: GraphConfig) -> NodeName:
    """Skip review when open-world discovery admitted nothing anywhere.

    Only in open-world mode. There the generator can run for a subject no card covers, so
    an empty admitted world is an expected outcome rather than a rare one, and sending it
    on would spend three reviewer calls — and possibly an arbiter — reviewing nothing. The
    final decision engine composes terminal verdicts for empty candidate sets already.

    With the flag off this branch is never taken, so closed-world runs keep their topology
    exactly.
    """
    if config.open_world_discovery and not any(
        candidate_set.candidates for candidate_set in state.candidate_sets
    ):
        return NodeName.FINAL_DECISION
    return NodeName.ATTACHMENT_AUTHORITY_GATE


def route_adaptive_gate(state: GraphState) -> NodeName:
    """Follow an applied review plan; a plan that was only recorded changes nothing.

    Every target is forward of the gate, so the termination argument above is untouched.
    A plan that calls no reviewer model still goes through the synthesizer: the gate has
    already placed each reviewer's code-raised findings in the state, and adjudication,
    abstention and escalation must see them exactly as they would after a full review.
    """
    plan = state.routing_assessment
    if plan is None:
        msg = "adaptive gate produced no review plan"
        raise RoutingError(msg)
    if plan.applied and not plan.reviewers:
        return NodeName.REVIEW_SYNTHESIZER
    return NodeName.BOTANICAL_REVIEWER


def next_step(current: NodeName, state: GraphState, config: GraphConfig) -> NodeName:
    """Return the next step after ``current`` has run."""
    match current:
        case NodeName.INPUT_GUARD:
            return NodeName.PLANNER

        case NodeName.PLANNER:
            return NodeName.EVIDENCE_EXTRACTOR

        case NodeName.EVIDENCE_EXTRACTOR:
            return NodeName.EVIDENCE_QUALITY

        case NodeName.EVIDENCE_QUALITY:
            if state.quality is None:
                msg = "evidence quality gate produced no report"
                raise RoutingError(msg)
            return (
                NodeName.CANDIDATE_GENERATOR if state.quality.sufficient else NodeName.PHOTO_PLANNER
            )

        case NodeName.PHOTO_PLANNER:
            return NodeName.RESPONSE_COMPOSER

        case NodeName.CANDIDATE_GENERATOR:
            return route_candidate_generator(state, config)

        case NodeName.INVESTIGATOR | NodeName.EVIDENCE_PROBE:
            return route_investigation(state, config)

        case NodeName.ATTACHMENT_AUTHORITY_GATE:
            if config.adaptive_routing is not AdaptiveMode.OFF:
                return NodeName.ADAPTIVE_GATE
            return NodeName.BOTANICAL_REVIEWER

        case NodeName.ADAPTIVE_GATE:
            return route_adaptive_gate(state)

        case (
            NodeName.BOTANICAL_REVIEWER | NodeName.CONFUSION_REVIEWER | NodeName.CONFIDENCE_REVIEWER
        ):
            return NodeName.REVIEW_SYNTHESIZER

        case NodeName.REVIEW_SYNTHESIZER:
            return route_internal_gate(state, config)

        case NodeName.CORRECTION_WORKER:
            if config.investigation is InvestigationMode.ENABLED:
                return NodeName.INVESTIGATOR
            return NodeName.EVIDENCE_EXTRACTOR

        case NodeName.ABSTAIN:
            return NodeName.ESCALATION_GATE

        case NodeName.ESCALATION_GATE:
            if state.escalation is None:
                msg = "escalation gate produced no decision"
                raise RoutingError(msg)
            return NodeName.ARBITER if state.escalation.required else NodeName.FINAL_DECISION

        case NodeName.ARBITER:
            return NodeName.ARBITER_SYNTHESIZER

        case NodeName.ARBITER_SYNTHESIZER:
            return NodeName.FINAL_DECISION

        case NodeName.FINAL_DECISION:
            return NodeName.RESPONSE_COMPOSER

        case NodeName.RESPONSE_COMPOSER:
            return NodeName.TONE_LAYER

        case NodeName.TONE_LAYER:
            return NodeName.OUTPUT

        case _:
            msg = f"no routing rule for node {current.value!r}"
            raise RoutingError(msg)
