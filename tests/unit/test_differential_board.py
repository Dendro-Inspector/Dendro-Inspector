"""What code tells the investigator is open, from the shipped cards and nothing else."""

from __future__ import annotations

import pytest

from dendro_inspector.knowledge.blinding import names_a_taxon, taxon_names
from dendro_inspector.knowledge.differential import MAX_QUESTIONS_PER_SUBJECT, build_board
from dendro_inspector.knowledge.taxon_cards import card_value_vocabulary
from dendro_inspector.schemas.candidates import Candidate, CandidateSet, SupportStrength
from dendro_inspector.schemas.evidence import (
    AttachmentStatus,
    EvidencePacket,
    Observation,
    ObservationSource,
    Reliability,
    Subject,
    Visibility,
    requires_wood_surface,
)
from dendro_inspector.schemas.investigation import HypothesisStatus, RaisedHypothesis
from dendro_inspector.schemas.taxon import Resolution


def _seen(observation_id, feature, value, image_id="p1", subject_id="tree"):
    return Observation(
        observation_id=observation_id,
        subject_id=subject_id,
        feature=feature,
        value=value,
        source=ObservationSource.IMAGE,
        image_id=image_id,
        visibility=Visibility.CLEAR,
        reliability=Reliability.HIGH,
        attachment=(
            AttachmentStatus.CONFIRMED_ATTACHED
            if feature.split(".")[0] in {"leaf", "fruit"}
            else None
        ),
    )


def _ranked(subject_id, *taxa):
    return CandidateSet(
        subject_id=subject_id,
        candidates=tuple(
            Candidate(
                taxon=taxon,
                resolution=Resolution.GENUS,
                supporting_evidence_ids=(),
                score=SupportStrength.WEAK,
                rank=rank,
            )
            for rank, taxon in enumerate(taxa, start=1)
        ),
    )


def _board(
    knowledge, observations, *, proposed=(), admitted=(), raised=(), subjects=("tree",), **more
):
    packet = EvidencePacket(
        subjects=tuple(Subject(subject_id=s) for s in subjects), observations=observations
    )
    return build_board(
        packet,
        knowledge,
        image_ids=("p1", "p2", "p3"),
        proposed=proposed,
        admitted=admitted,
        raised=raised,
        **more,
    )


SMOOTH = _seen("obs-1", "bark.texture", "smooth_grey")
LEAF = _seen("obs-2", "leaf.type", "broadleaf_simple", "p2")


class TestHypotheses:
    def test_each_states_where_it_stands(self, knowledge):
        ranked = _ranked("tree", "fagus", "quercus", "zelkova")
        board = _board(
            knowledge,
            (SMOOTH,),
            proposed=(ranked,),
            admitted=(_ranked("tree", "fagus"),),
            raised=(RaisedHypothesis(subject_id="tree", taxon="carpinus", reason="Smooth."),),
        )
        standing = {view.taxon: view.status for view in board.hypotheses}
        # Other cards the smooth bark opens are listed as well, all of them unproposed.
        assert {t: standing[t] for t in ("fagus", "quercus", "zelkova", "carpinus")} == {
            "fagus": HypothesisStatus.ADMITTED,
            "quercus": HypothesisStatus.NOT_ADMITTED,
            "zelkova": HypothesisStatus.NO_CARD,
            "carpinus": HypothesisStatus.NOT_PROPOSED,
        }

    def test_a_card_the_evidence_opens_is_listed_though_nobody_proposed_it(self, knowledge):
        board = _board(knowledge, (SMOOTH,), proposed=(_ranked("tree", "quercus"),))
        (beech,) = [view for view in board.hypotheses if view.taxon == "fagus"]
        assert beech.status is HypothesisStatus.NOT_PROPOSED
        assert beech.distinguishing_evidence_ids == ("obs-1",)

    def test_subjects_are_kept_apart(self, knowledge):
        other = _seen("obs-9", "leaf.type", "compound_pinnate", "p3", "neighbour")
        board = _board(
            knowledge,
            (SMOOTH, other),
            admitted=(_ranked("tree", "fagus"), _ranked("neighbour", "fraxinus")),
            subjects=("tree", "neighbour"),
        )
        ash = [view.subject_id for view in board.hypotheses if view.taxon == "fraxinus"]
        assert ash == ["neighbour"]
        assert all(
            "fraxinus" not in question.bears_on
            for question in board.questions
            if question.subject_id == "tree"
        )


class TestQuestions:
    def test_a_distinguishing_feature_of_a_photographed_organ_comes_first(self, knowledge):
        board = _board(knowledge, (SMOOTH, LEAF), admitted=(_ranked("tree", "fagus", "carpinus"),))
        first = board.questions[0]
        assert first.feature == "leaf.shape"
        assert first.organ_seen_on == ("p2",)
        assert {"fagus", "carpinus"} <= set(first.bears_on)

    def test_a_trusted_reading_closes_the_question_and_a_failed_one_does_not(self, knowledge):
        admitted = (_ranked("tree", "fagus", "carpinus"),)
        read = _seen("obs-3", "leaf.shape", "oval_entire_wavy_margin", "p2")
        failed = _seen("obs-3", "leaf.shape", "not_visible", "p2")
        closed = _board(knowledge, (SMOOTH, LEAF, read), admitted=admitted)
        still_open = _board(knowledge, (SMOOTH, LEAF, failed), admitted=admitted)
        assert "leaf.shape" not in {q.feature for q in closed.questions}
        assert "leaf.shape" in {q.feature for q in still_open.questions}

    @pytest.mark.parametrize(
        "update",
        [
            {"source": ObservationSource.USER},
            {"source": ObservationSource.METADATA},
            {"source": ObservationSource.EXTERNAL_CONTEXT},
            {"visibility": Visibility.NOT_VISIBLE},
            {"value": "absent"},
            {"value": "not_in_frame"},
            {"value": "not_seen"},
            {"value": "not_visible"},
            {"value": "none_seen"},
            {"value": "none_visible"},
            {"value": "not_visible_on_subject"},
        ],
    )
    def test_a_photo_reference_alone_cannot_put_an_organ_in_view(self, knowledge, update):
        observations = (SMOOTH, LEAF.model_copy(update=update))
        admitted = (_ranked("tree", "fagus", "carpinus"),)
        every = _board(knowledge, observations, admitted=admitted, question_limit=None).questions
        first = _board(knowledge, observations, admitted=admitted, question_limit=1).questions
        assert first == every[:1]
        assert first[0].organ_seen_on == ("p1",)
        assert next(q for q in every if q.feature == "leaf.shape").organ_seen_on == ()

    def test_a_visible_organ_can_have_an_unresolved_feature_or_owner(self, knowledge):
        unread = _seen("obs-3", "leaf.shape", "not_resolvable", "p2")
        uncertain = _seen("obs-4", "leaf.shape", "oval_entire_wavy_margin", "p3").model_copy(
            update={"attachment": AttachmentStatus.UNKNOWN}
        )
        board = _board(
            knowledge, (SMOOTH, unread, uncertain), admitted=(_ranked("tree", "fagus", "carpinus"),)
        )
        assert board.questions[0].feature == "leaf.shape"
        assert board.questions[0].organ_seen_on == ("p2", "p3")

    def test_they_are_bounded(self, knowledge):
        everything = _ranked("tree", *knowledge.available_taxon_ids())
        board = _board(knowledge, (SMOOTH,), admitted=(everything,))
        assert len(board.questions) == MAX_QUESTIONS_PER_SUBJECT

    def test_the_bound_only_shortens_the_list(self, knowledge):
        admitted = (_ranked("tree", *knowledge.available_taxon_ids()),)
        listed = _board(knowledge, (SMOOTH, LEAF), admitted=admitted).questions
        every = _board(knowledge, (SMOOTH, LEAF), admitted=admitted, question_limit=None).questions
        assert len(every) > MAX_QUESTIONS_PER_SUBJECT
        assert listed == every[:MAX_QUESTIONS_PER_SUBJECT]

    def test_no_hypothesis_leaves_nothing_to_ask(self, knowledge):
        assert _board(knowledge, ()).questions == ()


class TestWhatTheStandingRestsOn:
    def test_two_readings_of_one_photograph_are_one_witness(self, knowledge):
        same_photo = _seen("obs-2", "bark.texture", "smooth_grey")
        other_photo = _seen("obs-3", "bark.texture", "smooth_grey", "p2")
        once = _board(knowledge, (SMOOTH, same_photo))
        twice = _board(knowledge, (SMOOTH, same_photo, other_photo))
        assert {row.photographs_agreeing for row in once.pivotal} == {1}
        assert {row.photographs_agreeing for row in twice.pivotal} == {2}

    @pytest.mark.parametrize(
        "update",
        [
            {"source": ObservationSource.USER},
            {"visibility": Visibility.NOT_VISIBLE},
            {"visibility": Visibility.OBSCURED},
            {"attachment": AttachmentStatus.UNKNOWN},
            {"attachment": AttachmentStatus.CONFIRMED_DETACHED},
        ],
    )
    def test_a_second_photo_needs_its_own_trusted_reading_to_agree(self, knowledge, update):
        leaf = _seen("obs-3", "leaf.shape", "oval_entire_wavy_margin", "p1")
        other = leaf.model_copy(update={"observation_id": "obs-4", "image_id": "p2", **update})
        board = _board(knowledge, (leaf, other), admitted=(_ranked("tree", "fagus"),))
        row = next(row for row in board.pivotal if row.observation_id == "obs-3")
        assert row.photographs_agreeing == 1

    def test_a_contradiction_is_named_with_the_hypothesis_it_speaks_against(self, knowledge):
        serrate = _seen("obs-3", "leaf.shape", "oval_serrate_strong_veins", "p2")
        board = _board(knowledge, (SMOOTH, serrate), admitted=(_ranked("tree", "fagus"),))
        (row,) = [row for row in board.pivotal if row.observation_id == "obs-3"]
        assert "fagus" in row.contradicts
        assert row.photographs_agreeing == 1

    def test_a_disputed_reading_can_still_object_without_providing_support(self, knowledge):
        serrate = _seen("obs-3", "leaf.shape", "oval_serrate_strong_veins", "p2")
        disputed = serrate.model_copy(update={"visibility": Visibility.OBSCURED})
        board = _board(knowledge, (SMOOTH, disputed), admitted=(_ranked("tree", "fagus"),))
        row = next(row for row in board.pivotal if row.observation_id == "obs-3")
        assert "fagus" in row.contradicts
        assert row.photographs_agreeing == 0


class TestConflicts:
    def test_photographs_that_cannot_both_be_right_are_put_as_a_question(self, knowledge):
        rough = _seen("obs-3", "bark.texture", "coarse_furrowed", "p3")
        (conflict,) = _board(knowledge, (SMOOTH, rough)).conflicts
        assert conflict.feature == "bark.texture"
        assert conflict.image_ids == ("p1", "p3")

    def test_a_general_and_a_narrower_word_do_not_conflict(self, knowledge):
        rows = [(row.feature, row.value, row.broader) for row in knowledge.vocabulary().refinements]
        feature, narrow, broad = next(
            row for row in rows if not requires_wood_surface(row[0]) and "colour" not in row[0]
        )
        board = _board(
            knowledge, (_seen("obs-1", feature, narrow), _seen("obs-2", feature, broad, "p2"))
        )
        assert board.conflicts == ()


def test_photographs_nothing_was_read_from_are_listed(knowledge):
    assert _board(knowledge, (SMOOTH,)).unread_image_ids == ("p2", "p3")


class TestNamesThatWouldGiveTheAnswerAway:
    @pytest.mark.parametrize(
        "text",
        [
            "smooth like a beech",
            "typical Fagus trunk",
            "between the oaks",
            "beeches on the left",
            "under the mulberries",
            "row of wild cherries",
            "horse chestnut leaf",
            "beside a stone fruit tree",
            "leaf of Zelkova",
            "стовбур бука",
        ],
    )
    def test_are_caught(self, knowledge, text):
        assert names_a_taxon(text, taxon_names(knowledge, ("zelkova_serrata",)))

    @pytest.mark.parametrize(
        ("taxon", "text"),
        [
            ("zelkova_serrata", "leaf of Zelkova"),
            ("zelkova-serrata", "leaf of Zelkova"),
            ("japanese_zelkova", "leaf of Zelkova"),
            ("siberian_elm", "under the elms"),
            ("black_walnut", "by the walnut"),
        ],
    )
    def test_the_tree_is_caught_however_an_id_without_a_card_names_it(self, knowledge, taxon, text):
        """In Latin the first word is the genus, and in English the last one is."""
        assert names_a_taxon(text, taxon_names(knowledge, (taxon,)))

    def test_every_name_on_a_card_is_caught_in_the_singular_and_in_the_plural(self, knowledge):
        def plural(name):
            if name.endswith("y"):
                return f"{name.removesuffix('y')}ies"
            return f"{name}es" if name.endswith(("s", "x", "z", "ch", "sh")) else f"{name}s"

        names = taxon_names(knowledge)
        said = [wording for name in names for wording in (name, plural(name))]
        assert "wild cherries" in said
        assert [w for w in said if not names_a_taxon(f"left of the {w} by the gate", names)] == []
        # By the whole name, and not only by a shorter one inside it.
        assert names_a_taxon("row of wild cherries", frozenset({"wild cherry"}))

    def test_a_common_name_used_as_an_id_costs_a_hint_and_no_look(self, knowledge):
        """The first word of a model's id counts as a genus, so `black_walnut` makes "black" one."""
        ids = (*knowledge.declared_names(), "nut_pine", "needle_juniper", "ring_cupped_oak")
        names = taxon_names(knowledge, ids)
        assert names_a_taxon("black furrows at chest height", names)
        assert names_a_taxon("under the nut pine", names)
        cards = knowledge.taxa(knowledge.available_taxon_ids())
        assert [f for f in card_value_vocabulary(cards) if names_a_taxon(f, names)] == []

    def test_the_word_tree_alone_names_none(self, knowledge):
        names = taxon_names(knowledge, ("tree_of_heaven",))
        assert not names_a_taxon("base of the tree, left side", names)
        assert names_a_taxon("beside the tree of heaven", names)

    def test_every_genus_with_a_card_counts_on_its_own(self, knowledge):
        genera = {taxon_id.split("_")[0] for taxon_id in knowledge.available_taxon_ids()}
        assert genera <= taxon_names(knowledge)

    @pytest.mark.parametrize(
        "text",
        [
            "lower trunk, left of the path",
            "white patches above the fork",
            "black furrows at chest height",
            "silver-grey zone near the top",
            "twig at the upper right edge",
            "two cavities above a series of plates",
        ],
    )
    def test_plain_places_are_not(self, knowledge, text):
        assert not names_a_taxon(text, taxon_names(knowledge))


@pytest.mark.parametrize(
    ("taxon", "hint"),
    [
        ("serviceberries", "below the serviceberry"),
        ("witchbushes", "on the witchbush"),
        ("elms", "above an elm"),
        ("japanese_zelkovas", "the zelkova on the left"),
        ("snow-berries", "a snow berry bush"),
        ("serviceberry", "leaf.serviceberries_like"),
    ],
)
def test_probe_recognises_both_numbers_of_a_planned_name(knowledge, taxon, hint):
    names = taxon_names(knowledge, (taxon,))
    assert names_a_taxon(hint, names)
    assert not names_a_taxon("near the elmwood serviceberrywood sign", names)


def test_plural_names_do_not_hide_ordinary_feature_paths(knowledge):
    names = taxon_names(knowledge, ("nut_pines", "tree_of_heaven", "needle_junipers"))
    assert not names_a_taxon("nut.shell_surface", names)
    assert not names_a_taxon("needles.count", names)
    assert not names_a_taxon("top of the tree", names)
