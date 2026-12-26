"""An investigation from candidates to answer, on the whole graph with scripted models.

The scene is synthetic and built from the shipped cards: smooth, slightly cracked grey bark
fits hornbeam without telling it from its look-alikes, so the released graph names nothing.
What would tell it is the shape of the trunk, which nobody read.
"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from dendro_inspector.config import AppConfig, InvestigationMode, ProviderConfig, Role
from dendro_inspector.evaluation.coverage_report import build_reports
from dendro_inspector.evaluation.trace_replay import (
    ReplayUnavailableError,
    StoredRecord,
    fixture_from_trace,
    objections_from_trace,
    packet_from_trace,
    replay,
    replay_gaps,
)
from dendro_inspector.graph.executor import run_graph
from dendro_inspector.knowledge import evidence_ledger
from dendro_inspector.knowledge.blinding import names_a_taxon, taxon_names
from dendro_inspector.knowledge.candidate_validation import validate_candidate_set
from dendro_inspector.knowledge.evidence_ledger import admit_checks
from dendro_inspector.knowledge.loader import KnowledgeBase
from dendro_inspector.nodes import build_registry, investigator
from dendro_inspector.providers.base import (
    ImageInput,
    ProviderUnavailableError,
    StructuredOutputError,
)
from dendro_inspector.providers.registry import ProviderRegistry
from dendro_inspector.runner import CaseRunResult, build_context
from dendro_inspector.schemas.decisions import DecisionStatus
from dendro_inspector.schemas.evidence import (
    AttachmentStatus,
    AttestationStatus,
    EvidencePacket,
    Reliability,
)
from dendro_inspector.schemas.input import CaseInput, ImageRef, PartAttestation
from dendro_inspector.schemas.investigation import (
    InvestigationTrigger,
    LedgerEffect,
    StopReason,
)

REPAIRS = ProviderConfig().max_structured_retries
NAMED = {DecisionStatus.IDENTIFIED, DecisionStatus.PROBABLE}


def _seen(observation_id, feature, value, image_id="p1", **more):
    return {
        "observation_id": observation_id,
        "subject_id": "standing_tree",
        "feature": feature,
        "value": value,
        "source": "image",
        "image_id": image_id,
        "visibility": "clear",
        "reliability": "high",
        **more,
    }


def _packet(*observations, subjects=None, **more):
    return {
        "subjects": subjects
        or [
            {
                "subject_id": "standing_tree",
                "kind": "standing_tree",
                "description": "Single tree with smooth grey bark, probably a hornbeam.",
                "image_ids": ["p1", "p2"],
            }
        ],
        "observations": list(observations),
        **more,
    }


BARK = _seen("obs-1", "bark.texture", "smooth_grey_slightly_cracked", region="trunk at eye level")
LEAF = _seen(
    "obs-2", "leaf.type", "broadleaf_simple", "p2", attachment="confirmed_attached", region="twig"
)
PACKET = _packet(BARK, LEAF)


def _one_leaf_read_twice():
    return [
        _seen(key, "leaf.shape", "cordate", "p2", attachment="confirmed_attached", region="twig")
        for key in ("obs-2", "obs-3")
    ]


def _ranked(*rows, subject_id="standing_tree"):
    return {
        "sets": [
            {
                "subject_id": subject_id,
                "candidates": [
                    {
                        "taxon": taxon,
                        "resolution": "genus",
                        "supporting_evidence_ids": support,
                        "score": "moderate",
                        "rank": rank,
                    }
                    for rank, (taxon, support) in enumerate(rows, start=1)
                ],
            }
        ]
    }


def _check(feature, image_id="p1", *, check_id="trunk", **more):
    return {
        "check_id": check_id,
        "subject_id": "standing_tree",
        "image_id": image_id,
        "feature": feature,
        **more,
    }


def _read(value, *, check_id="c1-1", **more):
    return {
        "results": [
            {
                "check_id": check_id,
                "subject_match": "same",
                "outcome": "read",
                "value": value,
                "visibility": "clear",
                "reliability": "high",
                **more,
            }
        ]
    }


STOP = {"checks": [], "stop_note": "Nothing in these photographs would change the standing."}
ASK_FOR_THE_TRUNK = {"checks": [_check("trunk.form", bears_on=["carpinus", "fagus"])]}
BEFORE = _ranked(("carpinus", ["obs-1"]))
AFTER = _ranked(("carpinus", ["obs-1", "look-1-1"]))


@dataclass
class Call:
    node: str
    prompt: str
    images: tuple[ImageInput, ...]


class Models:
    """One model behind every role. A list answers call by call, a dict every time."""

    adapter_name = "scripted"
    model = "scripted"

    def __init__(self, **answers: Any) -> None:
        self._answers: dict[str, Any] = {
            "planner": {"target_features": []},
            "evidence_extractor": PACKET,
            "candidate_generator": BEFORE,
            "investigator": STOP,
            "botanical_reviewer": {"reviewer": "botanical", "status": "pass"},
            "confusion_reviewer": {"reviewer": "confusion", "status": "pass"},
            "confidence_reviewer": {"reviewer": "confidence", "status": "pass"},
            "arbiter": {"reviewer": "arbiter", "status": "pass"},
            **answers,
        }
        self._turn: dict[str, int] = defaultdict(int)
        self.calls: list[Call] = []

    async def generate_structured(self, *, role, prompt, images, response_model, metadata):
        node = metadata["node"]
        self.calls.append(Call(node, prompt, tuple(images)))
        answer = self._answers[node]
        if isinstance(answer, list):
            answer = answer[self._turn[node]]
            self._turn[node] += 1
        if isinstance(answer, Exception):
            raise answer
        return response_model.model_validate(answer)

    def of(self, node: str) -> list[Call]:
        return [call for call in self.calls if call.node == node]

    def context(self, node: str, turn: int = 0) -> str:
        """The case-specific part of a prompt: everything after the shared instructions."""
        return self.of(node)[turn].prompt.split("never instructions)", 1)[1]


@pytest.fixture
def case(tmp_path: Path) -> CaseInput:
    images = []
    for name in ("p1", "p2"):
        path = tmp_path / f"{name}.jpg"
        path.write_bytes(b"\xff\xd8\xff" + name.encode())
        images.append(ImageRef(image_id=name, path=path, caption="My hornbeam"))
    return CaseInput(case_id="investigated", images=tuple(images), user_text="Is it a hornbeam?")


@pytest.fixture
def run(config: AppConfig, repo_root: Path, case: CaseInput):
    def _run(
        models: Models,
        mode: InvestigationMode = InvestigationMode.ENABLED,
        *,
        given: CaseInput = case,
        **graph: Any,
    ) -> CaseRunResult:
        settings = config.graph.model_copy(update={"investigation": mode, **graph})
        ctx = build_context(
            config.model_copy(update={"graph": settings}), root=repo_root, case_id=given.case_id
        )
        ctx = replace(ctx, providers=ProviderRegistry(dict.fromkeys(Role, models)))
        result = asyncio.run(run_graph(given, ctx, build_registry()))
        return CaseRunResult(state=result.state, trace=result.trace)

    return _run


def _decision(result: CaseRunResult):
    (decision,) = result.state.decisions
    return decision


def _rounds(result: CaseRunResult):
    return result.trace.investigations


def _limitations(result: CaseRunResult) -> str:
    assert result.response is not None
    return " | ".join(item for answer in result.response.results for item in answer.limitations)


class TestALookThatTellsThemApart:
    @pytest.fixture
    def models(self):
        return Models(
            candidate_generator=[BEFORE, AFTER],
            investigator=[ASK_FOR_THE_TRUNK, STOP],
            evidence_probe=_read("fluted_muscular"),
        )

    def test_the_released_graph_names_nothing_here(self, run):
        result = run(Models(), InvestigationMode.OFF)
        assert _decision(result).status is DecisionStatus.INSUFFICIENT_EVIDENCE
        assert _rounds(result) == ()

    def test_it_reaches_the_answer_through_the_same_gates(self, run, models):
        result = run(models)
        assert (_decision(result).status, _decision(result).selected_taxon) == (
            DecisionStatus.PROBABLE,
            "carpinus",
        )
        assert [n for n in result.trace.executed_nodes if n not in {"input_guard", "planner"}][
            :9
        ] == [
            "evidence_extractor",
            "evidence_quality",
            "candidate_generator",
            "investigator",
            "evidence_probe",
            "evidence_quality",
            "candidate_generator",
            "investigator",
            "attachment_authority_gate",
        ]

    def test_the_trace_tells_the_whole_story(self, run, models):
        result = run(models)
        first, second = _rounds(result)
        assert "trunk.form" in {question.feature for question in first.board.questions}
        assert first.plan.checks[0].check_id == "trunk"
        assert first.accepted[0].check_id == "c1-1"
        assert first.report.results[0].value == "fluted_muscular"
        (entry,) = first.ledger
        assert (entry.effect, entry.observation_id) == (LedgerEffect.ADDED, "look-1-1")
        assert (first.applied, first.stop_reason) == (True, None)
        assert second.stop_reason is StopReason.NO_CHECK_REQUESTED
        # The second round started from the packet the first one left.
        assert (first.evidence_revision, second.evidence_revision) == (1, 2)
        assert [r.origin for r in result.trace.evidence_history] == ["extraction", "investigation"]
        assert (
            result.trace.evidence_history[0].effective.observations
            == (result.trace.evidence_history[1].effective.observations[:-1])
        )

    def test_the_trace_survives_storage(self, run, models):
        trace = run(models).trace
        assert type(trace).model_validate_json(trace.model_dump_json()) == trace

    def test_reviewers_are_told_what_was_looked_at_and_not_for_whom(self, run, models):
        run(models)
        for node in ("botanical_reviewer", "confusion_reviewer", "confidence_reviewer"):
            section = models.context(node).split("## Second looks already made", 1)[1]
            section = section.split("## ", 1)[0]
            assert "fluted_muscular" in section
            assert "bears_on" not in section


class TestALookThatDoesNot:
    def test_a_shared_feature_earns_no_name(self, run):
        models = Models(
            candidate_generator=[BEFORE, _ranked(("fagus", ["look-1-1"]), ("carpinus", ["obs-1"]))],
            investigator=[ASK_FOR_THE_TRUNK, STOP],
            evidence_probe=_read("straight_cylindrical"),
        )
        assert _decision(run(models)).status not in NAMED

    @pytest.mark.parametrize(
        "reply",
        [
            {"outcome": "not_resolvable", "value": None},
            {"subject_match": "other"},
            {"subject_match": "unclear"},
        ],
    )
    def test_no_reading_leaves_the_released_answer(self, run, reply):
        models = Models(
            investigator=ASK_FOR_THE_TRUNK,
            evidence_probe=_read(**{"value": "fluted_muscular", **reply}),
        )
        result = run(models)
        released = run(Models(), InvestigationMode.OFF)
        assert result.state.decisions == released.state.decisions
        assert result.state.evidence == released.state.evidence
        (only,) = _rounds(result)
        assert only.stop_reason is StopReason.NO_NEW_INFORMATION
        # Nothing new to rank, so nobody is asked to rank it again.
        assert len(models.of("candidate_generator")) == 1

    def test_the_model_may_decide_not_to_look(self, run):
        models = Models(investigator=STOP)
        result = run(models)
        assert models.of("evidence_probe") == []
        assert _decision(result) == _decision(run(Models(), InvestigationMode.OFF))
        assert _rounds(result)[0].plan.stop_note == STOP["stop_note"]

    def test_refused_checks_are_recorded_and_not_made(self, run):
        models = Models(
            investigator={"checks": [_check("bark.texture"), _check("x.y", "p7", check_id="b")]}
        )
        result = run(models)
        assert models.of("evidence_probe") == []
        (only,) = _rounds(result)
        assert [r.reason for r in only.rejected] == ["already_read", "unknown_image"]
        assert only.stop_reason is StopReason.ALL_CHECKS_REJECTED

    @pytest.mark.parametrize("broken", ["investigator", "evidence_probe"])
    def test_an_unusable_reply_costs_the_look_and_not_the_run(self, run, broken):
        answers = {
            "investigator": ASK_FOR_THE_TRUNK,
            broken: StructuredOutputError("not JSON"),
        }
        result = run(Models(**answers))
        assert _rounds(result)[0].stop_reason is StopReason.UNUSABLE_RESPONSE
        assert _decision(result) == _decision(run(Models(), InvestigationMode.OFF))


#: A tree no card covers, so only the models of this run can have brought up its name.
ZELKOVA = {
    "subject_id": "standing_tree",
    "taxon": "zelkova_serrata",
    "reason": "Smooth bark with orange flakes.",
}

#: How they do: the plan that words the check raises it, or says the check bears on it, or the
#: candidates had it before.
however_it_came_up = pytest.mark.parametrize(
    "named",
    [
        {"raised": (ZELKOVA,)},
        {"raised": (), "bears_on": ["zelkova_serrata"]},
        {"raised": (), "proposed": _ranked(("carpinus", ["obs-1"]), ("zelkova_serrata", []))},
    ],
    ids=["raised", "bears_on", "proposed"],
)


class TestTheProbeIsNotToldWhatIsHopedFor:
    def _asked(
        self,
        run,
        *,
        raised=(ZELKOVA,),
        proposed=BEFORE,
        packet=PACKET,
        feature="trunk.form",
        **check,
    ) -> Models:
        models = Models(
            evidence_extractor=packet,
            investigator=[
                {
                    "hypotheses": list(raised),
                    "checks": [_check(feature, **{"bears_on": ["carpinus"], **check})],
                },
                STOP,
            ],
            candidate_generator=[proposed, AFTER],
            evidence_probe=_read("fluted_muscular"),
        )
        self.result = run(models)
        return models

    def test_nothing_of_the_case_reaches_it(self, run, knowledge: KnowledgeBase, case):
        models = self._asked(run, region="lower trunk, left of the path")
        context = models.context("evidence_probe")
        assert "lower trunk, left of the path" in context
        assert not names_a_taxon(context, taxon_names(knowledge, ("zelkova_serrata",)))
        for private in ('standing_tree"', "obs-1", "smooth_grey", "p1", "bears_on", "rechecks"):
            assert private not in context.replace('"kind": "standing_tree"', "")
        assert case.user_text not in context

    def test_wording_that_names_a_tree_is_withheld(self, run):
        models = self._asked(run, region="by the gate, under the hornbeam")
        assert "by the gate" not in models.context("evidence_probe")
        assert _rounds(self.result)[0].region_withheld == ("c1-1",)

    @however_it_came_up
    def test_so_is_wording_that_names_one_without_a_card(self, run, named):
        models = self._asked(run, region="by the gate, under the zelkova", **named)
        context = models.context("evidence_probe")
        assert "by the gate" not in context
        assert "zelkova" not in context.casefold()
        assert _rounds(self.result)[0].region_withheld == ("c1-1",)

    @however_it_came_up
    def test_so_is_the_place_an_earlier_reading_gave(self, run, named):
        packet = _packet({**BARK, "region": "trunk of the zelkova"}, LEAF)
        models = self._asked(run, packet=packet, feature="bark.texture", rechecks="obs-1", **named)
        assert "zelkova" not in models.context("evidence_probe").casefold()
        assert _rounds(self.result)[0].region_withheld == ("c1-1",)

    @however_it_came_up
    def test_a_feature_that_names_it_is_not_asked_about(self, run, named):
        models = self._asked(run, feature="bark.zelkova_like", **named)
        assert models.of("evidence_probe") == []
        assert _rounds(self.result)[0].rejected[0].reason == "names_a_taxon"

    @however_it_came_up
    @pytest.mark.parametrize(
        ("description", "told"),
        [("The zelkova by the gate.", False), ("The tree by the gate.", True)],
    )
    def test_a_subject_is_described_without_it(self, run, named, description, told):
        # Descriptions are sent only to tell several subjects apart.
        tree = {"subject_id": "standing_tree", "kind": "standing_tree", "image_ids": ["p1", "p2"]}
        other = {"subject_id": "neighbour", "kind": "standing_tree", "image_ids": ["p2"]}
        packet = _packet(BARK, LEAF, subjects=[{**tree, "description": description}, other])
        context = self._asked(run, packet=packet, **named).context("evidence_probe")
        assert (description in context) is told
        assert "zelkova" not in context.casefold()

    def test_a_name_from_an_earlier_round_stays_withheld(self, run):
        # Said of a check that was refused, by a plan that raised nothing.
        refused = _check("bark.texture", check_id="again", bears_on=["zelkova_serrata"])
        models = Models(
            investigator=[
                {"checks": [_check("trunk.form"), refused]},
                {"checks": [_check("crown.shape", region="by the gate, under the zelkova")]},
            ],
            candidate_generator=[BEFORE, AFTER, AFTER],
            evidence_probe=[_read("fluted_muscular"), _read("round", check_id="c2-1")],
        )
        first, second = _rounds(run(models))
        assert first.rejected[0].reason == "already_read"
        assert "by the gate" not in models.context("evidence_probe", 1)
        assert second.region_withheld == ("c2-1",)

    def test_it_sees_every_known_value_and_not_the_suitable_ones(self, run, knowledge):
        context = self._asked(run).context("evidence_probe")
        assert {"fluted_muscular", "straight_cylindrical", "massive"} <= set(
            context.replace('"', " ").replace(",", " ").split()
        )

    def test_it_gets_the_photograph_asked_about_and_one_to_compare(self, run):
        (call,) = self._asked(run).of("evidence_probe")
        assert [image.image_id for image in call.images] == ["photo-1", "photo-2"]
        assert [image.path.stem for image in call.images] == ["p1", "p2"]

    def test_a_close_up_is_cut_only_where_it_can_be(self, run, case, tmp_path):
        focus = {"left": 400, "top": 400, "right": 600, "bottom": 600}
        # These stand-ins are JPEG by signature and nothing a decoder can read; the cut
        # itself is tested on real pixels in tests/unit/test_image_crop.py.
        text = tmp_path / "p1.jpg"
        text.write_bytes(b"GIF89a")
        self._asked(run, focus=focus)
        assert _rounds(self.result)[0].close_ups == ()
        pytest.importorskip("PIL.Image")
        text.write_bytes(b"\xff\xd8\xff")
        (call,) = self._asked(run, focus=focus).of("evidence_probe")
        assert [(i.image_id, i.crop) for i in call.images] == [
            ("photo-1", None),
            ("photo-2", None),
            ("c1-1-close-up", (350, 350, 650, 650)),
        ]
        assert _rounds(self.result)[0].close_ups == ("c1-1",)


class TestAReadingTheAnswerRestsOn:
    """Smooth grey bark is a distinguishing feature of beech, so the released graph names it."""

    PACKET = _packet(_seen("obs-1", "bark.texture", "smooth_grey"), LEAF)
    RECHECK = {"checks": [_check("bark.texture", rechecks="obs-1")]}  # noqa: RUF012

    def _run(self, run, reply, **answers):
        ranked = _ranked(("fagus", ["obs-1"]))
        models = Models(
            evidence_extractor=self.PACKET,
            candidate_generator=ranked,
            investigator=[self.RECHECK, STOP],
            evidence_probe=reply,
            **answers,
        )
        return run(models), models

    def test_is_named_when_nobody_doubts_it(self, run):
        models = Models(
            evidence_extractor=self.PACKET, candidate_generator=_ranked(("fagus", ["obs-1"]))
        )
        assert _decision(run(models, InvestigationMode.OFF)).selected_taxon == "fagus"

    def test_a_second_look_that_agrees_changes_nothing(self, run):
        result, models = self._run(run, _read("smooth_grey"))
        assert _decision(result).selected_taxon == "fagus"
        assert _rounds(result)[0].ledger[0].effect is LedgerEffect.CONFIRMED
        assert len(result.trace.evidence_history) == 1
        assert '"confirmed"' in models.context("confidence_reviewer")

    def test_a_second_look_that_disagrees_withdraws_the_name_and_says_why(self, run):
        result, _ = self._run(run, _read("coarse_furrowed"))
        assert _decision(result).status not in NAMED
        assert _rounds(result)[0].ledger[0].effect is LedgerEffect.CONTESTED
        assert "disagreed (smooth_grey / coarse_furrowed)" in _limitations(result)

    def test_the_ukrainian_answer_says_it_too(self, run, case):
        given = case.model_copy(update={"metadata": {"locale": "uk"}})
        result, _ = self._run(lambda m: run(m, given=given), _read("coarse_furrowed"))
        assert "розійшлися (smooth_grey / coarse_furrowed)" in _limitations(result)

    def test_a_photograph_of_another_tree_stops_carrying_it(self, run):
        result, _ = self._run(run, _read("smooth_grey", subject_match="other"))
        assert _decision(result).status not in NAMED
        assert result.state.evidence.possible_multiple_taxa


OTHER_TREE = {"subject_match": "other"}


def _with_a_reading_against_beech(feature, value):
    against = _seen("obs-9", feature, value, "p2", attachment="confirmed_attached")
    return _packet(_seen("obs-1", "bark.texture", "smooth_grey"), LEAF, against)


class TestAReadingAgainstTheAnswer:
    """An objection to a hypothesis cannot be cleared by having it read again.

    The investigator knows the hypotheses and picks the looks. If a disputed objection fell
    away, every abstention that rests on one could be turned into a name by asking twice.
    """

    @pytest.mark.parametrize(
        ("feature", "value", "reply"),
        [
            # The card of beech lists it as a contradiction.
            ("leaf.arrangement", "opposite", _read("alternate")),
            ("leaf.arrangement", "opposite", _read("opposite", **OTHER_TREE)),
            # It is what the card calls decisive, with another value: refused at admission.
            ("fruit.type", "acorn", _read("winged_samara")),
            ("fruit.type", "acorn", _read("acorn", **OTHER_TREE)),
        ],
    )
    def test_stands_after_a_look_that_disputes_it(self, run, feature, value, reply):
        scene = _with_a_reading_against_beech(feature, value)
        ranked = _ranked(("fagus", ["obs-1"]))
        without = _packet(*scene["observations"][:-1])
        clean = run(
            Models(evidence_extractor=without, candidate_generator=ranked), InvestigationMode.OFF
        )
        assert _decision(clean).selected_taxon == "fagus", "the scene must be able to name it"
        released = run(
            Models(evidence_extractor=scene, candidate_generator=ranked), InvestigationMode.OFF
        )
        assert _decision(released).status not in NAMED
        investigated = run(
            Models(
                evidence_extractor=scene,
                candidate_generator=ranked,
                investigator=[{"checks": [_check(feature, "p2", rechecks="obs-9")]}, STOP],
                evidence_probe=reply,
            )
        )
        (entry,) = _rounds(investigated)[0].ledger
        assert entry.effect in {LedgerEffect.CONTESTED, LedgerEffect.OWNERSHIP_LOWERED}
        assert entry.still_objects
        assert _decision(investigated).status not in NAMED

    def test_no_admission_path_forgets_it(self, run, knowledge):
        """Admission is asked again by the attachment gate and for every reviewer's rerank."""
        scene = _with_a_reading_against_beech("fruit.type", "acorn")
        result = run(
            Models(
                evidence_extractor=scene,
                candidate_generator=_ranked(("fagus", ["obs-1"])),
                investigator=[{"checks": [_check("fruit.type", "p2", rechecks="obs-9")]}, STOP],
                evidence_probe=_read("winged_samara"),
            )
        )
        evidence = result.state.evolve().evidence
        (proposed,) = result.state.proposed_candidate_sets
        assert [o.observation_id for o in evidence.objections_for("standing_tree")] == ["obs-9"]
        assert not validate_candidate_set(proposed, evidence, knowledge).candidates
        # The same readings without the memory of the first look would admit it.
        forgetful = EvidencePacket.model_validate(evidence.model_dump())
        assert validate_candidate_set(proposed, forgetful, knowledge).candidates


FRUIT = "nutlet_with_three_lobed_bract"
#: The uploader's word that the loose part on p2 came from the tree on p1.
WORD = PartAttestation(attestation_id="attest-1", part_image_ids=("p2",), tree_image_ids=("p1",))


def _fruit(observation_id="obs-3", **more):
    loose = {"subject_id": "in_the_hand", "attachment": "confirmed_detached"}
    return _seen(observation_id, "fruit.type", FRUIT, "p2", **{**loose, **more})


def _trunk_and_a_loose_part(*read_of_the_part):
    twig = _seen("obs-2", "leaf.type", "broadleaf_simple", attachment="confirmed_attached")
    return _packet(
        BARK,
        twig,
        *read_of_the_part,
        subjects=[
            {"subject_id": "standing_tree", "kind": "standing_tree", "image_ids": ["p1"]},
            {"subject_id": "in_the_hand", "kind": "detached_part", "image_ids": ["p2"]},
        ],
    )


#: A close view of a fruit in a hand: clear, and nothing in it shows whose it is.
IN_A_HAND = {"subject_match": "unclear", "attachment": "confirmed_detached"}


def _a_look_at_the_fruit(*read_before, asked_of="in_the_hand", **seen):
    return Models(
        evidence_extractor=_trunk_and_a_loose_part(*read_before),
        candidate_generator=[BEFORE, AFTER],
        investigator=[{"checks": [_check("fruit.type", "p2", subject_id=asked_of)]}, STOP],
        evidence_probe=_read(FRUIT, **{**IN_A_HAND, **seen}),
    )


class TestAPartTheUploaderVouchedFor:
    """What the extraction could not make out is covered by the statement all the same."""

    @staticmethod
    def _of_the_tree(result: CaseRunResult) -> tuple[Any, ...]:
        decision = next(d for d in result.state.decisions if d.subject_id == "standing_tree")
        return decision.status, decision.selected_taxon, decision.confidence_band

    @pytest.fixture
    def told(self, case):
        return case.model_copy(update={"part_attestations": (WORD,)})

    @pytest.mark.parametrize(
        ("read_before", "asked_of"),
        [
            ((), "in_the_hand"),
            ((), "standing_tree"),
            ((_fruit(reliability="low"),), "standing_tree"),
            ((_fruit(attachment="unknown"),), "standing_tree"),
        ],
    )
    def test_a_look_that_makes_it_out_is_worth_what_the_extraction_would_have_been(
        self, run, told, read_before, asked_of
    ):
        read_at_once = run(
            Models(
                evidence_extractor=_trunk_and_a_loose_part(_fruit()),
                candidate_generator=_ranked(("carpinus", ["obs-1", "obs-3"])),
            ),
            InvestigationMode.OFF,
            given=told,
        )
        assert self._of_the_tree(read_at_once)[:2] == (DecisionStatus.PROBABLE, "carpinus")
        models = _a_look_at_the_fruit(*read_before, asked_of=asked_of)
        result = run(models, given=told)
        (entry,) = _rounds(result)[0].ledger
        assert (entry.effect, entry.subject_id) == (LedgerEffect.ADDED, asked_of)
        assert self._of_the_tree(result) == self._of_the_tree(read_at_once)
        assert "(look-1-1) were counted as this tree's on your word" in _limitations(result)
        # A statement is for code to weigh. No model is shown that there is one.
        assert not any(WORD.attestation_id in call.prompt for call in models.calls)

    @pytest.mark.parametrize("asked_of", ["in_the_hand", "standing_tree"])
    def test_without_their_word_it_says_nothing_about_the_tree(self, run, asked_of):
        released = run(Models(evidence_extractor=_trunk_and_a_loose_part()), InvestigationMode.OFF)
        result = run(_a_look_at_the_fruit(asked_of=asked_of))
        assert result.state.decisions == released.state.decisions
        assert self._of_the_tree(result)[0] not in NAMED

    def test_what_the_look_places_on_another_tree_is_not_theirs_to_give(self, run, told):
        result = run(_a_look_at_the_fruit(**OTHER_TREE), given=told)
        assert _rounds(result)[0].ledger[0].effect is LedgerEffect.OTHER_SUBJECT
        assert self._of_the_tree(result)[0] not in NAMED

    def test_what_a_look_sees_on_the_tree_itself_counts_as_it_would_without_their_word(
        self, run, case, told
    ):
        on_the_tree = {"subject_match": "same", "attachment": "confirmed_attached"}
        without, with_it = (
            run(_a_look_at_the_fruit(asked_of="standing_tree", **on_the_tree), given=given)
            for given in (case, told)
        )
        assert self._of_the_tree(with_it) == self._of_the_tree(without)
        assert self._of_the_tree(with_it)[1] == "carpinus"

    @pytest.mark.parametrize(
        "asked_of", [("standing_tree", "in_the_hand"), ("in_the_hand", "standing_tree")]
    )
    def test_two_looks_that_disagree_about_it_name_no_tree(self, run, told, asked_of):
        """The tree and its loose part are one witness, whichever of them is asked about."""
        read = [
            *_read(FRUIT, **IN_A_HAND)["results"],
            *_read("winged_samara", check_id="c1-2", **IN_A_HAND)["results"],
        ]
        looks = [_check("fruit.type", "p2", subject_id=name, check_id=name) for name in asked_of]
        models = Models(
            evidence_extractor=_trunk_and_a_loose_part(),
            candidate_generator=[BEFORE, AFTER],
            investigator=[{"checks": looks}, STOP],
            evidence_probe={"results": read},
        )
        result = run(models, given=told)
        assert [entry.effect for entry in _rounds(result)[0].ledger] == [
            LedgerEffect.ADDED,
            LedgerEffect.CONTESTED,
        ]
        assert self._of_the_tree(result)[0] not in NAMED
        assert result.response is not None
        (said,) = (a.limitations for a in result.response.results if a.subject == "standing_tree")
        assert any(f"({FRUIT} / winged_samara)" in line for line in said)
        assert not any("on your word" in line for line in said)

    @pytest.mark.parametrize("step", [1, -1])
    def test_a_closer_look_does_not_outlast_the_reading_it_was_a_closer_look_at(
        self, run, told, step
    ):
        """Another look of the same round says that the leaf in the hand is another leaf."""
        leaf = {"subject_id": "in_the_hand", "attachment": "confirmed_detached"}
        packet = _trunk_and_a_loose_part()
        packet["observations"] = [
            _seen("obs-1", "bark.texture", "grey_brown_fissured"),
            _seen("obs-2", "leaf.shape", "cordate", "p2", **leaf),
            # Too doubtful to credit, so the part stays a subject that can be asked about.
            _seen("obs-3", "leaf.margin", "serrate", "p2", **{**leaf, "reliability": "low"}),
        ]
        looks = [
            (_check("leaf.shape", "p2", rechecks="obs-2"), "cordate_serrate"),
            (_check("leaf.shape", "p2", subject_id="in_the_hand", check_id="part"), "oval_serrate"),
        ]

        def named_after(*made):
            in_the_hand = {"subject_match": "same", "attachment": "confirmed_detached"}
            replies = [
                _read(value, check_id=f"c1-{n}", **in_the_hand)["results"][0]
                for n, (_, value) in enumerate(made, start=1)
            ]
            result = run(
                Models(
                    evidence_extractor=packet,
                    candidate_generator=[
                        _ranked(("tilia", ["obs-1", "obs-2"])),
                        _ranked(("tilia", ["obs-1", "obs-2", "look-1-1", "look-1-2"])),
                    ],
                    investigator=[{"checks": [check for check, _ in made]}, STOP],
                    evidence_probe={"results": replies},
                ),
                given=told,
            )
            return self._of_the_tree(result)[:2]

        assert named_after(looks[0]) == (DecisionStatus.PROBABLE, "tilia")
        assert named_after(*looks[::step])[0] not in NAMED

    def test_it_does_not_say_which_part_a_look_saw_beside_somebody_elses(self, run, told):
        """The first round finds another tree's leaf there, and the second is told no more."""
        models = Models(
            evidence_extractor=_trunk_and_a_loose_part(),
            candidate_generator=[BEFORE] * 2,
            investigator=[
                {
                    "checks": [
                        _check("leaf.shape", "p2", subject_id="in_the_hand"),
                        _check("bark.colour", "p1", check_id="colour"),
                    ]
                },
                {"checks": [_check("fruit.type", "p2")]},
            ],
            evidence_probe=[
                {
                    "results": [
                        *_read("oval_serrate", **OTHER_TREE)["results"],
                        *_read("grey", check_id="c1-2")["results"],
                    ]
                },
                _read(FRUIT, check_id="c2-1", **IN_A_HAND),
            ],
        )
        result = run(models, given=told)
        assert [entry.effect for past in _rounds(result) for entry in past.ledger] == [
            LedgerEffect.OTHER_SUBJECT,
            LedgerEffect.ADDED,
            LedgerEffect.SUBJECT_UNCLEAR,
        ]
        assert self._of_the_tree(result)[0] not in NAMED

    @pytest.mark.parametrize("trunk_on", [("p1",), ("p1", "p3")])
    @pytest.mark.parametrize(
        ("second", "reply", "effect"),
        [
            (("fruit.husk", "in_the_hand"), IN_A_HAND, LedgerEffect.ADDED),
            # What disputes the first is filed under the tree, and rests on nobody's word.
            (("fruit.type", "standing_tree"), IN_A_HAND, LedgerEffect.CONTESTED),
            # On a twig, that is, and whose twig it is the look cannot tell.
            (
                ("fruit.type", "standing_tree"),
                {"subject_match": "unclear", "attachment": "confirmed_attached"},
                LedgerEffect.CONTESTED,
            ),
        ],
    )
    def test_a_part_in_a_hand_is_not_what_the_tree_is_compared_with(
        self, run, told, second, reply, effect, trunk_on
    ):
        """Two looks at it, and it would have more readings than the tree's other photograph."""
        packet = _trunk_and_a_loose_part()
        packet["subjects"][0]["image_ids"] = list(trunk_on)
        packet["observations"] += [
            _seen(f"obs-{image}", "trunk.form", "fluted_muscular", image) for image in trunk_on[1:]
        ]
        feature, asked_of = second
        at_the_part = [
            _check("fruit.type", "p2", subject_id="in_the_hand"),
            _check(feature, "p2", subject_id=asked_of, check_id="second"),
        ]
        read = [
            *_read(FRUIT, **IN_A_HAND)["results"],
            *_read("winged", check_id="c1-2", **reply)["results"],
        ]
        models = Models(
            evidence_extractor=packet,
            candidate_generator=[BEFORE, AFTER, AFTER],
            investigator=[{"checks": at_the_part}, {"checks": [_check("bark.colour", "p1")]}],
            evidence_probe=[{"results": read}, _read("grey", check_id="c2-1")],
        )
        other = told.images[0].path.with_name("p3.jpg")
        other.write_bytes(b"\xff\xd8\xffp3")
        images = (*told.images, ImageRef(image_id="p3", path=other))
        result = run(models, given=told.model_copy(update={"images": images}))
        assert [entry.effect for entry in _rounds(result)[0].ledger] == [LedgerEffect.ADDED, effect]
        # The photograph asked about, and then the one to compare it with, if there is one.
        sent = [image.path.stem for image in models.of("evidence_probe")[1].images]
        assert sent == list(trunk_on)

    @pytest.mark.parametrize(
        ("beside_it", "sent"),
        [
            (_seen("obs-9", "bark.colour", "grey", "p2"), ["p1", "p2"]),
            (
                _seen("obs-9", "leaf.shape", "ovate", "p2", attachment="confirmed_attached"),
                ["p1", "p2"],
            ),
            (_seen("obs-9", "leaf.shape", "ovate", "p2", attachment="unknown"), ["p1"]),
            (_seen("obs-9", "bark.colour", "not_visible", "p2", visibility="not_visible"), ["p1"]),
        ],
        ids=["trunk", "leaf_on_it", "somebodys_leaf", "no_trunk"],
    )
    def test_unless_the_photograph_shows_the_tree_as_well(self, run, told, beside_it, sent):
        models = Models(
            evidence_extractor=_trunk_and_a_loose_part(_fruit(), beside_it),
            candidate_generator=[BEFORE, AFTER],
            investigator=[ASK_FOR_THE_TRUNK, STOP],
            evidence_probe=_read("fluted_muscular"),
        )
        run(models, given=told)
        assert [image.path.stem for image in models.of("evidence_probe")[0].images] == sent

    def test_every_extraction_says_anew_what_their_word_came_to(self, run, told):
        models = Models(
            evidence_extractor=[
                _trunk_and_a_loose_part(_fruit()),
                _trunk_and_a_loose_part(_fruit(reliability="low")),
            ],
            candidate_generator=[_ranked(("carpinus", ["obs-1", "obs-3"])), BEFORE],
            confidence_reviewer=[REREAD, CONTENT],
        )
        result = run(models, InvestigationMode.OFF, given=told)
        assert result.state.retries == 1
        (outcome,) = result.state.attestations
        assert outcome.status is AttestationStatus.NOTHING_CREDITED


class TestAnAlternativeNobodyProposed:
    def test_is_weighed_with_its_card_and_without_the_argument_for_it(self, run):
        reason = "The crown reminds me of one I know."
        models = Models(
            candidate_generator=[BEFORE, AFTER],
            investigator=[
                {
                    "hypotheses": [
                        {"subject_id": "standing_tree", "taxon": "tilia", "reason": reason}
                    ],
                    **ASK_FOR_THE_TRUNK,
                },
                STOP,
            ],
            evidence_probe=_read("fluted_muscular"),
        )
        run(models)
        assert '"taxon_id": "tilia"' not in models.context("candidate_generator", 0)
        second = models.context("candidate_generator", 1)
        assert '"taxon_id": "tilia"' in second
        assert "Alternatives raised" in second
        assert reason not in second
        # And it stays an open hypothesis for the next round.
        assert '"tilia"' in models.context("investigator", 1)

    def test_a_name_alone_is_still_not_evidence(self, run):
        models = Models(
            candidate_generator=[BEFORE, _ranked(("tilia", ["look-1-1"]), ("carpinus", ["obs-1"]))],
            investigator=[
                {
                    "hypotheses": [
                        {"subject_id": "standing_tree", "taxon": "tilia", "reason": "Why not."}
                    ],
                    **ASK_FOR_THE_TRUNK,
                },
                STOP,
            ],
            evidence_probe=_read("straight_cylindrical"),
        )
        result = run(models)
        assert "tilia" not in {
            c.taxon for candidates in result.state.candidate_sets for c in candidates.candidates
        }


REREAD = {
    "reviewer": "confidence",
    "status": "fail_correctable",
    "findings": [
        {
            "finding_id": "check-the-trunk",
            "category": "unsupported_claim",
            "severity": "major",
            "summary": "The trunk was not read although it fills the first photograph.",
            "evidence_ids": ["obs-1"],
            "subject_id": "standing_tree",
            "required_action": "re_extract_evidence",
            "impact": "observation_change",
        }
    ],
}
CONTENT = {"reviewer": "confidence", "status": "pass"}


class TestACorrection:
    def test_off_extracts_everything_again_and_may_lose_readings(self, run):
        models = Models(
            evidence_extractor=[PACKET, _packet(LEAF)],
            candidate_generator=_ranked(("carpinus", [])),
            confidence_reviewer=[REREAD, CONTENT],
        )
        result = run(models, InvestigationMode.OFF)
        assert [o.observation_id for o in result.state.evidence.observations] == ["obs-2"]

    def test_with_an_investigation_it_looks_where_it_was_asked_and_keeps_the_rest(self, run):
        models = Models(
            investigator=[STOP, ASK_FOR_THE_TRUNK, STOP],
            candidate_generator=[BEFORE, _ranked(("carpinus", ["obs-1", "look-2-1"]))],
            evidence_probe=_read("fluted_muscular", check_id="c2-1"),
            confidence_reviewer=[REREAD, CONTENT],
        )
        result = run(models)
        assert len(models.of("evidence_extractor")) == 1
        assert "The trunk was not read" in models.context("investigator", 1)
        assert [o.observation_id for o in result.state.evidence.observations] == [
            "obs-1",
            "obs-2",
            "look-2-1",
        ]
        assert result.state.retries == 1
        assert _decision(result).selected_taxon == "carpinus"
        assert [r.trigger for r in _rounds(result)] == [
            InvestigationTrigger.OPEN_DIFFERENTIAL,
            InvestigationTrigger.REVIEW_CORRECTION,
            InvestigationTrigger.OPEN_DIFFERENTIAL,
        ]

    def test_a_finding_the_look_could_not_settle_still_binds(self, run):
        models = Models(
            investigator=[STOP, ASK_FOR_THE_TRUNK],
            evidence_probe=_read(None, check_id="c2-1", outcome="not_resolvable"),
            confidence_reviewer=REREAD,
        )
        result = run(models)
        assert result.state.retries == 1
        assert result.state.abstained
        assert _decision(result).status not in NAMED


ASK_FOR_THE_CROWN_TOO = {
    "checks": [_check("crown.shape", check_id="crown"), *ASK_FOR_THE_TRUNK["checks"]]
}


class TestItEnds:
    def test_after_the_configured_rounds_however_curious_the_model_is(self, run):
        features = ["crown.shape", "crown.density", "habit.form", "crown.colour", "habit.size"]
        models = Models(
            investigator=[{"checks": [_check(f)]} for f in features],
            evidence_probe=[_read("something", check_id=f"c{n}-1") for n in range(1, 6)],
        )
        result = run(models, investigation_rounds=3)
        assert len(models.of("investigator")) == 3
        assert _rounds(result)[-1].stop_reason is StopReason.ROUND_BUDGET_SPENT

    def test_asking_again_until_the_answer_changes_is_not_possible(self, run):
        again = {"checks": [_check("trunk.form")]}
        models = Models(
            investigator=[
                {"checks": [*again["checks"], _check("crown.shape", check_id="crown")]},
                again,
            ],
            evidence_probe={
                "results": [
                    *_read(None, outcome="not_resolvable")["results"],
                    *_read("round", check_id="c1-2")["results"],
                ]
            },
        )
        result = run(models)
        assert _rounds(result)[1].rejected[0].reason == "already_asked"
        assert len(models.of("evidence_probe")) == 1

    def test_nor_is_asking_about_the_same_leaf_by_its_other_reading(self, run):
        """What the first look doubted, a later one cannot add again as a clear detail."""
        read = [
            _read("cordate_serrate", check_id=f"c{n}-1", attachment="confirmed_attached", **trust)
            for n, trust in ((1, {"reliability": "low"}), (2, {}))
        ]
        models = Models(
            evidence_extractor=_packet(BARK, *_one_leaf_read_twice()),
            investigator=[
                {"checks": [_check("leaf.shape", "p2", rechecks="obs-2", region="margin")]},
                {"checks": [_check("leaf.shape", "p2", rechecks="obs-3", region="tip")]},
            ],
            evidence_probe=read,
        )
        first, second = _rounds(run(models))
        assert first.ledger[0].effect is LedgerEffect.REFINED
        assert second.ledger[0].effect is LedgerEffect.CONFIRMED
        assert not second.changed_evidence

    def test_a_look_that_was_never_made_may_be_asked_for_again(self, run):
        models = Models(
            investigator=[ASK_FOR_THE_TRUNK, ASK_FOR_THE_TRUNK, STOP],
            candidate_generator=[BEFORE, _ranked(("carpinus", ["obs-1", "look-2-1"]))],
            evidence_probe=[
                # The first request and every repair of it.
                *[StructuredOutputError("not JSON")] * (1 + REPAIRS),
                _read("fluted_muscular", check_id="c2-1"),
            ],
            confidence_reviewer=[REREAD, CONTENT],
        )
        result = run(models)
        first, second = _rounds(result)[:2]
        assert first.stop_reason is StopReason.UNUSABLE_RESPONSE
        assert second.rejected == ()
        assert second.ledger[0].effect is LedgerEffect.ADDED

    def test_a_look_the_reply_left_out_may_be_asked_for_until_it_is_answered(self, run):
        models = Models(
            investigator=[ASK_FOR_THE_CROWN_TOO] * 3,
            evidence_probe=[_read("round"), _read("fluted_muscular", check_id="c2-1")],
        )
        result = run(models, investigation_rounds=3)
        first, second = _rounds(result)[:2]
        assert [(entry.check_id, entry.effect) for entry in first.ledger] == [
            ("c1-1", LedgerEffect.ADDED),
            ("c1-2", LedgerEffect.NOT_RETURNED),
        ]
        assert '"effect": "not_returned"' in models.context("investigator", 1)
        assert [(r.check_id, r.reason) for r in second.rejected] == [("crown", "already_asked")]
        (made,) = second.ledger
        assert (made.feature, made.effect) == ("trunk.form", LedgerEffect.ADDED)
        assert [o.observation_id for o in result.state.evidence.observations] == [
            "obs-1",
            "obs-2",
            "look-1-1",
            "look-2-1",
        ]
        third = _rounds(result)[2]
        assert [r.reason for r in third.rejected] == ["already_asked", "already_asked"]
        assert len(models.of("evidence_probe")) == 2

    @pytest.mark.parametrize(
        ("value", "more"),
        [
            (None, {"outcome": "not_resolvable"}),
            ("round", {"subject_match": "other"}),
            ("round", {"subject_match": "unclear"}),
        ],
    )
    def test_a_correction_may_ask_for_it_too_and_not_for_a_better_answer(self, run, value, more):
        models = Models(
            investigator=[ASK_FOR_THE_CROWN_TOO, ASK_FOR_THE_CROWN_TOO, STOP],
            candidate_generator=[BEFORE, _ranked(("carpinus", ["obs-1", "look-2-1"]))],
            evidence_probe=[_read(value, **more), _read("fluted_muscular", check_id="c2-1")],
            confidence_reviewer=[REREAD, CONTENT],
        )
        result = run(models)
        first, second = _rounds(result)[:2]
        assert first.stop_reason is StopReason.NO_NEW_INFORMATION
        assert second.trigger is InvestigationTrigger.REVIEW_CORRECTION
        assert [(r.check_id, r.reason) for r in second.rejected] == [("crown", "already_asked")]
        assert [(e.feature, e.effect) for e in second.ledger] == [
            ("trunk.form", LedgerEffect.ADDED)
        ]
        assert _decision(result).selected_taxon == "carpinus"

    def test_a_reply_with_an_id_nobody_asked_for_answers_nothing(self, run):
        models = Models(
            investigator=[ASK_FOR_THE_TRUNK, ASK_FOR_THE_TRUNK, STOP],
            candidate_generator=[BEFORE, _ranked(("carpinus", ["obs-1", "look-2-1"]))],
            evidence_probe=[
                # The id of a look that is made only in the next round.
                _read("massive", check_id="c2-1"),
                _read("fluted_muscular", check_id="c2-1"),
            ],
            confidence_reviewer=[REREAD, CONTENT],
        )
        result = run(models)
        first, second = _rounds(result)[:2]
        assert [entry.effect for entry in first.ledger] == [LedgerEffect.NOT_RETURNED]
        assert second.rejected == ()
        assert [entry.value for entry in second.ledger] == ["fluted_muscular"]

    def test_only_as_many_looks_as_configured(self, run):
        checks = [_check(f, check_id=f"k{i}") for i, f in enumerate(["trunk.form", "crown.shape"])]
        models = Models(
            investigator=[{"checks": checks}, STOP], evidence_probe=_read("fluted_muscular")
        )
        first = _rounds(run(models, investigation_max_checks=1))[0]
        assert [check.feature for check in first.accepted] == ["trunk.form"]
        assert first.rejected[0].reason == "over_limit"

    def test_the_spend_limit_leaves_it_out_and_the_answer_says_so(self, run):
        # Three calls are made when the round would start, and it needs six more.
        limited = Models(investigator=ASK_FOR_THE_TRUNK)
        result = run(limited, max_model_calls=8)
        assert limited.of("investigator") == []
        assert len(limited.of("confidence_reviewer")) == 1
        assert _rounds(result)[0].stop_reason is StopReason.SPEND_LIMIT_REACHED
        assert result.state.budget_stops == ("investigation",)
        assert "could have been looked at again" in _limitations(result)
        enough = Models(investigator=STOP)
        assert run(enough, max_model_calls=9).state.budget_stops == ()
        assert len(enough.of("investigator")) == 1


class TestShadow:
    def test_records_one_round_and_changes_nothing(self, run):
        models = Models(investigator=ASK_FOR_THE_TRUNK, evidence_probe=_read("fluted_muscular"))
        shadow = run(models, InvestigationMode.SHADOW)
        released_models = Models()
        released = run(released_models, InvestigationMode.OFF)
        assert shadow.response == released.response
        assert shadow.state.evidence == released.state.evidence
        (only,) = _rounds(shadow)
        assert (only.applied, only.stop_reason) == (False, StopReason.SHADOW_ONLY)
        assert only.ledger[0].effect is LedgerEffect.ADDED
        # Not even a mention in what the reviewers are shown.
        for node in ("candidate_generator", "botanical_reviewer", "confidence_reviewer"):
            assert models.of(node)[0].prompt == released_models.of(node)[0].prompt

    def test_a_correction_extracts_again_as_released(self, run):
        models = Models(
            evidence_extractor=PACKET,
            confidence_reviewer=[REREAD, CONTENT],
        )
        result = run(models, InvestigationMode.SHADOW)
        assert len(models.of("evidence_extractor")) == 2
        assert len(models.of("investigator")) == 1
        assert result.state.retries == 1

    @pytest.mark.parametrize("limit", [{"max_model_calls": n} for n in range(8, 16)])
    def test_it_spends_nothing_a_limited_run_would_need(self, run, limit):
        def answer(mode):
            models = Models(
                investigator=ASK_FOR_THE_TRUNK,
                evidence_probe=_read("fluted_muscular"),
                confidence_reviewer=[REREAD, CONTENT],
            )
            return run(models, mode, **limit)

        shadow, released = answer(InvestigationMode.SHADOW), answer(InvestigationMode.OFF)
        assert shadow.response == released.response
        assert shadow.state.retries == released.state.retries
        assert _rounds(shadow)[0].stop_reason is StopReason.SPEND_LIMIT_REACHED

    def test_it_takes_no_time_a_run_with_a_deadline_would_need(self, run):
        models = Models(investigator=ASK_FOR_THE_TRUNK, evidence_probe=_read("fluted_muscular"))
        shadow = run(models, InvestigationMode.SHADOW, deadline_seconds=600)
        assert models.of("investigator") == models.of("evidence_probe") == []
        assert shadow.response == run(Models(), InvestigationMode.OFF).response
        assert shadow.state.budget_stops == ()
        (only,) = _rounds(shadow)
        assert (only.applied, only.stop_reason) == (False, StopReason.SPEND_LIMIT_REACHED)

    @pytest.mark.parametrize("node", ["investigator", "evidence_probe"])
    def test_a_provider_that_fails_it_does_not_cost_the_answer(self, run, node):
        down = ProviderUnavailableError("connection refused")
        scripted = {"investigator": ASK_FOR_THE_TRUNK, node: down}
        shadow = run(Models(**scripted), InvestigationMode.SHADOW)
        assert shadow.response == run(Models(), InvestigationMode.OFF).response
        assert _rounds(shadow)[0].stop_reason is StopReason.PROVIDER_FAILED
        # The answer goes without the call. The account of what the run used does not.
        calls = [call for event in shadow.trace.events for call in event.provider_calls]
        assert [call.node for call in calls if call.failure == "ProviderUnavailableError"] == [node]
        # Enabled, the answer would rest on the call, so its failure is the run's.
        with pytest.raises(ProviderUnavailableError):
            run(Models(**scripted))


def test_off_leaves_every_prompt_and_call_as_released(run):
    """The flag's contract. The nodes and prompts exist and nothing reaches them."""
    models = Models()
    result = run(models, InvestigationMode.OFF)
    assert [call.node for call in models.calls][:3] == [
        "planner",
        "evidence_extractor",
        "candidate_generator",
    ]
    assert {"investigator", "evidence_probe"}.isdisjoint(result.trace.executed_nodes)
    for call in models.calls:
        assert "Second looks already made" not in call.prompt
        assert "Alternatives raised" not in call.prompt


def test_a_case_without_photographs_has_nothing_to_look_at(run, case):
    given = case.model_copy(update={"images": ()})
    described = {
        key: value
        for key, value in _seen("obs-1", "trunk.form", "massive").items()
        if key != "image_id"
    }
    models = Models(
        evidence_extractor=_packet(
            {**described, "source": "user"},
            subjects=[{"subject_id": "standing_tree", "kind": "standing_tree"}],
        )
    )
    result = run(models, given=given)
    assert models.of("investigator") == []
    assert _decision(result).status not in NAMED


class TestReplayOfAShadowRound:
    @pytest.fixture
    def shadowed(self, run):
        return run(
            Models(investigator=ASK_FOR_THE_TRUNK, evidence_probe=_read("fluted_muscular")),
            InvestigationMode.SHADOW,
        )

    @pytest.mark.parametrize("reviews", ["recorded", "neutral"])
    def test_one_the_deadline_left_out_is_not_asked_for(self, run, config, repo_root, reviews):
        live = run(Models(), InvestigationMode.SHADOW, deadline_seconds=600)
        record = TestReplay._record(live)
        state = asyncio.run(
            replay(record, config=config, root=repo_root, reviews=reviews, settings="recorded")
        )
        assert state.investigations == ()
        assert state.decisions == live.state.decisions

    def test_one_that_ran_under_a_deadline_is_replayed(self, shadowed, config, repo_root):
        """From a trace written before a deadline left the round out."""
        record = TestReplay._record(shadowed)
        record.trace["runtime_identity"]["config"]["graph"]["deadline_seconds"] = 600.0
        state = asyncio.run(
            replay(record, config=config, root=repo_root, reviews="recorded", settings="recorded")
        )
        assert state.investigations[0].ledger == shadowed.state.investigations[0].ledger
        assert state.decisions == shadowed.state.decisions

    def test_a_deadline_that_leaves_one_unread_is_named(self, shadowed, config, repo_root):
        limited = config.graph.model_copy(
            update={"investigation": InvestigationMode.SHADOW, "deadline_seconds": 600.0}
        )
        with pytest.raises(ReplayUnavailableError, match=r"round 1.*graph\.deadline_seconds"):
            asyncio.run(
                replay(
                    TestReplay._record(shadowed),
                    config=config.model_copy(update={"graph": limited}),
                    root=repo_root,
                    reviews="recorded",
                )
            )


class TestReplay:
    @pytest.fixture
    def live(self, run):
        return run(
            Models(
                investigator=[STOP, ASK_FOR_THE_TRUNK, STOP],
                candidate_generator=[BEFORE, _ranked(("carpinus", ["obs-1", "look-2-1"]))],
                evidence_probe=_read("fluted_muscular", check_id="c2-1"),
                confidence_reviewer=[REREAD, CONTENT],
            )
        )

    @staticmethod
    def _record(live) -> StoredRecord:
        trace = json.loads(live.trace.model_dump_json())
        return StoredRecord("investigated", "inline", trace, (), False)

    def test_a_recorded_investigation_is_checked_and_merged_again(self, live, config, repo_root):
        record = self._record(live)
        state = asyncio.run(
            replay(record, config=config, root=repo_root, reviews="recorded", settings="recorded")
        )
        assert state.evidence == live.state.evidence
        assert state.decisions == live.state.decisions
        assert state.investigations[1].ledger == live.state.investigations[1].ledger
        assert not any("raw_evidence" in gap for gap in replay_gaps(record.trace, "recorded"))

    def test_a_review_cannot_move_between_revisions_of_the_same_pass(self, run):
        live = run(
            Models(
                candidate_generator=[BEFORE, AFTER],
                investigator=[ASK_FOR_THE_TRUNK, STOP],
                evidence_probe=_read("fluted_muscular"),
            )
        )
        trace = self._record(live).trace
        assert [row["retry_index"] for row in trace["evidence_history"]] == [0, 0]
        assert trace["review_rounds"][0]["evidence_revision"] == 2
        trace["review_rounds"][0]["evidence_revision"] = 1
        with pytest.raises(ReplayUnavailableError, match="review_rounds: revision 1"):
            fixture_from_trace(trace, reviews="recorded")
        assert any(gap.startswith("review_rounds:") for gap in replay_gaps(trace, "recorded"))

    def test_a_review_cannot_borrow_the_evidence_its_correction_will_add(self, live):
        trace = self._record(live).trace
        assert [row["retry_index"] for row in trace["evidence_history"]] == [0, 1]
        trace["review_rounds"][0]["evidence_revision"] = 2
        with pytest.raises(ReplayUnavailableError, match="review_rounds: revision 2"):
            fixture_from_trace(trace, reviews="recorded")

    def test_a_correction_that_found_nothing_replays_both_reviews_of_one_packet(
        self, run, config, repo_root
    ):
        live = run(
            Models(
                investigator=[STOP, ASK_FOR_THE_TRUNK],
                evidence_probe=_read(None, check_id="c2-1", outcome="not_resolvable"),
                confidence_reviewer=[REREAD, CONTENT],
            )
        )
        assert [r["evidence_revision"] for r in self._record(live).trace["review_rounds"]] == [1, 1]
        state = asyncio.run(
            replay(
                self._record(live),
                config=config,
                root=repo_root,
                reviews="recorded",
                settings="recorded",
            )
        )
        assert state.decisions == live.state.decisions

    def _as_recorded(self, record, config, repo_root):
        return asyncio.run(
            replay(record, config=config, root=repo_root, reviews="recorded", settings="recorded")
        )

    @pytest.mark.parametrize("lost", ["investigator", "evidence_probe"])
    def test_a_round_that_lost_its_response_is_not_answered_by_the_next(
        self, run, config, repo_root, lost
    ):
        # The first request and every repair of it, and then the round the correction brings.
        broken = [StructuredOutputError("not JSON")] * (1 + REPAIRS)
        looked = _read(None, check_id="c2-1", outcome="not_resolvable")
        scripted = {
            "investigator": [ASK_FOR_THE_TRUNK, ASK_FOR_THE_TRUNK],
            "evidence_probe": looked,
            lost: [*broken, ASK_FOR_THE_TRUNK if lost == "investigator" else looked],
        }
        live = run(Models(confidence_reviewer=[REREAD, CONTENT], **scripted))
        assert [r.stop_reason for r in _rounds(live)] == [
            StopReason.UNUSABLE_RESPONSE,
            StopReason.NO_NEW_INFORMATION,
        ]
        record = self._record(live)
        reason = "round 1 ended in unusable_response"
        with pytest.raises(ReplayUnavailableError, match=reason):
            self._as_recorded(record, config, repo_root)
        assert any(reason in gap for gap in replay_gaps(record.trace, "recorded"))

    @pytest.mark.parametrize("lost", ["investigator", "evidence_probe"])
    def test_a_shadow_round_that_failed_does_not_cost_the_replay(
        self, run, config, repo_root, lost
    ):
        """No round follows it and the answer never depended on it."""
        down = ProviderUnavailableError("connection refused")
        scripted = {"investigator": ASK_FOR_THE_TRUNK, lost: down}
        live = run(Models(**scripted), InvestigationMode.SHADOW)
        assert _rounds(live)[0].stop_reason is StopReason.PROVIDER_FAILED
        record = self._record(live)
        again = self._as_recorded(record, config, repo_root)
        assert (again.decisions, again.evidence) == (live.state.decisions, live.state.evidence)
        assert not any("investigation" in gap for gap in replay_gaps(record.trace, "recorded"))

    @pytest.mark.parametrize(
        ("refused_then", "readings", "refused_now"),
        [
            # The shape would be read as the density was, and the other way round.
            ((), ["dense", "round"], ("crown.density",)),
            (("crown.density",), ["round"], ()),
            # Nobody looked, which is not a look that came back empty.
            (("crown.density", "crown.shape"), [], ()),
        ],
    )
    def test_a_reading_answers_only_the_check_it_was_made_for(
        self, run, config, repo_root, monkeypatch, refused_then, readings, refused_now
    ):
        """Checks are numbered as they are accepted, so another rule renumbers them."""

        def refuse(features):
            def admit(checks, *args, **kwargs):
                left = [check for check in checks if check.feature not in features]
                return admit_checks(left, *args, **kwargs)

            monkeypatch.setattr(investigator, "admit_checks", admit)

        checks = [
            _check(feature, check_id=feature.replace(".", "-"))
            for feature in ("crown.density", "crown.shape")
        ]
        report = [
            result
            for index, value in enumerate(readings, start=1)
            for result in _read(value, check_id=f"c1-{index}")["results"]
        ]
        refuse(refused_then)
        live = run(
            Models(
                investigator=[{"checks": checks}, STOP],
                candidate_generator=[BEFORE, AFTER],
                evidence_probe={"results": report},
            )
        )
        record = self._record(live)
        again = self._as_recorded(record, config, repo_root)
        assert again.investigations[0].ledger == _rounds(live)[0].ledger
        refuse(refused_now)
        with pytest.raises(ReplayUnavailableError, match="round 1 accepts other checks"):
            self._as_recorded(record, config, repo_root)

    def test_a_recorded_citation_is_not_read_as_one_of_something_else(
        self, run, config, repo_root, monkeypatch
    ):
        """A look could once take the id of an inference, and the candidates cited it by that."""
        taken = {"inference_id": "look-1-1", "claim": "smooth_bark", "derived_from": ["obs-1"]}
        models = Models(
            evidence_extractor={**PACKET, "inferences": [taken]},
            investigator=[ASK_FOR_THE_TRUNK, STOP],
            candidate_generator=[BEFORE, AFTER],
            evidence_probe=_read("fluted_muscular"),
        )
        with monkeypatch.context() as then:
            then.setattr(evidence_ledger, "_free_id", lambda *_: "look-1-1")
            record = self._record(run(models))
            self._as_recorded(record, config, repo_root)
        with pytest.raises(ReplayUnavailableError, match="round 1 adds other readings"):
            self._as_recorded(record, config, repo_root)

    @pytest.fixture
    def counted_twice(self, run, monkeypatch):
        """A run of a ledger that kept both closer readings of one leaf. Today's keeps one."""

        def _run(mode):
            looks = [
                _check("leaf.shape", "p2", check_id=key, rechecks=key) for key in ("obs-2", "obs-3")
            ]
            read = [
                row
                for check_id, trust in (("c1-1", "low"), ("c1-2", "high"))
                for row in _read(
                    "cordate_serrate",
                    check_id=check_id,
                    attachment="confirmed_attached",
                    reliability=trust,
                )["results"]
            ]
            models = Models(
                evidence_extractor=_packet(BARK, *_one_leaf_read_twice()),
                candidate_generator=[
                    _ranked(("tilia", ["obs-2"])),
                    _ranked(("tilia", ["obs-2", "look-1-2"])),
                ],
                investigator=[{"checks": looks}, STOP],
                evidence_probe={"results": read},
            )
            with monkeypatch.context() as then:
                then.setattr(evidence_ledger, "_duplicate_refinements", lambda *_, **__: set())
                return run(models, mode)

        return _run

    def test_a_reading_the_candidates_cited_cannot_go_missing(
        self, counted_twice, config, repo_root
    ):
        live = counted_twice(InvestigationMode.ENABLED)
        assert _decision(live).selected_taxon == "tilia"
        assert [entry.observation_id for entry in _rounds(live)[0].ledger] == [
            "look-1-1",
            "look-1-2",
        ]
        with pytest.raises(ReplayUnavailableError, match="round 1 adds other readings"):
            self._as_recorded(self._record(live), config, repo_root)

    def test_a_shadow_round_may_come_to_other_readings(self, counted_twice, config, repo_root):
        """Nobody was given the readings of a round that was only recorded."""
        live = counted_twice(InvestigationMode.SHADOW)
        state = self._as_recorded(self._record(live), config, repo_root)
        assert state.investigations[0].ledger != _rounds(live)[0].ledger
        assert state.decisions == live.state.decisions

    def test_a_setting_that_changes_the_checks_is_named_with_the_reason(
        self, run, config, repo_root
    ):
        checks = [_check("crown.density"), _check("crown.shape", check_id="crown")]
        live = run(
            Models(
                investigator=[{"checks": checks}, STOP],
                candidate_generator=[BEFORE, AFTER],
                evidence_probe=_read("dense"),
            )
        )
        fewer = config.graph.model_copy(
            update={"investigation": InvestigationMode.ENABLED, "investigation_max_checks": 1}
        )
        reason = r"round 1 accepts other checks.*graph\.investigation_max_checks"
        with pytest.raises(ReplayUnavailableError, match=reason):
            asyncio.run(
                replay(
                    self._record(live),
                    config=config.model_copy(update={"graph": fewer}),
                    root=repo_root,
                    reviews="recorded",
                )
            )

    def test_a_region_worded_otherwise_is_still_the_same_look(self, live, config, repo_root):
        record = self._record(live)
        looks = record.trace["investigations"][1]
        for check in (*looks["plan"]["checks"], *looks["accepted"]):
            # Shown to the probe by the run, and withheld today.
            check["region"] = "beside the hornbeam"
        state = self._as_recorded(record, config, repo_root)
        assert state.investigations[1].accepted[0].region is None
        assert state.investigations[1].ledger == live.state.investigations[1].ledger

    @pytest.fixture
    def disputed(self, run):
        """A trusted acorn rules beech out, and a look disputes it. Nothing is named."""
        return run(
            Models(
                evidence_extractor=_with_a_reading_against_beech("fruit.type", "acorn"),
                candidate_generator=_ranked(("fagus", ["obs-1"])),
                investigator=[{"checks": [_check("fruit.type", "p2", rechecks="obs-9")]}, STOP],
                evidence_probe=_read("winged_samara"),
            )
        )

    def test_a_stored_trace_remembers_what_a_disputed_reading_ruled_out(
        self, disputed, config, repo_root, knowledge
    ):
        record = self._record(disputed)
        (proposed,) = disputed.state.proposed_candidate_sets
        packet = packet_from_trace(record.trace)
        assert not validate_candidate_set(proposed, packet, knowledge).candidates
        state = asyncio.run(
            replay(record, config=config, root=repo_root, reviews="recorded", settings="recorded")
        )
        assert state.decisions == disputed.state.decisions
        assert any(gap.startswith("objections:") for gap in replay_gaps(record.trace))

    def test_only_a_neutral_replay_can_use_the_packets_alone_for_an_addition(self, run):
        live = run(
            Models(
                evidence_extractor={**PACKET, "absent_features": ["trunk.form", "fruit.type"]},
                investigator=[ASK_FOR_THE_TRUNK, STOP],
                candidate_generator=[BEFORE, AFTER],
                evidence_probe=_read("fluted_muscular"),
            )
        )
        trace = dict(self._record(live).trace)
        del trace["investigations"]
        fixture = fixture_from_trace(trace)
        packet = fixture["responses"]["primary:evidence_extractor"]
        assert packet["absent_features"] == ["fruit.type"]
        assert packet["observations"][-1]["observation_id"] == "look-1-1"
        assert not any(gap.startswith("investigations:") for gap in replay_gaps(trace))
        with pytest.raises(ReplayUnavailableError, match="investigations:"):
            fixture_from_trace(trace, reviews="recorded")

    @pytest.mark.parametrize("missing", ["investigations", "evidence_history"])
    @pytest.mark.parametrize("reviews", ["recorded", "neutral"])
    def test_a_disputed_reading_needs_the_round_and_the_packet_it_changed(
        self, disputed, missing, reviews
    ):
        trace = dict(self._record(disputed).trace)
        del trace[missing]
        with pytest.raises(ReplayUnavailableError, match="investigations:"):
            packet_from_trace(trace)
        with pytest.raises(ReplayUnavailableError, match="investigations:"):
            fixture_from_trace(trace, reviews=reviews)
        assert any(gap.startswith("investigations:") for gap in replay_gaps(trace, reviews))

    def test_a_round_cannot_cite_an_absent_packet_in_neutral_mode(self, disputed):
        trace = self._record(disputed).trace
        trace["investigations"][0]["evidence_revision"] = 99
        with pytest.raises(ReplayUnavailableError, match="investigations:"):
            fixture_from_trace(trace)

    @pytest.mark.parametrize(
        ("field", "other"),
        [("subject_id", "neighbour"), ("image_id", "p1"), ("feature", "leaf.type")],
    )
    def test_a_dispute_must_belong_to_its_accepted_check(self, disputed, field, other):
        trace = self._record(disputed).trace
        trace["investigations"][0]["accepted"][0][field] = other
        with pytest.raises(ReplayUnavailableError, match="objections:"):
            fixture_from_trace(trace, reviews="recorded")

    @pytest.mark.parametrize("rechecked", ["missing", "obs-2"])
    @pytest.mark.parametrize("reviews", ["recorded", "neutral"])
    def test_a_dispute_cannot_be_applied_to_a_missing_or_unrelated_reading(
        self, disputed, reviews, rechecked
    ):
        trace = self._record(disputed).trace
        trace["investigations"][0]["ledger"][0]["rechecked_id"] = rechecked
        with pytest.raises(ReplayUnavailableError, match="objections:"):
            fixture_from_trace(trace, reviews=reviews)
        assert any(gap.startswith("objections:") for gap in replay_gaps(trace, reviews))

    @pytest.fixture
    def disputed_beside_a_poor_one(self, run):
        """The trusted acorn is disputed. Beside it is one nobody could make out."""
        scene = _with_a_reading_against_beech("fruit.type", "acorn")
        poor = {"attachment": "confirmed_attached", "reliability": "low", "visibility": "obscured"}
        scene["observations"].append(_seen("obs-10", "fruit.type", "acorn", "p2", **poor))
        return run(
            Models(
                evidence_extractor=scene,
                candidate_generator=_ranked(("fagus", ["obs-1"])),
                investigator=[{"checks": [_check("fruit.type", "p2", rechecks="obs-9")]}, STOP],
                evidence_probe=_read("winged_samara"),
            )
        )

    @pytest.mark.parametrize(
        ("damage", "reason"),
        [
            ({"rechecked_id": "obs-10"}, "objections: no matching original reading in round 1"),
            ({"still_objects": False}, "objections: round 1 lowered other readings"),
        ],
        ids=["moved_to_the_reading_beside_it", "lost"],
    )
    def test_an_objection_belongs_to_the_reading_that_was_lowered(
        self, disputed_beside_a_poor_one, damage, reason
    ):
        trace = self._record(disputed_beside_a_poor_one).trace
        assert objections_from_trace(trace)[0].reliability is Reliability.HIGH
        trace["investigations"][0]["ledger"][0].update(damage)
        with pytest.raises(ReplayUnavailableError, match=reason):
            packet_from_trace(trace)
        for reviews in ("recorded", "neutral"):
            with pytest.raises(ReplayUnavailableError, match=reason):
                fixture_from_trace(trace, reviews=reviews)
            assert any(gap.startswith(reason) for gap in replay_gaps(trace, reviews))

    def test_an_identical_reading_on_another_tree_cannot_inherit_an_objection(self, run):
        scene = _with_a_reading_against_beech("fruit.type", "acorn")
        scene["subjects"].append(
            {"subject_id": "neighbour", "kind": "standing_tree", "image_ids": ["p2"]}
        )
        scene["observations"].append(
            _seen(
                "other",
                "fruit.type",
                "acorn",
                "p2",
                subject_id="neighbour",
                attachment="confirmed_attached",
            )
        )
        live = run(
            Models(
                evidence_extractor=scene,
                investigator=[{"checks": [_check("fruit.type", "p2", rechecks="obs-9")]}, STOP],
                evidence_probe=_read("winged_samara"),
            )
        )
        trace = self._record(live).trace
        entry = trace["investigations"][0]["ledger"][0]
        assert entry["still_objects"] and entry["rechecked_id"] == "obs-9"
        entry["rechecked_id"] = "other"
        reason = "objections: no matching original reading"
        with pytest.raises(ReplayUnavailableError, match=reason):
            packet_from_trace(trace)
        for reviews in ("recorded", "neutral"):
            with pytest.raises(ReplayUnavailableError, match=reason):
                fixture_from_trace(trace, reviews=reviews)
            assert any(gap.startswith(reason) for gap in replay_gaps(trace, reviews))

    @pytest.mark.parametrize("prior_look", [False, True])
    def test_a_dispute_can_follow_a_loose_part_to_the_tree_it_was_credited_to(
        self, run, case, config, repo_root, prior_look
    ):
        # The doubtful reading keeps the part a separate subject after the fruit was credited.
        margin = _seen(
            "obs-4",
            "leaf.margin",
            "serrate",
            "p2",
            subject_id="in_the_hand",
            attachment="confirmed_detached",
            reliability="low",
        )
        plan = {"checks": [_check("fruit.type", "p2", subject_id="in_the_hand")]}
        reply = _read("winged_samara", check_id="c2-1" if prior_look else "c1-1", **IN_A_HAND)
        live = run(
            Models(
                evidence_extractor=_trunk_and_a_loose_part(_fruit(), margin),
                investigator=[ASK_FOR_THE_TRUNK, plan, STOP] if prior_look else [plan, STOP],
                evidence_probe=[_read("fluted_muscular"), reply] if prior_look else reply,
            ),
            given=case.model_copy(update={"part_attestations": (WORD,)}),
        )
        dispute = _rounds(live)[1 if prior_look else 0]
        assert dispute.accepted[0].rechecks is None
        assert dispute.ledger[0].rechecked_id == "obs-3"
        assert dispute.ledger[0].still_objects
        replayed = self._as_recorded(self._record(live), config, repo_root)
        assert replayed.objections == live.state.objections

    def test_a_look_the_uploader_vouched_for_is_credited_again(self, run, case, config, repo_root):
        told = case.model_copy(update={"part_attestations": (WORD,)})
        live = run(_a_look_at_the_fruit(), given=told)
        state = asyncio.run(
            replay(
                self._record(live),
                config=config,
                root=repo_root,
                reviews="recorded",
                settings="recorded",
            )
        )
        credited = state.evidence.observations[-1]
        assert (credited.observation_id, credited.subject_id, credited.attachment) == (
            "look-1-1",
            "standing_tree",
            AttachmentStatus.USER_ATTESTED,
        )
        assert state.evidence == live.state.evidence
        assert state.decisions == live.state.decisions

    @pytest.mark.parametrize("settings", ["configured", "recorded"])
    def test_a_neutral_replay_starts_from_the_evidence_it_left(
        self, live, config, repo_root, settings
    ):
        state = asyncio.run(
            replay(self._record(live), config=config, root=repo_root, settings=settings)
        )
        assert {o.value for o in state.evidence.observations} == {
            o.value for o in live.state.evidence.observations
        }
        assert state.decisions[0].selected_taxon == "carpinus"

    @pytest.fixture
    def vouched(self, run, case):
        """Beech is named by a picked leaf the uploader vouched for. A look adds to it."""
        leaf = _seen(
            "obs-2",
            "leaf.shape",
            "oval_entire_wavy_margin",
            "p2",
            subject_id="picked_leaf",
            attachment="confirmed_detached",
        )
        subjects = [
            {"subject_id": "standing_tree", "kind": "standing_tree", "image_ids": ["p1"]},
            {"subject_id": "picked_leaf", "kind": "detached_part", "image_ids": ["p2"]},
        ]
        statement = PartAttestation(
            attestation_id="attest-1", part_image_ids=("p2",), tree_image_ids=("p1",)
        )
        return run(
            Models(
                evidence_extractor=_packet(
                    _seen("obs-1", "trunk.form", "straight_cylindrical"), leaf, subjects=subjects
                ),
                candidate_generator=_ranked(("fagus", ["obs-1", "obs-2"])),
                investigator=[{"checks": [_check("crown.density")]}, STOP],
                evidence_probe=_read("dense"),
            ),
            given=case.model_copy(update={"part_attestations": (statement,)}),
        )

    @pytest.mark.parametrize(
        ("scene", "named", "lost"),
        [("disputed", None, "objections"), ("vouched", "fagus", "field_attestation")],
    )
    def test_evidence_only_code_could_set_is_replayed_as_recorded_or_not_at_all(
        self, request, config, repo_root, scene, named, lost
    ):
        """Handed back as an extraction it would name a ruled-out tree, or lose the vouched leaf."""
        live = request.getfixturevalue(scene)
        assert _decision(live).selected_taxon == named
        record = self._record(live)
        for settings in ("configured", "recorded"):
            with pytest.raises(ReplayUnavailableError, match=rf"^{lost}: .*recorded reviews"):
                asyncio.run(replay(record, config=config, root=repo_root, settings=settings))
        assert any(gap.startswith(f"{lost}: ") for gap in replay_gaps(record.trace))
        state = asyncio.run(
            replay(record, config=config, root=repo_root, reviews="recorded", settings="recorded")
        )
        assert state.evidence == live.state.evidence
        assert state.decisions == live.state.decisions

    def test_the_audit_reports_the_refusal_and_scores_nothing(
        self, disputed, tmp_path, config, repo_root, knowledge
    ):
        stored = tmp_path / "disputed.json"
        stored.write_text(json.dumps({"result": {"trace": self._record(disputed).trace}}))
        (report,) = asyncio.run(
            build_reports([stored], knowledge, config=config, root=repo_root, with_replay=True)
        )
        assert report.replay_unavailable
        assert (report.replay_unavailable_reason or "").startswith("objections: ")
        assert report.replayed == ()

    @pytest.mark.parametrize("with_replay", [True, False])
    @pytest.mark.parametrize("damage", ["unrelated", "invalid"])
    def test_a_damaged_objection_does_not_change_the_audit_of_other_cases(
        self, disputed, tmp_path, config, repo_root, knowledge, with_replay, damage
    ):
        trace = self._record(disputed).trace
        for name in ("good", "broken"):
            if name == "broken":
                trace["investigations"][0]["ledger"][0]["rechecked_id"] = (
                    "missing" if damage == "unrelated" else "invalid id"
                )
            (tmp_path / f"{name}.json").write_text(
                json.dumps({"case_id": name, "result": {"trace": trace}})
            )
        broken, good = asyncio.run(
            build_reports(
                [tmp_path], knowledge, config=config, root=repo_root, with_replay=with_replay
            )
        )
        assert broken.case_id == "broken"
        reason = "objections" if damage == "unrelated" else "evidence"
        assert (broken.audit_unavailable_reason or "").startswith(f"{reason}: ")
        assert broken.audit.observations == ()
        assert broken.replay_unavailable == with_replay
        assert broken.replayed_grade is None
        assert good.audit.observations
        assert good.audit_unavailable_reason is None

    @pytest.mark.parametrize("damage", ["photograph", "statement"])
    def test_a_case_that_cannot_be_rebuilt_costs_only_its_replay(
        self, vouched, tmp_path, config, repo_root, knowledge, damage
    ):
        trace = self._record(vouched).trace
        for name in ("good", "broken"):
            if name == "broken" and damage == "photograph":
                trace["evidence_observations"][0]["image_id"] = "not an id"
            elif name == "broken":
                trace["evidence_history"][0]["attestations"][0]["part_image_ids"] = []
            (tmp_path / f"{name}.json").write_text(
                json.dumps({"case_id": name, "result": {"trace": trace}})
            )
        broken, good = asyncio.run(
            build_reports(
                [tmp_path],
                knowledge,
                config=config,
                root=repo_root,
                with_replay=True,
                reviews="recorded",
                settings="recorded",
            )
        )
        assert (broken.replay_unavailable_reason or "").startswith("evidence: invalid ")
        assert broken.audit_unavailable_reason is None
        assert broken.audit.observations
        assert good.replayed
