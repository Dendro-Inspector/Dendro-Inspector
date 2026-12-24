"""The declared graph, the executable graph and the rendered diagram must be one thing."""

from __future__ import annotations

import contextlib
from pathlib import Path

import pytest

from dendro_inspector.config import AdaptiveMode, GraphConfig, InvestigationMode
from dendro_inspector.graph.definition import (
    ENTRY_NODE,
    EXECUTABLE_NODES,
    GRAPH_EDGES,
    NON_EXECUTABLE,
    REVIEW_FANOUT,
    TERMINAL_NODE,
    NodeName,
    reachable_targets,
    render_mermaid,
    validate_definition,
)
from dendro_inspector.graph.routing import RoutingError, next_step
from dendro_inspector.graph.state import (
    EscalationDecision,
    EvidenceQualityReport,
    GraphState,
)
from dendro_inspector.nodes import build_registry
from dendro_inspector.schemas.input import CaseInput
from dendro_inspector.schemas.investigation import (
    EvidenceCheck,
    InvestigationRecord,
    ProbeReport,
    StopReason,
)
from dendro_inspector.schemas.reviews import ReviewSynthesis
from dendro_inspector.schemas.routing import PLANNED_REVIEWERS, ReviewRoute, RoutingAssessment

pytestmark = pytest.mark.contract


def _embedded_mermaid(path: Path) -> str:
    """Extract the repository's single checked-in Mermaid graph."""
    text = path.read_text(encoding="utf-8")
    opening = "```mermaid\n"
    assert text.count(opening) == 1, f"{path} must contain exactly one Mermaid graph"
    return text.split(opening, 1)[1].split("\n```", 1)[0].strip()


_ANY_CHECK = EvidenceCheck(check_id="c", subject_id="s", image_id="p", feature="trunk.form")


def _saturated_state() -> GraphState:
    """A state with every routing input populated, so no branch raises for lack of data."""
    return GraphState(
        case=CaseInput(case_id="c1", user_text="x"),
        quality=EvidenceQualityReport(sufficient=True, usable_subject_ids=("s",)),
        synthesis=ReviewSynthesis(),
        escalation=EscalationDecision(required=True),
        routing_assessment=RoutingAssessment(
            route=ReviewRoute.FULL_REVIEW, reviewers=PLANNED_REVIEWERS
        ),
        investigations=(InvestigationRecord(round_index=1, applied=True, accepted=(_ANY_CHECK,)),),
    )


def test_definition_is_internally_consistent():
    validate_definition()


def test_every_executable_node_has_an_implementation():
    registry = build_registry()
    missing = [node.value for node in EXECUTABLE_NODES if node not in registry]
    assert missing == []


def test_no_implementation_exists_for_a_node_outside_the_graph():
    unknown = [node.value for node in build_registry() if node not in set(NodeName)]
    assert unknown == []


def test_pseudo_nodes_are_never_implemented():
    """`input`, `output` and `internal_gate` are rendering constructs, not steps."""
    registry = build_registry()
    assert not (NON_EXECUTABLE & set(registry))


@pytest.mark.parametrize("source", [node for node in NodeName if node not in NON_EXECUTABLE])
def test_every_routing_target_is_a_declared_edge(source):
    """The guarantee that the diagram cannot drift from the executor."""
    declared = reachable_targets(source)
    state = _saturated_state()
    config = GraphConfig()

    if source is NodeName.EVIDENCE_PROBE:
        # The probe never leaves its round without a report; that is what ends the round.
        (asked,) = state.investigations
        state = state.evolve(investigations=(asked.model_copy(update={"report": ProbeReport()}),))

    observed: set[NodeName] = set()
    for escalation_required in (True, False):
        for sufficient in (True, False):
            for retry_required, retries, unresolvable in (
                (False, 0, False),
                (True, 0, False),
                (True, 1, False),
                (False, 0, True),
            ):
                candidate = state.evolve(
                    quality=EvidenceQualityReport(
                        sufficient=sufficient, usable_subject_ids=("s",) if sufficient else ()
                    ),
                    synthesis=ReviewSynthesis(
                        retry_required=retry_required, unresolvable=unresolvable
                    ),
                    escalation=EscalationDecision(required=escalation_required),
                    retries=retries,
                )
                # A branch that cannot be reached from this state combination is not a
                # failure: the point is that whatever IS produced must be a declared edge.
                with contextlib.suppress(RoutingError):
                    observed.add(next_step(source, candidate, config))

    assert observed, f"{source.value} produced no routing outcome"
    assert observed <= declared, (
        f"{source.value} routes to {sorted(n.value for n in observed - declared)}, "
        f"which is not declared in GRAPH_EDGES"
    )


def test_adaptive_routing_reaches_only_declared_edges():
    """The experiment's two branches are in the diagram too: the gate, and what follows it."""
    state = _saturated_state()
    gate_targets = {
        next_step(NodeName.ATTACHMENT_AUTHORITY_GATE, state, GraphConfig(adaptive_routing=mode))
        for mode in AdaptiveMode
    }
    assert gate_targets == {NodeName.BOTANICAL_REVIEWER, NodeName.ADAPTIVE_GATE}
    assert gate_targets <= reachable_targets(NodeName.ATTACHMENT_AUTHORITY_GATE)

    plans = (
        RoutingAssessment(route=ReviewRoute.FULL_REVIEW, reviewers=PLANNED_REVIEWERS),
        RoutingAssessment(
            route=ReviewRoute.REQUEST_PHOTOS, applied=True, skipped_reviewers=PLANNED_REVIEWERS
        ),
    )
    after_gate = {
        next_step(NodeName.ADAPTIVE_GATE, state.evolve(routing_assessment=plan), GraphConfig())
        for plan in plans
    }
    assert after_gate == {NodeName.BOTANICAL_REVIEWER, NodeName.REVIEW_SYNTHESIZER}
    assert after_gate <= reachable_targets(NodeName.ADAPTIVE_GATE)


def test_entry_and_terminal_are_wired():
    sources = {edge.source for edge in GRAPH_EDGES}
    targets = {edge.target for edge in GRAPH_EDGES}
    assert ENTRY_NODE in targets
    assert TERMINAL_NODE in targets
    assert TERMINAL_NODE not in sources


def test_review_fanout_members_all_converge_on_the_synthesizer():
    for member in REVIEW_FANOUT:
        assert reachable_targets(member) == {NodeName.REVIEW_SYNTHESIZER}


def test_the_backward_edges_are_the_two_loops_routing_bounds():
    """Termination rests on this list; `graph/routing.py` argues each entry."""
    order = list(NodeName)
    backward = [
        (edge.source.value, edge.target.value)
        for edge in GRAPH_EDGES
        if order.index(edge.target) < order.index(edge.source)
    ]
    assert backward == [
        ("evidence_probe", "evidence_quality"),
        ("correction_worker", "evidence_extractor"),
        ("correction_worker", "investigator"),
    ]


@pytest.mark.parametrize("mode", list(InvestigationMode))
@pytest.mark.parametrize("rounds", [1, 3])
@pytest.mark.parametrize("budget", [0, 3])
def test_the_longest_route_ends_within_the_step_limit(mode, rounds, budget):
    """Walk the graph with models that always want more, and count.

    Every state change here is the one its node makes on that wish: the investigator always
    has a check, the probe always changes the evidence, the review always asks again.
    """
    config = GraphConfig(investigation=mode, investigation_rounds=rounds, retry_budget=budget)
    state = _saturated_state().evolve(
        synthesis=ReviewSynthesis(retry_required=True), investigations=()
    )
    enabled = mode is InvestigationMode.ENABLED
    current, steps, looks = ENTRY_NODE, 0, 0
    while current is not TERMINAL_NODE:
        steps += 1
        assert steps <= config.max_steps
        if current is NodeName.INVESTIGATOR:
            looks += 1
            record = InvestigationRecord(round_index=looks, applied=enabled, accepted=(_ANY_CHECK,))
            state = state.evolve(investigations=(*state.investigations, record))
        elif current is NodeName.EVIDENCE_PROBE:
            done = state.investigations[-1].model_copy(update={"report": ProbeReport()})
            state = state.evolve(
                investigations=(*state.investigations[:-1], done),
                quality=None if enabled else state.quality,
            )
        elif current is NodeName.EVIDENCE_QUALITY:
            state = state.evolve(quality=_saturated_state().quality)
        elif current is NodeName.CORRECTION_WORKER:
            state = state.evolve(retries=state.retries + 1)
        following = next_step(current, state, config)
        assert following in reachable_targets(current) | {TERMINAL_NODE}
        current = following
    assert state.retries == budget
    assert (
        looks
        == {
            InvestigationMode.OFF: 0,
            InvestigationMode.SHADOW: 1,
            InvestigationMode.ENABLED: rounds + budget,
        }[mode]
    )


def test_an_investigation_reaches_only_declared_edges():
    """Each outcome of a round, and where a correction goes when one is enabled."""
    enabled = GraphConfig(investigation=InvestigationMode.ENABLED)
    state = _saturated_state().evolve(investigations=())
    assert next_step(NodeName.CANDIDATE_GENERATOR, state, enabled) is NodeName.INVESTIGATOR
    assert next_step(NodeName.CORRECTION_WORKER, state, enabled) is NodeName.INVESTIGATOR
    nothing = InvestigationRecord(
        round_index=1, applied=True, stop_reason=StopReason.NO_CHECK_REQUESTED
    )
    stopped = state.evolve(investigations=(nothing,))
    open_world = GraphConfig(investigation=InvestigationMode.ENABLED, open_world_discovery=True)
    for source in (NodeName.INVESTIGATOR, NodeName.EVIDENCE_PROBE, NodeName.CANDIDATE_GENERATOR):
        for config, target in (
            (enabled, NodeName.ATTACHMENT_AUTHORITY_GATE),
            (open_world, NodeName.FINAL_DECISION),
        ):
            assert next_step(source, stopped, config) is target
            assert target in reachable_targets(source)


class TestMermaidRendering:
    def test_every_node_appears_in_the_diagram(self):
        diagram = render_mermaid()
        for node in NodeName:
            assert node.value.upper() in diagram

    def test_every_edge_appears_in_the_diagram(self):
        diagram = render_mermaid()
        for edge in GRAPH_EDGES:
            assert f"{edge.source.value.upper()} " in diagram
            assert edge.target.value.upper() in diagram

    def test_decision_nodes_render_as_diamonds(self):
        diagram = render_mermaid()
        assert "EVIDENCE_QUALITY{" in diagram
        assert "ESCALATION_GATE{" in diagram
        assert "INTERNAL_GATE{" in diagram

    def test_diagram_is_a_flowchart(self):
        assert render_mermaid().startswith("flowchart TD")

    @pytest.mark.parametrize(
        "relative_path",
        [Path("README.md"), Path("docs/agent-graph.md")],
    )
    def test_checked_in_diagrams_match_runtime(self, repo_root, relative_path):
        assert _embedded_mermaid(repo_root / relative_path) == render_mermaid()
