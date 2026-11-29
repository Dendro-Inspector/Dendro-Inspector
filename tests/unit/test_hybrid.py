"""The hybrid cascade (evaluation only): Pl@ntNet, then the cards on the graph's evidence, then
the graph.

The decision rules are stated on constructed replies and packets against the repository's
cards (AGENTS.md section 16: non-golden tests). The end-to-end tests run the graph on the fake
provider with a scripted Pl@ntNet client, so no test depends on a model or the network.
"""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from dendro_inspector.evaluation import hybrid, validated
from dendro_inspector.evaluation.label_scoring import Outcome, ReferenceLabel
from dendro_inspector.graph.definition import NodeName
from dendro_inspector.graph.executor import NodeContext
from dendro_inspector.knowledge.loader import KnowledgeBase
from dendro_inspector.observability.trace import TraceRecorder
from dendro_inspector.prompts.library import PromptLibrary
from dendro_inspector.providers.registry import ProviderRegistry
from dendro_inspector.schemas.evidence import (
    AttachmentStatus,
    EvidencePacket,
    Observation,
    ObservationSource,
    Reliability,
    Subject,
    SubjectKind,
    Visibility,
)

SUBJECT = "standing_tree"


def _reply(*genera: tuple[str, float], http: int = 200) -> dict[str, Any]:
    if http != 200:
        return {"http": http, "data": {"message": "Species not found"}}
    return {
        "http": 200,
        "data": {
            "version": "test",
            "otherResults": {
                "genus": [{"genus": {"scientificName": name}, "score": s} for name, s in genera]
            },
        },
    }


def _photos(*replies: dict[str, Any]) -> list[hybrid.PlantNetPhoto]:
    return [hybrid.parse_plantnet(f"img-{n}", r) for n, r in enumerate(replies, start=1)]


def _obs(observation_id: str, feature: str, value: str, subject: str = SUBJECT) -> Observation:
    detachable = feature.split(".")[0] in {"leaf", "fruit", "samara"}
    return Observation(
        observation_id=observation_id,
        feature=feature,
        value=value,
        subject_id=subject,
        source=ObservationSource.IMAGE,
        image_id="img-1",
        visibility=Visibility.CLEAR,
        reliability=Reliability.HIGH,
        attachment=AttachmentStatus.CONFIRMED_ATTACHED if detachable else None,
    )


def _packet(*observations: Observation, subjects: tuple[str, ...] = (SUBJECT,)) -> EvidencePacket:
    return EvidencePacket(
        subjects=tuple(Subject(subject_id=s, kind=SubjectKind.STANDING_TREE) for s in subjects),
        observations=observations,
    )


# ---------------------------------------------------------------- Pl@ntNet replies and Fast


def test_a_reply_lists_lower_case_genera_best_first_and_a_404_lists_none():
    photo = hybrid.parse_plantnet("img-1", _reply(("Quercus", 0.2), ("Betula", 0.7)))
    assert [(g.genus, g.score) for g in photo.genera] == [("betula", 0.7), ("quercus", 0.2)]
    assert photo.version == "test"
    assert hybrid.parse_plantnet("img-2", _reply(http=404)).genera == ()


def test_fast_names_the_best_photographs_genus_at_the_threshold():
    photos = _photos(_reply(("Quercus", 0.55)), _reply(("Betula", 0.7), ("Alnus", 0.1)))
    decision = hybrid.fast_decide(photos, threshold=0.7)
    assert decision.answered
    assert (decision.genus, decision.score, decision.image_id) == ("betula", 0.7, "img-2")
    assert decision.reason is hybrid.FastReason.AT_OR_ABOVE_THRESHOLD


def test_fast_below_the_threshold_keeps_the_genus_unanswered():
    decision = hybrid.fast_decide(_photos(_reply(("Quercus", 0.69))), threshold=0.7)
    assert not decision.answered
    assert decision.reason is hybrid.FastReason.BELOW_THRESHOLD
    assert decision.genus == "quercus"


def test_fast_with_no_genus_on_any_photograph_answers_nothing():
    decision = hybrid.fast_decide(_photos(_reply(http=404), _reply()), threshold=0.7)
    assert not decision.answered
    assert decision.reason is hybrid.FastReason.NO_GENUS
    assert decision.genus is None


def test_fast_breaks_a_tie_on_the_earlier_photograph():
    photos = _photos(_reply(("Fagus", 0.8)), _reply(("Carpinus", 0.8)))
    assert hybrid.fast_decide(photos).image_id == "img-1"


def test_candidates_join_every_photograph_above_the_floor_best_score_first():
    photos = _photos(
        _reply(("Quercus", 0.5), ("Fraxinus", 0.05)),
        _reply(("Betula", 0.6), ("Quercus", 0.2)),
    )
    assert hybrid.candidates(photos, floor=0.0) == ("betula", "quercus", "fraxinus")
    assert hybrid.candidates(photos, floor=0.1) == ("betula", "quercus")


# ---------------------------------------------------------------- Verify


def test_verify_names_the_one_candidate_its_card_confirms(knowledge):
    decision = hybrid.verify_decide(
        _packet(_obs("obs-leaf", "leaf.shape", "palmate_lobed")),
        ("quercus", "acer"),
        knowledge,
        evidence_sufficient=True,
    )
    assert decision.named
    assert (decision.genus, decision.subject_id) == ("acer", SUBJECT)
    verdicts = {v.genus: v.verdict for v in decision.candidates}
    assert verdicts == {"quercus": "contradicted", "acer": "confirmed"}
    acer = next(v for v in decision.candidates if v.genus == "acer")
    assert [ref.observation_id for ref in acer.evidence] == ["obs-leaf"]


def test_verify_names_nothing_when_two_candidates_are_confirmed(knowledge):
    decision = hybrid.verify_decide(
        _packet(
            _obs("obs-leaf", "leaf.shape", "palmate_lobed"),
            _obs("obs-fruit", "fruit.type", "nutlet_with_bract"),
        ),
        ("acer", "tilia"),
        knowledge,
        evidence_sufficient=True,
    )
    assert not decision.named
    assert decision.reason is hybrid.VerifyReason.SEVERAL_CONFIRMED


def test_verify_names_nothing_on_supporting_evidence_alone(knowledge):
    # Deep longitudinal fissures support oak (and pine, and others); they confirm no card.
    decision = hybrid.verify_decide(
        _packet(_obs("obs-bark", "bark.texture", "deep_longitudinal_fissures")),
        ("quercus", "fraxinus"),
        knowledge,
        evidence_sufficient=True,
    )
    assert not decision.named
    assert decision.reason is hybrid.VerifyReason.NONE_CONFIRMED


def test_verify_without_a_card_for_any_candidate_names_nothing(knowledge):
    decision = hybrid.verify_decide(
        _packet(_obs("obs-leaf", "leaf.shape", "palmate_lobed")),
        ("ulmus",),
        knowledge,
        evidence_sufficient=True,
    )
    assert decision.reason is hybrid.VerifyReason.NO_CARD


def test_verify_with_several_organisms_names_nothing_unless_allowed(knowledge):
    packet = _packet(
        _obs("obs-leaf", "leaf.shape", "palmate_lobed", subject="tree_a"),
        _obs("obs-bark", "bark.texture", "smooth_grey", subject="tree_b"),
        subjects=("tree_a", "tree_b"),
    )
    strict = hybrid.verify_decide(packet, ("acer",), knowledge, evidence_sufficient=True)
    assert strict.reason is hybrid.VerifyReason.SEVERAL_ORGANISMS
    assert not strict.named
    assert [(v.genus, v.verdict) for v in strict.candidates] == [("acer", "confirmed")]
    loose = hybrid.verify_decide(
        packet, ("acer",), knowledge, evidence_sufficient=True, one_organism=False
    )
    assert (loose.named, loose.genus, loose.subject_id) == (True, "acer", "tree_a")


@pytest.mark.parametrize(
    ("packet", "cands", "sufficient", "reason"),
    [
        (None, ("acer",), True, hybrid.VerifyReason.NO_EVIDENCE),
        (
            _packet(_obs("obs-leaf", "leaf.shape", "palmate_lobed")),
            ("acer",),
            False,
            hybrid.VerifyReason.EVIDENCE_INSUFFICIENT,
        ),
        (
            _packet(_obs("obs-leaf", "leaf.shape", "palmate_lobed")),
            (),
            True,
            hybrid.VerifyReason.NO_CANDIDATES,
        ),
    ],
)
def test_verify_abstains_before_checking_without_evidence_or_candidates(
    knowledge, packet, cands, sufficient, reason
):
    decision = hybrid.verify_decide(packet, cands, knowledge, evidence_sufficient=sufficient)
    assert (decision.named, decision.reason, decision.candidates) == (False, reason, ())


# ---------------------------------------------------------------- end to end on the fake provider


class _ScriptedPlantNet:
    def __init__(self, *replies: dict[str, Any], fail: Exception | None = None) -> None:
        self.replies = list(replies)
        self.fail = fail
        self.calls: list[Path] = []

    async def identify(self, path: Path) -> Mapping[str, Any]:
        self.calls.append(path)
        if self.fail is not None:
            raise self.fail
        return self.replies[len(self.calls) - 1]


@pytest.fixture
def contexts(config, repo_root):
    made: list[hybrid.Stage] = []

    def factory(stage: hybrid.Stage) -> NodeContext:
        made.append(stage)
        return NodeContext(
            config=config,
            providers=ProviderRegistry.from_config(config, root=repo_root),
            knowledge=KnowledgeBase(config.knowledge, root=repo_root),
            prompts=PromptLibrary(config.prompts, root=repo_root),
            recorder=TraceRecorder(f"test-case-{stage.value}"),
        )

    factory.made = made  # type: ignore[attr-defined]
    return factory


def _run(simple_case, contexts, plantnet, **kwargs: Any) -> dict[str, Any]:
    stored = asyncio.run(
        hybrid.run_unit(
            simple_case,
            contexts,
            plantnet,
            unit_id="unit-1",
            photos=[{"name": "log.jpg", "sha256": "0" * 64}],
            field_context=False,
            code_commit_sha=None,
            started_at="2026-11-29T00:00:00+00:00",
            **kwargs,
        )
    )
    on_disk: dict[str, Any] = json.loads(json.dumps(stored))  # as stored on disk
    return on_disk


def test_a_confident_plantnet_answer_ends_the_cascade_without_the_graph(
    simple_case, contexts, knowledge
):
    stored = _run(simple_case, contexts, _ScriptedPlantNet(_reply(("Pinus", 0.91))))
    assert stored["exit_code"] == 0
    assert contexts.made == []  # no graph walk at all
    [decision] = stored["result"]["response"]["decisions"]
    assert (decision["selected_taxon"], decision["stage"]) == ("pinus", "fast")
    arm = stored["result"][hybrid.ARM]
    assert arm["final_stage"] == "fast"
    assert arm["plantnet"]["requests"] == 1
    assert "verify" not in arm and "deep" not in arm
    assert hybrid.grade(stored, ReferenceLabel("pinus"), knowledge).outcome is Outcome.CORRECT
    assert hybrid.replay_matches(stored, knowledge)


def test_verify_confirms_a_plantnet_candidate_on_the_extractors_evidence(
    simple_case, contexts, knowledge
):
    # Pl@ntNet is unsure (0.4) and lists pinus second; the fake extractor's evidence confirms it.
    plantnet = _ScriptedPlantNet(_reply(("Picea", 0.4), ("Pinus", 0.3)))
    stored = _run(simple_case, contexts, plantnet)
    assert contexts.made == [hybrid.Stage.VERIFY]
    [decision] = stored["result"]["response"]["decisions"]
    assert (decision["selected_taxon"], decision["stage"]) == ("pinus", "verify")
    assert decision["status"] == "card_confirmed"
    assert {"obs-2"} <= {ref["observation_id"] for ref in decision["evidence"]}
    arm = stored["result"][hybrid.ARM]
    assert arm["verify"]["candidates"] == ["picea", "pinus"]
    assert arm["verify"]["stopped_before"] == NodeName.CANDIDATE_GENERATOR.value
    assert arm["verify"]["usage"]["calls"] >= 1
    nodes = {event["node"] for event in stored["result"]["trace"]["events"]}
    assert NodeName.CANDIDATE_GENERATOR.value not in nodes  # result.trace is the Verify walk
    assert hybrid.replay_matches(stored, knowledge)

    tampered = copy.deepcopy(stored)
    tampered["result"]["response"]["decisions"][0]["selected_taxon"] = "picea"
    assert not hybrid.replay_matches(tampered, knowledge)


def test_an_unconfirmed_unit_goes_to_the_graph_and_keeps_both_traces(
    simple_case, contexts, knowledge
):
    stored = _run(simple_case, contexts, _ScriptedPlantNet(_reply(("Quercus", 0.3))))
    assert contexts.made == [hybrid.Stage.VERIFY, hybrid.Stage.DEEP]
    arm = stored["result"][hybrid.ARM]
    assert arm["verify"]["decision"]["named"] is False
    assert arm["final_stage"] == "deep"
    assert all(d["stage"] == "deep" for d in stored["result"]["response"]["decisions"])
    assert arm["deep"]["response"] is not None
    assert arm["deep"]["usage"]["calls"] >= 1
    # Deep is an unchanged inspection: its walk passes candidate generation; Verify's is kept.
    deep_nodes = {event["node"] for event in stored["result"]["trace"]["events"]}
    assert NodeName.CANDIDATE_GENERATOR.value in deep_nodes
    assert hybrid.verify_trace_of(stored) == arm["verify"]["trace"]
    assert set(arm["wall_seconds"]) >= {"plantnet", "verify", "deep", "total"}
    assert hybrid.replay_matches(stored, knowledge)


def test_the_stages_run_can_be_limited_and_an_unanswered_unit_abstains(
    simple_case, contexts, knowledge
):
    stored = _run(
        simple_case,
        contexts,
        _ScriptedPlantNet(_reply(("Quercus", 0.3))),
        stages=(hybrid.Stage.FAST,),
    )
    assert contexts.made == []
    [decision] = stored["result"]["response"]["decisions"]
    assert decision["abstained"] and decision["stage"] == "fast"
    assert decision["abstention_reason"] == "below_threshold"
    assert hybrid.grade(stored, ReferenceLabel("quercus"), knowledge).outcome is Outcome.NO_NAME
    assert hybrid.replay_matches(stored, knowledge)


def test_verify_alone_never_takes_the_fast_answer(simple_case, contexts, knowledge):
    stored = _run(
        simple_case,
        contexts,
        _ScriptedPlantNet(_reply(("Pinus", 0.95))),
        stages=(hybrid.Stage.VERIFY,),
    )
    assert contexts.made == [hybrid.Stage.VERIFY]
    [decision] = stored["result"]["response"]["decisions"]
    assert decision["stage"] == "verify"
    assert stored["result"][hybrid.ARM]["fast"]["answered"] is True  # recorded as Pl@ntNet said
    assert hybrid.replay_matches(stored, knowledge)


def test_a_failed_plantnet_request_fails_the_unit_without_a_response(simple_case, contexts):
    stored = _run(
        simple_case, contexts, _ScriptedPlantNet(fail=RuntimeError("HTTP 429: quota exhausted"))
    )
    assert stored["exit_code"] == 1
    assert "result" not in stored
    assert "quota exhausted" in stored["error"]
    assert contexts.made == []


def test_report_counts_outcomes_by_the_stage_that_answered(simple_case, contexts, knowledge):
    fast = _run(simple_case, contexts, _ScriptedPlantNet(_reply(("Pinus", 0.91))))
    verify = _run(simple_case, contexts, _ScriptedPlantNet(_reply(("Picea", 0.4), ("Pinus", 0.3))))
    summary = hybrid.report(
        {"a": fast, "b": verify, "c": None},
        {"a": ReferenceLabel("pinus"), "b": ReferenceLabel("picea")},
        knowledge,
    )
    assert summary["by_final_stage"] == {"fast": {"correct": 1}, "verify": {"wrong": 1}}
    assert [row["state"] for row in summary["units"]] == ["decided", "decided", "not_run"]


def test_a_record_from_another_run_identity_is_not_reused(simple_case, contexts):
    identity = {"rules_version": hybrid.RULES_VERSION, "threshold": 0.7}
    stored = _run(
        simple_case, contexts, _ScriptedPlantNet(_reply(("Pinus", 0.91))), identity=identity
    )
    same = hybrid.resume_conflicts(stored, identity, photo_sha256=["0" * 64], field_context=False)
    assert same == ()
    other = hybrid.resume_conflicts(
        stored, {**identity, "threshold": 0.8}, photo_sha256=["1" * 64], field_context=False
    )
    assert other == ("threshold", "photos")
    assert validated.resume_action(other) == "refuse"
