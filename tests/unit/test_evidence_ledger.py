"""What a second look may do to the evidence: add, or take trust away, and never more."""

from __future__ import annotations

from itertools import permutations, product

import pytest

from dendro_inspector.knowledge.evidence_hierarchy import (
    EvidenceTrust,
    observation_trust,
    positive_observations_for,
    requires_attachment,
    resolve_evidence_observations,
)
from dendro_inspector.knowledge.evidence_ledger import (
    admit_checks,
    merge_results,
    question_key,
    refined_readings,
)
from dendro_inspector.knowledge.taxon_cards import match_card
from dendro_inspector.schemas.evidence import (
    AttachmentStatus,
    EvidencePacket,
    Inference,
    Observation,
    ObservationSource,
    Reliability,
    Subject,
    Visibility,
    WoodSurface,
    requires_wood_surface,
)
from dendro_inspector.schemas.investigation import (
    CheckResult,
    EvidenceCheck,
    LedgerEffect,
    SubjectMatch,
)
from dendro_inspector.schemas.taxon import Provenance, ValueRefinement, ValueVocabulary

VOCABULARY = ValueVocabulary(
    refinements=(
        ValueRefinement(feature="leaf.type", value="compound_pinnate", broader="compound"),
        ValueRefinement(feature="leaf.type", value="compound_palmate", broader="compound"),
        ValueRefinement(feature="bark.texture", value="smooth_grey_cracked", broader="smooth_grey"),
        ValueRefinement(feature="wood.colour_zones", value="two_distinct", broader="two"),
        ValueRefinement(feature="rays.visibility", value="prominent_broad", broader="prominent"),
    ),
    provenance=Provenance.model_validate({"source": "test", "source_type": "inferred"}),
)


def _seen(observation_id="obs-1", feature="bark.texture", value="smooth_grey", **more):
    return Observation.model_validate(
        {
            "observation_id": observation_id,
            "subject_id": "tree",
            "feature": feature,
            "value": value,
            "source": ObservationSource.IMAGE,
            "image_id": "p1",
            "visibility": Visibility.CLEAR,
            "reliability": Reliability.HIGH,
            **more,
        }
    )


def _packet(*observations, **more):
    return EvidencePacket(
        subjects=(
            Subject(subject_id="tree", image_ids=("p1", "p2")),
            Subject(subject_id="neighbour", image_ids=("p2",)),
            Subject(subject_id="in_the_hand", image_ids=("p1",)),
        ),
        observations=observations,
        **more,
    )


def _check(feature="bark.texture", image_id="p1", rechecks=None, **more):
    return EvidenceCheck(
        check_id=more.pop("check_id", "c1"),
        subject_id=more.pop("subject_id", "tree"),
        image_id=image_id,
        feature=feature,
        rechecks=rechecks,
        **more,
    )


def _result(value="smooth_grey", **more):
    return CheckResult.model_validate(
        {
            "check_id": "c1",
            "subject_match": "same",
            "outcome": "read",
            "value": value,
            "visibility": "clear",
            "reliability": "high",
            **more,
        }
    )


def _outcome(packet, check, result, **more):
    return merge_results(
        packet,
        (check,),
        {result.check_id: result} if result else {},
        vocabulary=VOCABULARY,
        round_index=1,
        **more,
    )


def _round(packet, *looks, round_index=1, **more):
    """What a round of looks comes to, each given as the check and the reply to it."""
    checks = [check.model_copy(update={"check_id": f"c{n}"}) for n, (check, _) in enumerate(looks)]
    replies = {
        f"c{n}": r.model_copy(update={"check_id": f"c{n}"}) for n, (_, r) in enumerate(looks)
    }
    return merge_results(
        packet, checks, replies, vocabulary=VOCABULARY, round_index=round_index, **more
    )


def _next_round(outcome, asked, *looks, **more):
    """The round after ``outcome``, which came of the checks ``asked``."""
    checks = [check.model_copy(update={"check_id": f"c{n}"}) for n, check in enumerate(asked)]
    refined = refined_readings(checks, outcome.entries)
    return _round(outcome.evidence, *looks, round_index=2, refined=refined, **more)


def _merge(packet, check, result, **more):
    outcome = _outcome(packet, check, result, **more)
    (entry,) = outcome.entries
    return outcome.evidence, entry


class TestANewReading:
    def test_is_added_under_the_check_and_not_under_the_reply(self):
        before = _packet(_seen())
        after, entry = _merge(before, _check("trunk.form", "p2"), _result("fluted_muscular"))
        assert entry.effect is LedgerEffect.ADDED
        added = after.observations[-1]
        assert (added.observation_id, added.subject_id, added.image_id, added.feature) == (
            entry.observation_id,
            "tree",
            "p2",
            "trunk.form",
        )
        assert after.observations[:-1] == before.observations

    def test_is_no_longer_listed_as_absent(self):
        before = _packet(_seen(), absent_features=("trunk.form", "leaf.shape"))
        after, _ = _merge(before, _check("trunk.form"), _result("fluted_muscular"))
        assert after.absent_features == ("leaf.shape",)

    @pytest.mark.parametrize(
        ("changes", "effect"),
        [
            ({"outcome": "not_resolvable", "value": None}, LedgerEffect.NOT_RESOLVED),
            ({"value": "not_visible"}, LedgerEffect.NOT_RESOLVED),
            ({"value": "hidden", "visibility": "not_visible"}, LedgerEffect.NOT_RESOLVED),
            ({"subject_match": "other"}, LedgerEffect.OTHER_SUBJECT),
            ({"subject_match": "unclear"}, LedgerEffect.SUBJECT_UNCLEAR),
        ],
    )
    def test_nothing_is_added_without_a_reading_of_this_subject(self, changes, effect):
        before = _packet(_seen())
        after, entry = _merge(before, _check("trunk.form"), _result(**changes))
        assert (entry.effect, entry.observation_id) == (effect, None)
        assert after == before

    def test_a_check_without_a_reply_is_accounted_for(self):
        before = _packet(_seen())
        after, entry = _merge(before, _check("trunk.form"), None)
        assert entry.effect is LedgerEffect.NOT_RETURNED
        assert after == before

    def test_an_unstated_attachment_or_surface_earns_no_trust(self):
        after, _ = _merge(_packet(), _check("leaf.shape"), _result("triangular"))
        assert after.observations[-1].attachment is AttachmentStatus.UNKNOWN
        assert observation_trust(after.observations[-1]) is EvidenceTrust.CONTEXT_ONLY
        after, _ = _merge(_packet(), _check("rays.visibility"), _result("prominent"))
        assert after.observations[-1].wood_surface is WoodSurface.UNKNOWN
        assert observation_trust(after.observations[-1]) is EvidenceTrust.CONTEXT_ONLY

    def test_a_model_cannot_vouch_as_the_uploader(self):
        after, _ = _merge(
            _packet(), _check("leaf.shape"), _result("triangular", attachment="user_attested")
        )
        assert after.observations[-1].attachment is AttachmentStatus.UNKNOWN


class TestASecondLook:
    def test_agreement_adds_nothing(self):
        before = _packet(_seen(reliability=Reliability.LOW))
        after, entry = _merge(before, _check(rechecks="obs-1"), _result())
        assert entry.effect is LedgerEffect.CONFIRMED
        # Not even trust: the same photograph agreeing with itself is one witness.
        assert after == before

    def test_disagreement_leaves_both_and_lets_neither_count(self):
        before = _packet(_seen(), _seen("obs-2", "trunk.form", "straight_cylindrical"))
        after, entry = _merge(before, _check(rechecks="obs-1"), _result("coarse_furrowed"))
        assert entry.effect is LedgerEffect.CONTESTED
        assert (entry.earlier_value, entry.value) == ("smooth_grey", "coarse_furrowed")
        assert [o.value for o in after.observations] == [
            "smooth_grey",
            "straight_cylindrical",
            "coarse_furrowed",
        ]
        assert [o.feature for o in positive_observations_for(after, "tree")] == ["trunk.form"]

    def test_a_reading_of_another_part_of_the_photograph_is_not_a_disagreement(self):
        before = _packet(_seen(region="upper trunk"), _seen("obs-2", value="coarse_furrowed"))
        after, entry = _merge(before, _check(rechecks="obs-1"), _result("coarse_furrowed"))
        assert entry.effect is LedgerEffect.NOT_RESOLVED
        assert after == before

    @pytest.mark.parametrize("step", [1, -1])
    def test_independent_bark_refinements_keep_their_own_trust(self, step):
        before = _packet(_seen(region="upper trunk"), _seen("obs-2", region="base"))
        looks = [
            (_check(rechecks="obs-1"), _result("smooth_grey_cracked", reliability="low")),
            (_check(rechecks="obs-2"), _result("smooth_grey_cracked", reliability="high")),
        ]
        outcome = _round(before, *looks[::step])
        assert [e.effect for e in outcome.entries] == [LedgerEffect.REFINED] * 2
        upper, base = outcome.evidence.observations[2:][::step]
        assert observation_trust(upper) is EvidenceTrust.CAPPED_POSITIVE
        assert observation_trust(base) is EvidenceTrust.FULL_POSITIVE

    @pytest.mark.parametrize("step", [1, -1])
    @pytest.mark.parametrize("region", [None, "upper branch"])
    @pytest.mark.parametrize("reliability, kept", [("low", "obs-2"), ("high", "obs-1")])
    def test_duplicate_refinements_keep_the_weaker_detail_once(
        self, step, region, reliability, kept
    ):
        before = _packet(
            *(
                _seen(key, "leaf.type", "compound", region=region, attachment="confirmed_attached")
                for key in ("obs-1", "obs-2")
            )
        )
        looks = [
            (
                _check("leaf.type", rechecks=key, region=hint),
                _result("compound_pinnate", attachment="confirmed_attached", reliability=trust),
            )
            for key, hint, trust in (
                ("obs-1", "upper branch", "high"),
                ("obs-2", "tip", reliability),
            )
        ]
        outcome = _round(before, *looks[::step])
        (detail,) = outcome.evidence.observations[2:]
        assert detail.reliability == reliability
        for entry in outcome.entries:
            if entry.rechecked_id == kept:
                assert entry.effect is LedgerEffect.REFINED
                assert entry.observation_id == detail.observation_id
            else:
                assert entry.effect is LedgerEffect.CONFIRMED
                assert entry.observation_id is None

    @pytest.mark.parametrize("step", [1, -1])
    def test_a_part_nobody_could_place_is_not_the_one_seen_on_the_tree(self, step):
        before = _packet(
            _seen("obs-1", "leaf.type", "compound", attachment="confirmed_attached"),
            _seen("obs-2", "leaf.type", "compound", attachment="unknown"),
        )
        looks = [
            (
                _check("leaf.type", rechecks=key),
                _result("compound_pinnate", attachment="confirmed_attached"),
            )
            for key in ("obs-1", "obs-2")
        ]
        outcome = _round(before, *looks[::step])
        assert [e.effect for e in outcome.entries] == [LedgerEffect.REFINED] * 2
        assert {o.attachment for o in outcome.evidence.observations[2:]} == {
            AttachmentStatus.CONFIRMED_ATTACHED,
            AttachmentStatus.UNKNOWN,
        }

    @pytest.mark.parametrize("region", ["upper trunk", "by the fork"])
    def test_a_later_round_cannot_raise_a_detail_the_one_before_doubted(self, region):
        """The checks may word the region otherwise. It is that of the reading looked at."""
        before = _packet(_seen(region="upper trunk"))
        asked = _check(rechecks="obs-1", region=region)
        first = _round(before, (asked, _result("smooth_grey_cracked", reliability="low")))
        assert first.entries[0].effect is LedgerEffect.REFINED
        for rechecks in ("obs-1", "look-1-1"):
            again = _next_round(
                first,
                [asked],
                (_check(rechecks=rechecks, region="bark"), _result("smooth_grey_cracked")),
            )
            assert again.entries[0].effect is LedgerEffect.CONFIRMED
            assert again.evidence == first.evidence

    @pytest.mark.parametrize(
        ("region", "doubted_at", "asked_at"),
        [
            (None, None, None),
            ("upper trunk", "upper trunk", "bark"),
            # The check says itself that it looked where the doubted detail was read.
            (None, "base", "base"),
            ("upper trunk", "base", "base"),
        ],
    )
    def test_a_look_at_the_general_value_cannot_raise_a_detail_the_extraction_doubted(
        self, region, doubted_at, asked_at
    ):
        doubted = {"value": "smooth_grey_cracked", "region": doubted_at, "reliability": "low"}
        before = _packet(_seen(region=region), _seen("obs-2", **doubted))
        after, entry = _merge(
            before, _check(rechecks="obs-1", region=asked_at), _result("smooth_grey_cracked")
        )
        assert entry.effect is LedgerEffect.CONFIRMED
        assert after == before

    @pytest.mark.parametrize("rounds", [1, 2])
    @pytest.mark.parametrize("step", [1, -1])
    def test_a_check_that_names_the_region_of_another_reading_looks_there_too(self, step, rounds):
        before = _packet(_seen(region="upper trunk"), _seen("obs-2", region="base"))
        strayed = _check(rechecks="obs-1", region="base")
        looks = [
            (strayed, _result("smooth_grey_cracked", reliability="low")),
            (_check(rechecks="obs-2"), _result("smooth_grey_cracked")),
        ]
        if rounds == 1:
            outcome = _round(before, *looks[::step])
        else:
            outcome = _next_round(_round(before, looks[0]), [strayed], looks[1])
        (detail,) = outcome.evidence.observations[2:]
        assert observation_trust(detail) is EvidenceTrust.CAPPED_POSITIVE

    def test_a_later_round_may_read_another_region_as_closely(self):
        before = _packet(_seen(region="upper trunk"), _seen("obs-2", region="base"))
        asked = _check(rechecks="obs-1")
        first = _round(before, (asked, _result("smooth_grey_cracked")))
        again = _next_round(
            first, [asked], (_check(rechecks="obs-2"), _result("smooth_grey_cracked"))
        )
        assert again.entries[0].effect is LedgerEffect.REFINED

    def test_a_declared_narrower_value_is_kept_beside_the_general_one(self):
        attached = {"attachment": AttachmentStatus.CONFIRMED_ATTACHED}
        before = _packet(_seen(feature="leaf.type", value="compound", **attached))
        after, entry = _merge(
            before,
            _check("leaf.type", rechecks="obs-1"),
            _result("compound_pinnate", attachment="confirmed_attached"),
        )
        assert entry.effect is LedgerEffect.REFINED
        assert [o.value for o in after.observations] == ["compound", "compound_pinnate"]

    @pytest.mark.parametrize(
        "doubt",
        [
            {"reliability": Reliability.LOW},
            {"visibility": Visibility.PARTIAL, "reliability": Reliability.MEDIUM},
            # Disarmed by a look that disputed it.
            {"visibility": Visibility.OBSCURED, "reliability": Reliability.LOW},
        ],
    )
    def test_a_narrower_value_does_not_repair_a_doubted_reading(self, doubt):
        attached = {"attachment": AttachmentStatus.CONFIRMED_ATTACHED}
        before = _packet(_seen(feature="leaf.type", value="compound", **attached, **doubt))
        after, entry = _merge(
            before,
            _check("leaf.type", rechecks="obs-1"),
            _result("compound_pinnate", attachment="confirmed_attached"),
        )
        # What the look said stays in the record.
        assert (entry.effect, entry.value) == (LedgerEffect.CONFIRMED, "compound_pinnate")
        assert after == before

    def test_a_narrower_value_does_not_repair_the_surface_it_was_read_on(self):
        rough = {"wood_surface": WoodSurface.ROUGH_END_GRAIN}
        before = _packet(_seen(feature="rays.visibility", value="prominent", **rough))
        after, entry = _merge(
            before,
            _check("rays.visibility", rechecks="obs-1"),
            _result("prominent_broad", wood_surface="prepared_end_grain"),
        )
        assert entry.effect is LedgerEffect.CONFIRMED
        assert after == before

    def test_a_narrower_value_does_not_answer_the_reading_beside_it(self):
        """One path read twice is agreement for a card, and one look would then clear a tree."""
        attached = {"feature": "leaf.type", "attachment": AttachmentStatus.CONFIRMED_ATTACHED}
        before = _packet(
            _seen(value="compound", **attached), _seen("obs-2", value="simple", **attached)
        )
        after, entry = _merge(
            before,
            _check("leaf.type", rechecks="obs-1"),
            _result("compound_pinnate", attachment="confirmed_attached"),
        )
        assert (entry.effect, entry.value) == (LedgerEffect.CONFIRMED, "compound_pinnate")
        assert after == before

    def test_two_narrower_values_that_contradict_each_other_are_both_left_out(self):
        attached = {"feature": "leaf.type", "attachment": AttachmentStatus.CONFIRMED_ATTACHED}
        before = _packet(
            _seen(value="compound", **attached), _seen("obs-2", value="compound", **attached)
        )
        looks = [
            (_check("leaf.type", rechecks=name), _result(value, attachment="confirmed_attached"))
            for name, value in (("obs-1", "compound_pinnate"), ("obs-2", "compound_palmate"))
        ]
        outcome = _round(before, *looks)
        assert [(e.effect, e.observation_id) for e in outcome.entries] == [
            (LedgerEffect.CONFIRMED, None)
        ] * 2
        assert outcome.evidence == before

    @pytest.mark.parametrize("step", [1, -1])
    @pytest.mark.parametrize(
        ("saw", "added"),
        [("same", []), ("unclear", ["compound_pinnate"]), ("other", ["compound_pinnate"])],
    )
    def test_a_value_too_doubtful_to_add_still_speaks_against_another(self, saw, added, step):
        """`compound_palmate` repeats a doubtful reading and is not added. It was read, though."""
        attached = {"feature": "leaf.type", "attachment": AttachmentStatus.CONFIRMED_ATTACHED}
        before = _packet(
            _seen(value="compound", **attached),
            _seen("obs-2", value="compound", reliability=Reliability.LOW, **attached),
        )
        looks = [
            (
                _check("leaf.type", rechecks="obs-1"),
                _result("compound_pinnate", attachment="confirmed_attached"),
            ),
            (
                _check("leaf.type", rechecks="obs-2"),
                _result("compound_palmate", attachment="confirmed_attached", subject_match=saw),
            ),
        ]
        outcome = _round(before, *looks[::step])
        assert [o.value for o in outcome.evidence.observations[2:]] == added

    @pytest.mark.parametrize(
        ("owned", "seen"),
        [
            (AttachmentStatus.UNKNOWN, "confirmed_attached"),
            (AttachmentStatus.CONFIRMED_DETACHED, "confirmed_attached"),
            (AttachmentStatus.CONFIRMED_DETACHED, "unknown"),
        ],
    )
    def test_a_narrower_value_is_no_more_this_trees_than_the_general_one(self, owned, seen):
        before = _packet(_seen(feature="leaf.type", value="compound", attachment=owned))
        after, entry = _merge(
            before,
            _check("leaf.type", rechecks="obs-1"),
            _result("compound_pinnate", attachment=seen),
        )
        assert entry.effect is LedgerEffect.REFINED
        assert after.observations[-1].attachment is owned
        assert positive_observations_for(after, "tree") == ()

    @pytest.mark.parametrize(
        "silence",
        [
            {"value": None, "outcome": "not_resolvable"},
            {"value": "hidden", "visibility": "not_visible"},
        ],
    )
    def test_silence_does_not_deny_a_reading(self, silence):
        before = _packet(_seen())
        after, entry = _merge(before, _check(rechecks="obs-1"), _result(**silence))
        assert entry.effect is LedgerEffect.NOT_RESOLVED
        assert after == before

    def test_ownership_can_be_lowered(self):
        before = _packet(
            _seen(
                feature="leaf.shape",
                value="triangular",
                attachment=AttachmentStatus.CONFIRMED_ATTACHED,
            )
        )
        after, entry = _merge(
            before,
            _check("leaf.shape", rechecks="obs-1"),
            _result("triangular", attachment="unknown"),
        )
        assert entry.effect is LedgerEffect.OWNERSHIP_LOWERED
        assert positive_observations_for(after, "tree") == ()

    def test_ownership_is_never_raised(self):
        before = _packet(
            _seen(feature="leaf.shape", value="triangular", attachment=AttachmentStatus.UNKNOWN)
        )
        after, entry = _merge(
            before,
            _check("leaf.shape", rechecks="obs-1"),
            _result("triangular", attachment="confirmed_attached"),
        )
        assert entry.effect is LedgerEffect.CONFIRMED
        assert after == before

    @pytest.mark.parametrize("feature", ["bark.texture", "leaf.shape"])
    def test_a_photograph_of_another_tree_stops_counting(self, feature):
        attachment = AttachmentStatus.CONFIRMED_ATTACHED if feature == "leaf.shape" else None
        before = _packet(_seen(feature=feature, value="x", attachment=attachment))
        after, entry = _merge(
            before, _check(feature, rechecks="obs-1"), _result("x", subject_match="other")
        )
        assert entry.effect is LedgerEffect.OWNERSHIP_LOWERED
        assert len(after.observations) == 1
        assert positive_observations_for(after, "tree") == ()

    @pytest.mark.parametrize(
        ("reply", "effect"),
        [
            (_result("coarse_furrowed"), LedgerEffect.CONTESTED),
            (_result("smooth_grey", subject_match="other"), LedgerEffect.OWNERSHIP_LOWERED),
        ],
    )
    def test_what_it_takes_away_is_support_and_not_the_objection(self, reply, effect):
        before = _seen()
        outcome = _outcome(_packet(before), _check(rechecks="obs-1"), reply)
        assert (outcome.entries[0].effect, outcome.entries[0].still_objects) == (effect, True)
        assert outcome.objections == (before,)

    def test_a_reading_nobody_trusted_had_no_objection_to_keep(self):
        before = _packet(_seen(visibility=Visibility.OBSCURED))
        outcome = _outcome(before, _check(rechecks="obs-1"), _result("coarse_furrowed"))
        assert outcome.entries[0].effect is LedgerEffect.CONTESTED
        assert (outcome.entries[0].still_objects, outcome.objections) == (False, ())


@pytest.mark.parametrize(
    ("feature", "general", "narrower"),
    [
        ("bark.texture", "smooth_grey", "smooth_grey_cracked"),
        ("leaf.type", "compound", "compound_pinnate"),
        # Off prepared end grain the first of these is capped and the second only context.
        ("wood.colour_zones", "two", "two_distinct"),
        ("rays.visibility", "prominent", "prominent_broad"),
    ],
)
@pytest.mark.parametrize("said", [{}, {("tree", "p1"): "tree"}], ids=["", "vouched_for"])
def test_no_second_look_is_trusted_above_the_reading_it_repeats(feature, general, narrower, said):
    """However well the look saw it, whatever was in doubt, and whoever vouched for the part."""
    parts = tuple(AttachmentStatus) if requires_attachment(feature) else (None,)
    cuts = tuple(WoodSurface) if requires_wood_surface(feature) else (None,)
    ways = tuple(product(Visibility, Reliability, parts, cuts))
    looks = [
        _result(value, visibility=seen, reliability=sure, attachment=part, wood_surface=cut)
        for value in (general, narrower)
        for seen, sure, part, cut in ways
    ]
    check = _check(feature, rechecks="obs-1")
    refined = 0
    for seen, sure, part, cut in ways:
        if seen is Visibility.NOT_VISIBLE:
            continue  # Nothing was read there, so there is nothing to repeat.
        earlier = _seen(
            feature=feature,
            value=general,
            visibility=seen,
            reliability=sure,
            attachment=part,
            wood_surface=cut,
        )
        before = _packet(earlier)
        for look in looks:
            after, entry = _merge(before, check, look, vouched=said)
            best = max(observation_trust(reading) for reading in after.observations)
            assert best <= observation_trust(earlier), (earlier, look, entry.effect)
            refined += entry.effect is LedgerEffect.REFINED
    assert refined


class TestALookWhereNothingCouldBeRead:
    """`not_visible` is not a reading: there is nothing to repeat, dispute or take away."""

    @pytest.mark.parametrize(
        "nothing",
        [
            {"value": "not_visible"},
            {"value": "not_resolvable"},
            {"value": "too_many_not_countable"},
            # A word of the extractor's own, and it says that nothing was seen.
            {"value": "hidden", "visibility": Visibility.NOT_VISIBLE},
        ],
    )
    @pytest.mark.parametrize(
        ("feature", "attachment"), [("trunk.form", None), ("leaf.shape", "confirmed_attached")]
    )
    @pytest.mark.parametrize(
        ("reply", "effect"),
        [
            ({}, LedgerEffect.ADDED),
            ({"value": None, "outcome": "not_resolvable"}, LedgerEffect.NOT_RESOLVED),
            ({"subject_match": "other"}, LedgerEffect.OTHER_SUBJECT),
            ({"subject_match": "unclear"}, LedgerEffect.SUBJECT_UNCLEAR),
        ],
    )
    def test_is_a_first_look_also_when_it_names_the_attempt(
        self, nothing, feature, attachment, reply, effect
    ):
        before = _packet(_seen(feature=feature, attachment=attachment, **nothing))
        result = _result(**{"value": "triangular", "attachment": attachment, **reply})
        first = _outcome(before, _check(feature), result)
        named = _outcome(before, _check(feature, rechecks="obs-1"), result)
        (entry,) = named.entries
        assert (entry.effect, entry.still_objects) == (effect, False)
        assert (named.evidence, named.objections) == (first.evidence, first.objections)
        # The record still says which attempt was tried again, and what it had come to.
        assert (entry.rechecked_id, entry.earlier_value) == ("obs-1", nothing["value"])

    def test_what_it_reads_counts(self):
        before = _packet(_seen(feature="trunk.form", value="not_visible"))
        after, _ = _merge(before, _check("trunk.form", rechecks="obs-1"), _result("massive"))
        assert after.observations[:-1] == before.observations
        assert observation_trust(after.observations[-1]) is EvidenceTrust.FULL_POSITIVE


def test_every_card_is_ruled_out_after_a_disputed_look_exactly_as_before_it(knowledge):
    """Whatever a card says speaks against it, a second look at that reading changes nothing."""
    ruled_out = 0
    cards = [knowledge.taxon(taxon) for taxon in knowledge.available_taxon_ids()]
    readings = {
        (row.feature, value)
        for card in cards
        for row in (*card.contradictions, *card.strong_positive_features)
        for value in row.values
    }
    for feature, value in sorted(readings):
        part = AttachmentStatus.CONFIRMED_ATTACHED if requires_attachment(feature) else None
        cut = WoodSurface.PREPARED_END_GRAIN if requires_wood_surface(feature) else None
        trusted = _seen(feature=feature, value=value, attachment=part, wood_surface=cut)
        lowered = trusted.model_copy(
            update={"visibility": Visibility.OBSCURED, "reliability": Reliability.LOW}
        )
        before, after = _packet(trusted), _packet(lowered).with_objections((trusted,))
        for card in cards:
            first, second = match_card(card, before, "tree"), match_card(card, after, "tree")
            assert second.strong_hits == second.supporting_hits == ()
            assert second.disqualifying_hits == first.disqualifying_hits
            assert second.self_contradiction_hits == first.self_contradiction_hits
            ruled_out += bool(first.is_disqualified or first.contradicts_own_card)
    assert ruled_out > len(cards)


def test_a_disputed_reading_does_not_answer_for_another(knowledge):
    """Agreeing with a card is support, and that is what the second look took away."""
    linden = knowledge.taxon("tilia")
    readings = [
        _seen(f"obs-{image}", "leaf.shape", value, image_id=image, attachment="confirmed_attached")
        for image, value in (("p1", "oval_serrate"), ("p2", "cordate_serrate"))
    ]
    assert not match_card(linden, _packet(*readings), "tree").contradicts_own_card
    disputed = [
        reading.model_copy(
            update={"visibility": Visibility.OBSCURED, "reliability": Reliability.LOW}
        )
        for reading in readings
    ]
    after = _packet(*disputed).with_objections(readings)
    assert match_card(linden, after, "tree").self_contradiction_hits == ("obs-p1",)


def _in_the_hand(value="triangular", feature="leaf.shape", **more):
    """What the extraction read of a loose part and a statement about it could not credit."""
    doubtful = {"attachment": AttachmentStatus.CONFIRMED_DETACHED, "reliability": "low"}
    return _seen("obs-3", feature, value, subject_id="in_the_hand", **{**doubtful, **more})


class TestWhatTheUploaderVouchedFor:
    """The uploader was there. A close view of a leaf cannot show the tree it came from."""

    LEAF = _seen(
        feature="leaf.shape", value="triangular", attachment=AttachmentStatus.USER_ATTESTED
    )
    #: Their statement: the parts on p1 are the tree's, whichever of the two is asked about.
    SAID = {("tree", "p1"): "tree", ("in_the_hand", "p1"): "tree"}  # noqa: RUF012

    @pytest.mark.parametrize("said", [{}, SAID], ids=["not_covered", "covered"])
    @pytest.mark.parametrize("match", list(SubjectMatch))
    @pytest.mark.parametrize("attachment", ["confirmed_detached", "unknown", "confirmed_attached"])
    def test_a_look_that_agrees_does_not_take_it_away(self, match, attachment, said):
        before = _packet(self.LEAF)
        after, entry = _merge(
            before,
            _check("leaf.shape", rechecks="obs-1"),
            _result("triangular", subject_match=match, attachment=attachment),
            vouched=said,
        )
        assert entry.effect in {LedgerEffect.CONFIRMED, LedgerEffect.SUBJECT_UNCLEAR}
        assert after == before

    @pytest.mark.parametrize(
        ("attachment", "reliability", "visibility", "theirs"),
        [
            ("confirmed_detached", "high", "clear", True),
            # Attached to the twig in the photograph, which is not the tree itself.
            ("confirmed_attached", "high", "partial", True),
            ("unknown", "high", "clear", False),
            ("confirmed_detached", "low", "clear", False),
            ("confirmed_detached", "high", "obscured", False),
        ],
    )
    @pytest.mark.parametrize("match", ["same", "unclear"])
    @pytest.mark.parametrize("read_before", [(), (LEAF,), (_in_the_hand(),)])
    def test_a_new_reading_of_that_photograph_is_theirs_and_stays_capped(
        self, read_before, match, attachment, reliability, visibility, theirs
    ):
        """What the look could not place or trust, their word does not make good."""
        before = _packet(*read_before)
        after, entry = _merge(
            before,
            _check("leaf.petiole", subject_id="in_the_hand"),
            _result(
                "long_flattened",
                subject_match=match,
                attachment=attachment,
                reliability=reliability,
                visibility=visibility,
            ),
            vouched=self.SAID,
        )
        counted = positive_observations_for(after, "tree")[
            len(positive_observations_for(before, "tree")) :
        ]
        assert [observation_trust(o) for o in counted] == [EvidenceTrust.CAPPED_POSITIVE] * theirs
        unclear = match == "unclear" and not theirs
        assert entry.effect is (LedgerEffect.SUBJECT_UNCLEAR if unclear else LedgerEffect.ADDED)

    @pytest.mark.parametrize(
        "read_before", [(), (_in_the_hand("triangular"),), (_in_the_hand("ovate"),)]
    )
    def test_what_a_look_sees_on_the_tree_itself_needs_nobodys_word(self, read_before):
        before = _packet(*read_before)
        look = (_check("leaf.shape"), _result("triangular", attachment="confirmed_attached"))
        outcome = _round(before, look, vouched=self.SAID)
        assert outcome == _round(before, look)
        (counted,) = positive_observations_for(outcome.evidence, "tree")
        assert observation_trust(counted) is EvidenceTrust.FULL_POSITIVE

    @pytest.mark.parametrize("of_the_part", ["triangular", "ovate"])
    @pytest.mark.parametrize("step", [1, -1])
    def test_and_leaves_their_word_nothing_to_add(self, of_the_part, step):
        """Whichever of the two is asked about first."""
        looks = [
            (_check("leaf.shape"), _result("triangular", attachment="confirmed_attached")),
            (
                _check("leaf.shape", subject_id="in_the_hand"),
                _result(of_the_part, attachment="confirmed_detached"),
            ),
        ][::step]
        assert _round(_packet(), *looks, vouched=self.SAID) == _round(_packet(), *looks)

    def test_a_reading_credited_before_is_not_their_word(self):
        """What the extraction made of a photograph does not say what the statement covers."""
        before = _packet(self.LEAF)
        after, entry = _merge(
            before,
            _check("leaf.petiole"),
            _result("long_flattened", subject_match="unclear", attachment="confirmed_detached"),
        )
        assert entry.effect is LedgerEffect.SUBJECT_UNCLEAR
        assert after == before

    def test_the_loose_part_is_asked_about_and_the_tree_is_credited(self):
        before = _packet()
        after, entry = _merge(
            before,
            _check("leaf.shape", subject_id="in_the_hand"),
            _result("triangular", subject_match="unclear", attachment="confirmed_detached"),
            vouched=self.SAID,
        )
        (leaf,) = after.observations
        assert (entry.effect, entry.subject_id, entry.observation_id) == (
            LedgerEffect.ADDED,
            "in_the_hand",
            leaf.observation_id,
        )
        assert (leaf.subject_id, leaf.attachment) == ("tree", AttachmentStatus.USER_ATTESTED)
        assert after.subjects == before.subjects

    @pytest.mark.parametrize(
        ("read_before", "asked_of", "effect", "counted"),
        [
            # Read doubtfully, and made out by the look: one reading for the tree.
            (_in_the_hand("triangular"), "tree", LedgerEffect.ADDED, ["look-1-1"]),
            # The look says otherwise. Neither supports anything.
            (_in_the_hand("ovate"), "tree", LedgerEffect.CONTESTED, []),
            # The tree has its reading. Asked about under its other name, the leaf adds none
            # when it agrees, and disputes that one when it does not.
            (LEAF, "in_the_hand", LedgerEffect.CONFIRMED, ["obs-1"]),
            (
                LEAF.model_copy(update={"value": "ovate"}),
                "in_the_hand",
                LedgerEffect.CONTESTED,
                [],
            ),
            # A photograph nothing was made out in has not answered. Another one is another
            # witness.
            (_in_the_hand("not_resolvable"), "tree", LedgerEffect.ADDED, ["look-1-1"]),
            (
                LEAF.model_copy(update={"image_id": "p2"}),
                "tree",
                LedgerEffect.ADDED,
                ["obs-1", "look-1-1"],
            ),
        ],
    )
    @pytest.mark.parametrize("match", ["same", "unclear"])
    def test_one_photograph_is_one_witness(self, read_before, asked_of, effect, counted, match):
        after, entry = _merge(
            _packet(read_before),
            _check("leaf.shape", subject_id=asked_of),
            _result("triangular", subject_match=match, attachment="confirmed_detached"),
            vouched=self.SAID,
        )
        assert entry.effect is effect
        assert after.observations[0].value == read_before.value
        assert [o.observation_id for o in positive_observations_for(after, "tree")] == counted

    BOTH_NAMES = pytest.mark.parametrize(
        "names", [("tree", "in_the_hand"), ("in_the_hand", "tree")]
    )

    @BOTH_NAMES
    @pytest.mark.parametrize("match", ["same", "unclear"])
    def test_asked_under_both_names_at_once_it_still_answers_once(self, names, match):
        reply = _result("triangular", subject_match=match, attachment="confirmed_detached")
        looks = [(_check("leaf.shape", subject_id=name), reply) for name in names]
        outcome = _round(_packet(), *looks, vouched=self.SAID)
        assert [e.effect for e in outcome.entries] == [LedgerEffect.ADDED, LedgerEffect.CONFIRMED]
        (counted,) = outcome.evidence.observations
        assert observation_trust(counted) is EvidenceTrust.CAPPED_POSITIVE
        assert [e.subject_id for e in outcome.entries] == list(names)

    @BOTH_NAMES
    @pytest.mark.parametrize("match", ["same", "unclear"])
    @pytest.mark.parametrize("at_once", [True, False])
    def test_two_answers_under_two_names_support_nothing(self, names, match, at_once):
        looks = [
            (
                _check("leaf.shape", subject_id=name),
                _result(value, subject_match=match, attachment="confirmed_detached"),
            )
            for name, value in zip(names, ("triangular", "ovate"), strict=True)
        ]
        if at_once:
            first = outcome = _round(_packet(), *looks, vouched=self.SAID)
        else:
            first = _round(_packet(), looks[0], vouched=self.SAID)
            outcome = _round(first.evidence, looks[1], round_index=2, vouched=self.SAID)
        disputed = outcome.entries[-1]
        assert disputed.effect is LedgerEffect.CONTESTED
        assert (disputed.earlier_value, disputed.value) == ("triangular", "ovate")
        assert disputed.rechecked_id == first.entries[0].observation_id
        assert positive_observations_for(outcome.evidence, "tree") == ()
        # What counted when the look was made still speaks against the trees it does not fit.
        held = () if at_once else first.evidence.observations
        assert (disputed.still_objects, outcome.objections) == (not at_once, held)

    @BOTH_NAMES
    @pytest.mark.parametrize(
        "doubt",
        [
            {"reliability": "low"},
            {"visibility": "obscured"},
            {"visibility": "obscured", "attachment": "confirmed_attached"},
            {"attachment": "unknown"},
        ],
    )
    @pytest.mark.parametrize(("value", "counted"), [("triangular", 1), ("ovate", 0)])
    @pytest.mark.parametrize("step", [1, -1])
    def test_a_doubtful_look_leaves_the_clear_one_beside_it(
        self, names, doubt, value, counted, step
    ):
        """Where they agree. The tree is given one reading whichever of the two came first."""
        replies = [
            _result("triangular", attachment="confirmed_detached"),
            _result(value, **{"attachment": "confirmed_detached", **doubt}),
        ]
        looks = [
            (_check("leaf.shape", subject_id=name), reply)
            for name, reply in zip(names, replies, strict=True)
        ]
        outcome = _round(_packet(), *looks[::step], vouched=self.SAID)
        assert [o.value for o in positive_observations_for(outcome.evidence, "tree")] == [
            "triangular"
        ] * counted

    @pytest.mark.parametrize("step", [1, -1])
    def test_a_look_that_disputes_the_part_disputes_what_the_tree_is_given(self, step):
        """It names the doubtful reading of the part, and cannot tell whose the part is."""
        looks = [
            (
                _check("leaf.shape", subject_id="in_the_hand", rechecks="obs-3"),
                _result("ovate", subject_match="unclear", attachment="confirmed_detached"),
            ),
            (_check("leaf.shape"), _result("triangular", attachment="confirmed_detached")),
        ]
        outcome = _round(_packet(_in_the_hand()), *looks[::step], vouched=self.SAID)
        assert LedgerEffect.CONTESTED in [e.effect for e in outcome.entries]
        assert positive_observations_for(outcome.evidence, "tree") == ()

    def test_a_recheck_of_the_part_is_one_of_the_reading_the_tree_was_given(self):
        """The first reading was doubtful, and what the tree counts was read by a look since."""
        before = _packet(_in_the_hand("triangular"), self.LEAF)
        after, entry = _merge(
            before,
            _check("leaf.shape", subject_id="in_the_hand", rechecks="obs-3"),
            _result("ovate", attachment="confirmed_detached"),
            vouched=self.SAID,
        )
        assert (entry.effect, entry.rechecked_id) == (LedgerEffect.CONTESTED, "obs-1")
        assert positive_observations_for(after, "tree") == ()

    OTHERS_LEAF = _seen(
        "obs-2",
        "leaf.margin",
        "serrate",
        subject_id="neighbour",
        attachment=AttachmentStatus.CONFIRMED_ATTACHED,
    )
    CANNOT_TELL = _result("triangular", subject_match="unclear", attachment="confirmed_detached")

    @pytest.mark.parametrize("asked_of", ["tree", "in_the_hand"])
    def test_it_does_not_say_which_part_a_look_saw_beside_somebody_elses(self, asked_of):
        before = _packet(self.OTHERS_LEAF)
        check = _check("leaf.shape", subject_id=asked_of)
        after, entry = _merge(before, check, self.CANNOT_TELL, vouched=self.SAID)
        assert entry.effect is LedgerEffect.SUBJECT_UNCLEAR
        assert after == before
        # A look that can tell is believed about whose part it saw, and capped.
        told = self.CANNOT_TELL.model_copy(update={"subject_match": SubjectMatch.SAME})
        after, _ = _merge(before, check, told, vouched=self.SAID)
        (counted,) = positive_observations_for(after, "tree")
        assert observation_trust(counted) is EvidenceTrust.CAPPED_POSITIVE

    @pytest.mark.parametrize("step", [1, -1])
    @pytest.mark.parametrize(
        ("asked_of", "feature", "found", "counted"),
        [
            # A part that was asked about as theirs, and is not.
            ("in_the_hand", "leaf.petiole", {"subject_match": "other"}, 0),
            # A part somebody else was asked about, and has.
            ("neighbour", "leaf.petiole", {}, 0),
            # Nothing of another tree that could be taken for this one's leaf.
            ("neighbour", "leaf.petiole", {"subject_match": "other"}, 1),
            ("neighbour", "leaf.petiole", {"visibility": "not_visible"}, 1),
            ("tree", "bark.texture", {"subject_match": "other"}, 1),
        ],
    )
    def test_nor_beside_one_that_another_look_found(self, asked_of, feature, found, counted, step):
        other = (_check(feature, subject_id=asked_of), _result("long_flattened", **found))
        looks = [other, (_check("leaf.shape"), self.CANNOT_TELL)]
        outcome = _round(_packet(), *looks[::step], vouched=self.SAID)
        effect = outcome.entries[looks[::step].index(looks[1])].effect
        assert effect is (LedgerEffect.ADDED if counted else LedgerEffect.SUBJECT_UNCLEAR)
        assert len(positive_observations_for(outcome.evidence, "tree")) == counted

    def test_nor_beside_one_that_an_earlier_round_found(self):
        look = (_check("leaf.shape"), self.CANNOT_TELL)
        outcome = _round(_packet(), look, round_index=2, vouched=self.SAID, foreign_parts={"p1"})
        assert outcome.entries[0].effect is LedgerEffect.SUBJECT_UNCLEAR
        assert outcome.evidence == _packet()

    @pytest.mark.parametrize("step", [1, -1])
    @pytest.mark.parametrize("rechecks", [None, "obs-3"])
    def test_a_reading_lowered_twice_is_held_as_it_first_stood(self, step, rechecks):
        """The tree falls to their word and the part disputes it, in either order."""
        attached = self.LEAF.model_copy(update={"attachment": AttachmentStatus.CONFIRMED_ATTACHED})
        before = _packet(attached, _in_the_hand()) if rechecks else _packet(attached)
        looks = [
            (
                _check("leaf.shape", rechecks="obs-1"),
                _result("triangular", attachment="confirmed_detached"),
            ),
            (
                _check("leaf.shape", subject_id="in_the_hand", rechecks=rechecks),
                _result("ovate", attachment="confirmed_detached"),
            ),
        ]
        outcome = _round(before, *looks[::step], vouched=self.SAID)
        tree, part = outcome.entries[::step]
        assert (tree.effect, part.effect) == (
            LedgerEffect.OWNERSHIP_LOWERED,
            LedgerEffect.CONTESTED,
        )
        assert tree.rechecked_id == part.rechecked_id == "obs-1"
        assert part.observation_id == ("look-1-2" if step == 1 else "look-1-1")
        assert outcome.evidence.observations[-1].observation_id == part.observation_id
        assert positive_observations_for(outcome.evidence, "tree") == ()
        assert outcome.objections == (attached,)

    @pytest.mark.parametrize("step", [1, -1])
    def test_a_doubtful_twig_cannot_add_a_second_witness(self, step):
        looks = [
            (
                _check("leaf.shape", subject_id="in_the_hand"),
                _result("triangular", attachment="confirmed_attached", reliability="low"),
            ),
            (_check("leaf.shape"), self.CANNOT_TELL),
        ]
        outcome = _round(_packet(), *looks[::step], vouched=self.SAID)
        (leaf,) = positive_observations_for(outcome.evidence, "tree")
        assert observation_trust(leaf) is EvidenceTrust.CAPPED_POSITIVE
        assert positive_observations_for(outcome.evidence, "in_the_hand") == ()

    @pytest.mark.parametrize("step", [1, -1])
    @BOTH_NAMES
    def test_two_first_looks_at_one_part_keep_one_specific_reading(self, step, names):
        looks = [
            (
                _check("leaf.type", subject_id=subject),
                _result(value, attachment="confirmed_detached"),
            )
            for subject, value in zip(names, ("compound", "compound_pinnate"), strict=True)
        ]
        outcome = _round(_packet(), *looks[::step], vouched=self.SAID)
        general, specific = outcome.entries[::step]
        assert general.effect is LedgerEffect.CONFIRMED
        assert specific.effect is LedgerEffect.ADDED
        (detail,) = outcome.evidence.observations
        assert general.rechecked_id == specific.observation_id == detail.observation_id
        assert detail.value == "compound_pinnate"
        assert observation_trust(detail) is EvidenceTrust.CAPPED_POSITIVE

    @pytest.mark.parametrize("step", [1, -1])
    def test_two_names_cannot_add_the_same_detail_twice(self, step):
        closer = _result("compound_pinnate", attachment="confirmed_detached")
        looks = [
            (_check("leaf.type", rechecks="obs-1"), closer),
            (_check("leaf.type", subject_id="in_the_hand"), closer),
        ]
        outcome = _round(_packet(self.COMPOUND), *looks[::step], vouched=self.SAID)
        assert [e.effect for e in outcome.entries[::step]] == [
            LedgerEffect.REFINED,
            LedgerEffect.CONFIRMED,
        ]
        original, detail = positive_observations_for(outcome.evidence, "tree")
        assert original == self.COMPOUND
        assert detail.value == "compound_pinnate"
        assert observation_trust(detail) is EvidenceTrust.CAPPED_POSITIVE

    def test_a_detail_credited_in_an_earlier_round_still_counts_once(self):
        closer = _result("compound_pinnate", attachment="confirmed_detached")
        first = _round(
            _packet(self.COMPOUND),
            (_check("leaf.type", rechecks="obs-1"), closer),
            vouched=self.SAID,
        )
        again = _round(
            first.evidence,
            (_check("leaf.type", subject_id="in_the_hand"), closer),
            vouched=self.SAID,
            round_index=2,
        )
        assert again.evidence == first.evidence
        assert again.entries[0].effect is LedgerEffect.CONFIRMED

    @pytest.mark.parametrize("step", [1, -1])
    def test_two_credited_leaves_keep_a_detail_each(self, step):
        before = _packet(
            *(
                self.COMPOUND.model_copy(update={"observation_id": key, "region": region})
                for key, region in (("obs-1", "left leaf"), ("obs-2", "right leaf"))
            )
        )
        closer = _result("compound_pinnate", attachment="confirmed_detached")
        looks = [(_check("leaf.type", rechecks=key), closer) for key in ("obs-1", "obs-2")]
        outcome = _round(before, *looks[::step], vouched=self.SAID)
        assert [e.effect for e in outcome.entries] == [LedgerEffect.REFINED] * 2

    @pytest.mark.parametrize("step", [1, -1])
    def test_a_leaf_read_twice_keeps_the_detail_their_word_caps(self, step):
        attached = self.COMPOUND.model_copy(
            update={"attachment": AttachmentStatus.CONFIRMED_ATTACHED}
        )
        credited = self.COMPOUND.model_copy(update={"observation_id": "obs-2"})
        looks = [
            (
                _check("leaf.type", rechecks=key),
                _result("compound_pinnate", attachment=attachment),
            )
            for key, attachment in (
                ("obs-1", "confirmed_attached"),
                ("obs-2", "confirmed_detached"),
            )
        ]
        outcome = _round(_packet(attached, credited), *looks[::step], vouched=self.SAID)
        assert [e.effect for e in outcome.entries[::step]] == [
            LedgerEffect.CONFIRMED,
            LedgerEffect.REFINED,
        ]
        (detail,) = outcome.evidence.observations[2:]
        assert detail.attachment is AttachmentStatus.USER_ATTESTED

    def test_a_look_at_the_loose_part_cannot_raise_what_was_read_of_it(self):
        """Filed under the tree, the detail is still one of the leaf the look was pointed at."""
        whole = self.COMPOUND.model_copy(update={"region": "whole leaf"})
        doubted = _in_the_hand("compound_pinnate", "leaf.type", region="tip")
        before = _packet(whole, doubted)
        after, entry = _merge(
            before,
            _check("leaf.type", subject_id="in_the_hand", rechecks="obs-3"),
            _result("compound_pinnate", attachment="confirmed_detached"),
            vouched=self.SAID,
        )
        assert (entry.effect, entry.rechecked_id) == (LedgerEffect.CONFIRMED, "obs-1")
        assert after == before

    def test_two_doubtful_parts_cannot_outvote_a_conflicting_look_at_the_tree(self):
        said = {**self.SAID, ("neighbour", "p1"): "tree"}
        looks = [
            (
                _check("leaf.shape"),
                _result("ovate", attachment="confirmed_detached", reliability="low"),
            ),
            *[
                (
                    _check("leaf.shape", subject_id=subject),
                    _result("triangular", attachment="confirmed_attached", reliability="low"),
                )
                for subject in ("in_the_hand", "neighbour")
            ],
        ]
        for order in permutations(looks):
            outcome = _round(_packet(), *order, vouched=said)
            assert all(
                observation_trust(o) is EvidenceTrust.CONTEXT_ONLY
                for o in outcome.evidence.observations
            )

    def test_reversing_a_tree_and_part_look_keeps_the_same_support_and_objections(self):
        """Exercise pairs of answers, including silence, doubt and ownership changes."""
        attached = self.COMPOUND.model_copy(
            update={"attachment": AttachmentStatus.CONFIRMED_ATTACHED}
        )
        loose = _in_the_hand("compound", "leaf.type")
        answers = [
            _result(value, **reply)
            for value, reply in product(
                ("compound", "compound_pinnate", "simple"),
                (
                    {"attachment": "confirmed_detached"},
                    {"attachment": "confirmed_attached"},
                    {"attachment": "confirmed_attached", "reliability": "low"},
                    {"attachment": "confirmed_detached", "subject_match": "unclear"},
                ),
            )
        ]
        answers.extend([_result(None, outcome="not_resolvable"), _result(subject_match="other")])

        def support(outcome):
            return sorted(
                (o.subject_id, o.value, o.attachment, observation_trust(o))
                for o in outcome.evidence.observations
                if observation_trust(o) is not EvidenceTrust.CONTEXT_ONLY
            )

        for tree, part in product((None, attached, self.COMPOUND), (None, loose)):
            before = _packet(*(o for o in (tree, part) if o is not None))
            one = _check("leaf.type", rechecks=tree.observation_id if tree else None)
            two = _check(
                "leaf.type",
                subject_id="in_the_hand",
                rechecks=part.observation_id if part else None,
            )
            for a, b in product(answers, repeat=2):
                looks = [(one, a), (two, b)]
                forward = _round(before, *looks, vouched=self.SAID)
                reverse = _round(before, *reversed(looks), vouched=self.SAID)
                assert support(forward) == support(reverse), (before, looks)
                assert forward.objections == reverse.objections, (before, looks)

    def test_independent_looks_keep_their_positions_and_identifiers(self):
        attached = self.LEAF.model_copy(update={"attachment": AttachmentStatus.CONFIRMED_ATTACHED})
        before = _packet(attached)
        said = {("tree", "p1"): "tree", ("neighbour", "p1"): "tree"}
        looks = [
            (_check("leaf.shape", rechecks="obs-1"), _result("triangular", attachment="unknown")),
            (
                _check("leaf.shape", subject_id="neighbour"),
                _result("ovate", attachment="confirmed_detached"),
            ),
            (_check("trunk.form", image_id="p2"), _result("massive")),
        ]
        for order in permutations(looks):
            outcome = _round(before, *order, vouched=said)
            ids = []
            for n, (entry, (check, _)) in enumerate(zip(outcome.entries, order, strict=True)):
                assert (entry.check_id, entry.subject_id) == (f"c{n}", check.subject_id)
                if check.rechecks is None:
                    assert entry.observation_id == f"look-1-{n + 1}"
                    ids.append(entry.observation_id)
            assert [o.observation_id for o in outcome.evidence.observations[1:]] == ids
            assert [o.value for o in positive_observations_for(outcome.evidence, "tree")] == [
                "massive"
            ]
            assert outcome.objections == (attached,)

    def test_it_does_not_answer_for_a_doubtful_leaf_the_look_calls_attached(self):
        """Not credited, it would count on the claim of a look that cannot tell whose it is."""
        after, entry = _merge(
            _packet(),
            _check("leaf.shape"),
            _result(
                "triangular",
                subject_match="unclear",
                attachment="confirmed_attached",
                reliability="low",
            ),
            vouched=self.SAID,
        )
        assert entry.effect is LedgerEffect.SUBJECT_UNCLEAR
        assert after.observations == ()

    @pytest.mark.parametrize(
        ("reply", "effect", "left"),
        [
            (
                {"attachment": "confirmed_attached"},
                LedgerEffect.CONFIRMED,
                AttachmentStatus.CONFIRMED_ATTACHED,
            ),
            (
                {"attachment": "confirmed_detached"},
                LedgerEffect.OWNERSHIP_LOWERED,
                AttachmentStatus.USER_ATTESTED,
            ),
            (
                {"attachment": "unknown"},
                LedgerEffect.OWNERSHIP_LOWERED,
                AttachmentStatus.USER_ATTESTED,
            ),
            (
                {"attachment": "confirmed_attached", "subject_match": "other"},
                LedgerEffect.OWNERSHIP_LOWERED,
                AttachmentStatus.USER_ATTESTED,
            ),
        ],
    )
    def test_a_leaf_seen_on_the_tree_falls_to_their_word_and_no_lower(self, reply, effect, left):
        attached = self.LEAF.model_copy(update={"attachment": AttachmentStatus.CONFIRMED_ATTACHED})
        after, entry = _merge(
            _packet(attached),
            _check("leaf.shape", rechecks="obs-1"),
            _result("triangular", **reply),
            vouched=self.SAID,
        )
        assert entry.effect is effect
        assert [o.attachment for o in after.observations] == [left]
        assert positive_observations_for(after, "tree") == after.observations

    def test_a_leaf_both_looks_saw_on_the_tree_does_not_need_their_word(self):
        before = _seen(
            feature="leaf.type", value="compound", attachment=AttachmentStatus.CONFIRMED_ATTACHED
        )
        closer = _result("compound_pinnate", attachment="confirmed_attached")
        check = _check("leaf.type", rechecks="obs-1")
        after, entry = _merge(_packet(before), check, closer, vouched=self.SAID)
        assert entry.effect is LedgerEffect.REFINED
        assert (after, entry) == _merge(_packet(before), check, closer)

    def test_and_with_it_has_to_fit_the_loose_leaf_as_well(self):
        """By their word both are leaves of one tree, and a closer value must agree with both."""
        leaf = _seen(
            feature="leaf.type", value="compound", attachment=AttachmentStatus.CONFIRMED_ATTACHED
        )
        before = _packet(leaf, _in_the_hand("simple", "leaf.type"))
        closer = _result("compound_pinnate", attachment="confirmed_attached")
        check = _check("leaf.type", rechecks="obs-1")
        assert _merge(before, check, closer)[1].effect is LedgerEffect.REFINED
        after, entry = _merge(before, check, closer, vouched=self.SAID)
        assert (after, entry.effect) == (before, LedgerEffect.CONFIRMED)

    @pytest.mark.parametrize(
        ("earlier", "value", "seen", "left"),
        [
            # Their word does not carry a doubtful reading, so nothing holds this one up.
            (
                {"attachment": AttachmentStatus.CONFIRMED_ATTACHED, "reliability": "low"},
                "compound",
                "confirmed_detached",
                AttachmentStatus.CONFIRMED_DETACHED,
            ),
            # And a second look raises nothing the first could not place or make out, whether
            # it reads the same or closer.
            ({"attachment": AttachmentStatus.UNKNOWN}, "compound", "confirmed_attached", None),
            ({"reliability": "low"}, "compound", "confirmed_attached", None),
            ({}, "compound_pinnate", "confirmed_detached", None),
        ],
    )
    def test_it_repairs_no_doubt_about_a_reading(self, earlier, value, seen, left):
        detached = {"attachment": AttachmentStatus.CONFIRMED_DETACHED, **earlier}
        before = _seen(feature="leaf.type", value="compound", **detached)
        after, _ = _merge(
            _packet(before),
            _check("leaf.type", rechecks="obs-1"),
            _result(value, attachment=seen),
            vouched=self.SAID,
        )
        assert after.observations[0].attachment is (left or before.attachment)
        assert positive_observations_for(after, "tree") == ()

    COMPOUND = _seen(
        feature="leaf.type", value="compound", attachment=AttachmentStatus.USER_ATTESTED
    )

    NEIGHBOURS = _seen(
        "obs-4",
        "leaf.type",
        "simple",
        subject_id="neighbour",
        attachment=AttachmentStatus.CONFIRMED_ATTACHED,
    )

    @pytest.mark.parametrize("beside", [(), (NEIGHBOURS,)], ids=["", "beside_a_neighbours"])
    @pytest.mark.parametrize(
        ("asked_of", "rechecks"), [("tree", "obs-1"), ("in_the_hand", None)], ids=["", "the_part"]
    )
    def test_a_closer_reading_of_a_credited_part_is_credited_too(self, asked_of, rechecks, beside):
        after, entry = _merge(
            _packet(self.COMPOUND, *beside),
            _check("leaf.type", subject_id=asked_of, rechecks=rechecks),
            _result("compound_pinnate", attachment="confirmed_detached"),
            vouched=self.SAID,
        )
        assert (entry.effect, entry.rechecked_id) == (LedgerEffect.REFINED, "obs-1")
        assert after.observations[0] == self.COMPOUND
        assert [observation_trust(o) for o in positive_observations_for(after, "tree")] == [
            EvidenceTrust.CAPPED_POSITIVE
        ] * 2

    @pytest.mark.parametrize("attachment", ["confirmed_attached", "confirmed_detached"])
    @pytest.mark.parametrize(
        ("asked_of", "rechecks"), [("tree", "obs-1"), ("in_the_hand", "obs-3")]
    )
    def test_a_refinement_cannot_overrule_the_same_part_under_its_other_name(
        self, asked_of, rechecks, attachment
    ):
        before = _packet(self.COMPOUND, _in_the_hand("simple", "leaf.type"))
        after, entry = _merge(
            before,
            _check("leaf.type", subject_id=asked_of, rechecks=rechecks),
            _result("compound_pinnate", attachment=attachment),
            vouched=self.SAID,
        )
        assert (entry.effect, entry.rechecked_id) == (LedgerEffect.CONFIRMED, "obs-1")
        assert after == before

    def test_a_disagreement_is_not_excused_by_the_same_part_under_its_other_name(self):
        before = _packet(self.COMPOUND, _in_the_hand("simple", "leaf.type"))
        after, entry = _merge(
            before,
            _check("leaf.type", rechecks="obs-1"),
            _result("simple", attachment="confirmed_detached"),
            vouched=self.SAID,
        )
        assert entry.effect is LedgerEffect.CONTESTED
        assert positive_observations_for(after, "tree") == ()

    def test_an_unrelated_leaf_does_not_block_a_refinement(self):
        before = _packet(self.COMPOUND, _in_the_hand("simple", "leaf.type"))
        _, entry = _merge(
            before,
            _check("leaf.type", rechecks="obs-1"),
            _result("compound_pinnate", attachment="confirmed_detached"),
            vouched={("tree", "p1"): "tree"},
        )
        assert entry.effect is LedgerEffect.REFINED

    @pytest.mark.parametrize(
        ("owner", "region", "effect"),
        [
            ("tree", None, LedgerEffect.CONFIRMED),
            ("tree", "other leaf", LedgerEffect.REFINED),
            ("neighbour", None, LedgerEffect.REFINED),
            (None, None, LedgerEffect.REFINED),
        ],
    )
    def test_a_credited_refinement_cannot_raise_a_doubtful_detail_of_the_same_part(
        self, owner, region, effect
    ):
        loose = _in_the_hand(
            "compound_pinnate", "leaf.type", attachment="unknown", reliability="high", region=region
        )
        before = _packet(self.COMPOUND, loose)
        said = {("tree", "p1"): "tree"}
        if owner is not None:
            said["in_the_hand", "p1"] = owner
        after, entry = _merge(
            before,
            _check("leaf.type", rechecks="obs-1", region="tip"),
            _result("compound_pinnate", attachment="confirmed_detached"),
            vouched=said,
        )
        assert entry.effect is effect
        if effect is LedgerEffect.CONFIRMED:
            assert entry.observation_id is None
            assert after == before

    @pytest.mark.parametrize("step", [1, -1])
    def test_a_refinement_falls_with_the_reading_another_look_disputes(self, step):
        """Both looks are of one round, and which of them was made first changes nothing."""
        looks = [
            (
                _check("leaf.type", rechecks="obs-1"),
                _result("compound_pinnate", attachment="confirmed_detached"),
            ),
            (
                _check("leaf.type", subject_id="in_the_hand"),
                _result("simple", attachment="confirmed_detached"),
            ),
        ]
        outcome = _round(_packet(self.COMPOUND), *looks[::step], vouched=self.SAID)
        assert [e.effect for e in outcome.entries][::step] == [
            LedgerEffect.CONFIRMED,
            LedgerEffect.CONTESTED,
        ]
        assert [o.value for o in outcome.evidence.observations] == ["compound", "simple"]
        assert positive_observations_for(outcome.evidence, "tree") == ()

    @pytest.mark.parametrize("attachment", ["confirmed_attached", "confirmed_detached"])
    @pytest.mark.parametrize("doubt", [{"reliability": "low"}, {"visibility": "obscured"}])
    def test_a_closer_reading_nobody_would_have_credited_is_not(self, attachment, doubt):
        before = _packet(self.COMPOUND)
        after, entry = _merge(
            before,
            _check("leaf.type", rechecks="obs-1"),
            _result("compound_pinnate", attachment=attachment, **doubt),
            vouched=self.SAID,
        )
        assert (entry.effect, entry.value) == (LedgerEffect.CONFIRMED, "compound_pinnate")
        assert after == before

    def test_it_does_not_settle_a_dispute_when_a_look_reads_closer(self):
        leaf = self.LEAF.model_copy(update={"feature": "leaf.type", "value": "compound"})
        check = _check("leaf.type", rechecks="obs-1")
        disputed, entry = _merge(
            _packet(leaf),
            check,
            _result("simple", attachment="confirmed_detached"),
            vouched=self.SAID,
        )
        assert entry.effect is LedgerEffect.CONTESTED
        after = merge_results(
            disputed,
            (check,),
            {"c1": _result("compound_pinnate", attachment="confirmed_detached")},
            vocabulary=VOCABULARY,
            round_index=2,
            vouched=self.SAID,
        )
        assert after.entries[0].effect is LedgerEffect.CONFIRMED
        assert after.evidence == disputed
        assert positive_observations_for(after.evidence, "tree") == ()

    def test_a_failed_reading_a_look_names_is_theirs_once_it_is_made_out(self):
        failed = self.LEAF.model_copy(
            update={"value": "not_resolvable", "attachment": AttachmentStatus.UNKNOWN}
        )
        after, entry = _merge(
            _packet(failed),
            _check("leaf.shape", rechecks="obs-1"),
            _result("triangular", subject_match="unclear", attachment="confirmed_detached"),
            vouched=self.SAID,
        )
        assert (entry.effect, entry.rechecked_id) == (LedgerEffect.ADDED, "obs-1")
        (counted,) = positive_observations_for(after, "tree")
        assert observation_trust(counted) is EvidenceTrust.CAPPED_POSITIVE

    @pytest.mark.parametrize(
        "read_before",
        [
            _in_the_hand("compound", "leaf.type"),
            # An earlier look's, which was not credited because the tree had its reading.
            _in_the_hand(
                "compound",
                "leaf.type",
                attachment=AttachmentStatus.CONFIRMED_ATTACHED,
                reliability="high",
            ),
        ],
    )
    @pytest.mark.parametrize("attachment", ["confirmed_detached", "confirmed_attached"])
    def test_a_loose_part_read_again_stays_where_it_was_filed(self, read_before, attachment):
        packet = _packet(read_before)
        check = _check("leaf.type", subject_id="in_the_hand", rechecks="obs-3")
        reply = _result("compound_pinnate", attachment=attachment)
        after, entry = _merge(packet, check, reply, vouched=self.SAID)
        assert (after, entry) == _merge(packet, check, reply)
        assert {o.subject_id for o in after.observations} == {"in_the_hand"}

    def test_a_reading_two_looks_disagree_about_is_not_called_theirs(self):
        """It supports nothing, and the answer lists what their word supports."""
        after, entry = _merge(
            _packet(self.LEAF),
            _check("leaf.shape", rechecks="obs-1"),
            _result("ovate", attachment="confirmed_detached"),
            vouched=self.SAID,
        )
        assert entry.effect is LedgerEffect.CONTESTED
        assert after.observations[1].attachment is AttachmentStatus.CONFIRMED_DETACHED
        assert positive_observations_for(after, "tree") == ()

    @pytest.mark.parametrize(
        ("feature", "match", "effect"),
        [
            # The statement is about the leaf in the hand and not about the trunk behind it.
            ("bark.texture", "other", LedgerEffect.OTHER_SUBJECT),
            ("bark.texture", "unclear", LedgerEffect.SUBJECT_UNCLEAR),
            ("leaf.petiole", "other", LedgerEffect.OTHER_SUBJECT),
        ],
    )
    def test_it_does_not_cover_what_the_look_placed_elsewhere(self, feature, match, effect):
        before = _packet(self.LEAF)
        after, entry = _merge(
            before, _check(feature), _result("x", subject_match=match), vouched=self.SAID
        )
        assert entry.effect is effect
        assert after == before


class TestAWordNobodyDefined:
    CLOSED = {"bark.texture": ("smooth_grey", "coarse_furrowed")}  # noqa: RUF012

    def _merge(self, packet, check, value, **more):
        outcome = merge_results(
            packet,
            (check,),
            {"c1": _result(value, **more)},
            vocabulary=VOCABULARY,
            round_index=1,
            closed=self.CLOSED,
        )
        return outcome.evidence, outcome.entries[0]

    def test_cannot_dispute_or_extend_a_closed_vocabulary(self):
        before = _packet(_seen())
        after, entry = self._merge(before, _check(rechecks="obs-1"), "smooth_gray_bark")
        assert (entry.effect, entry.value) == (LedgerEffect.NOT_RESOLVED, "smooth_gray_bark")
        assert after == before
        after, entry = self._merge(before, _check(image_id="p2"), "smooth_gray_bark")
        assert entry.effect is LedgerEffect.NOT_RESOLVED
        assert after == before

    def test_does_not_hide_that_it_was_another_tree(self):
        after, entry = self._merge(
            _packet(_seen()), _check(rechecks="obs-1"), "smooth_gray_bark", subject_match="other"
        )
        assert entry.effect is LedgerEffect.OWNERSHIP_LOWERED
        assert positive_observations_for(after, "tree") == ()

    def test_is_an_honest_reading_where_the_vocabulary_is_open(self):
        after, entry = self._merge(_packet(), _check("crown.shape"), "umbrella")
        assert entry.effect is LedgerEffect.ADDED
        assert after.observations[0].value == "umbrella"


class TestWhichChecksAreMade:
    PACKET = _packet(
        _seen(),
        _seen("obs-2", "trunk.form", "not_visible"),
        _seen("obs-3", "crown.shape", "hidden", visibility=Visibility.NOT_VISIBLE),
    )

    def _admit(self, *checks, asked=(), limit=8, names=frozenset()):
        return admit_checks(
            checks, self.PACKET, image_ids={"p1", "p2"}, asked=asked, limit=limit, names=names
        )

    @pytest.mark.parametrize(
        ("check", "reason"),
        [
            (_check("leaf.shape", subject_id="nobody"), "unknown_subject"),
            (_check("leaf.shape", "p9"), "unknown_image"),
            (_check("context.site"), "context_only_feature"),
            (_check("bark.texture"), "already_read"),
            (_check("bark.texture", rechecks="obs-2"), "recheck_mismatch"),
            (_check("bark.texture", "p2", rechecks="obs-1"), "recheck_mismatch"),
            (_check("bark.fagus_like"), "names_a_taxon"),
        ],
    )
    def test_a_check_that_is_not_about_this_case_is_refused(self, check, reason):
        accepted, (rejected,) = self._admit(check, names=frozenset({"fagus"}))
        assert accepted == ()
        assert rejected.reason == reason

    @pytest.mark.parametrize("feature", ["trunk.form", "crown.shape"])
    def test_a_failed_reading_may_be_tried_again_without_calling_it_a_recheck(self, feature):
        accepted, rejected = self._admit(_check(feature))
        assert len(accepted) == 1
        assert rejected == ()

    @pytest.mark.parametrize(
        ("feature", "read"), [("trunk.form", "obs-2"), ("crown.shape", "obs-3")]
    )
    def test_a_failed_reading_is_tried_again_once_whether_or_not_it_is_named(self, feature, read):
        plain = _check(feature)
        named = _check(feature, rechecks=read, check_id="c2")
        for first, again in ((plain, named), (named, plain)):
            accepted, (rejected,) = self._admit(first, again)
            assert accepted == (first,)
            assert rejected.reason == "already_asked"
            _, (rejected,) = self._admit(again, asked={question_key(first)})
            assert rejected.reason == "already_asked"

    def test_naming_a_failed_reading_does_not_hide_the_one_beside_it(self):
        packet = _packet(_seen(), _seen("obs-2", value="not_visible", region="upper trunk"))
        accepted, (rejected,) = admit_checks(
            (_check(rechecks="obs-2"),), packet, image_ids={"p1"}, asked=(), limit=8
        )
        assert accepted == ()
        assert rejected.reason == "already_read"

    def test_two_readings_of_one_feature_may_each_be_tested(self):
        packet = _packet(_seen(), _seen("obs-2", value="coarse_furrowed", region="base"))
        checks = (_check(rechecks="obs-1"), _check(rechecks="obs-2", check_id="c2"))
        assert admit_checks(checks, packet, image_ids={"p1"}, asked=(), limit=8) == (checks, ())

    def test_the_same_question_is_asked_once(self):
        first = _check("bark.texture", rechecks="obs-1")
        again = _check("bark.texture", rechecks="obs-1", check_id="c2")
        accepted, (rejected,) = self._admit(first, again)
        assert accepted == (first,)
        assert rejected.reason == "already_asked"
        _, (rejected,) = self._admit(first, asked={question_key(again)})
        assert rejected.reason == "already_asked"

    def test_the_limit_keeps_the_order_the_model_gave(self):
        checks = [_check(f"leaf.f{n}", check_id=f"c{n}") for n in range(3)]
        accepted, rejected = self._admit(*checks, limit=2)
        assert [check.check_id for check in accepted] == ["c0", "c1"]
        assert [(r.check_id, r.reason) for r in rejected] == [("c2", "over_limit")]


def test_an_id_already_in_use_is_not_taken_over():
    before = _packet(_seen("look-1-1"))
    after, entry = _merge(before, _check("trunk.form"), _result("massive"))
    assert entry.observation_id != "look-1-1"
    assert len(after.observations) == 2


def test_an_id_an_inference_uses_is_not_taken_over():
    """Both are cited by id, and an id that two things share cites neither."""
    inference = Inference(inference_id="look-1-1", claim="young_tree", derived_from=("obs-1",))
    before = _packet(_seen(), inferences=(inference,))
    after, entry = _merge(before, _check("trunk.form"), _result("massive"))
    cited = [
        resolve_evidence_observations(after, evidence_id, "tree")
        for evidence_id in ("look-1-1", entry.observation_id)
    ]
    assert [[o.value for o in sources] for sources in cited] == [["smooth_grey"], ["massive"]]
