"""What a second look may do to the evidence: add, or take trust away, and never more."""

from __future__ import annotations

from itertools import product

import pytest

from dendro_inspector.knowledge.evidence_hierarchy import (
    EvidenceTrust,
    observation_trust,
    positive_observations_for,
    requires_attachment,
    resolve_evidence_observations,
)
from dendro_inspector.knowledge.evidence_ledger import admit_checks, merge_results, question_key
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
        ("attachment", "reliability", "visibility", "expected"),
        [
            ("confirmed_detached", "high", "clear", AttachmentStatus.USER_ATTESTED),
            # Attached to the twig in the photograph, which is not the tree itself.
            ("confirmed_attached", "high", "partial", AttachmentStatus.USER_ATTESTED),
            ("unknown", "high", "clear", AttachmentStatus.UNKNOWN),
            ("confirmed_detached", "low", "clear", AttachmentStatus.CONFIRMED_DETACHED),
            ("confirmed_detached", "high", "obscured", AttachmentStatus.CONFIRMED_DETACHED),
        ],
    )
    @pytest.mark.parametrize("read_before", ["nothing", "credited", "doubtful"])
    def test_a_new_reading_of_that_photograph_is_theirs_and_stays_capped(
        self, read_before, attachment, reliability, visibility, expected
    ):
        before = {"nothing": (), "credited": (self.LEAF,), "doubtful": (_in_the_hand(),)}
        after, entry = _merge(
            _packet(*before[read_before]),
            _check("leaf.petiole"),
            _result(
                "long_flattened",
                subject_match="unclear",
                attachment=attachment,
                reliability=reliability,
                visibility=visibility,
            ),
            vouched=self.SAID,
        )
        assert entry.effect is LedgerEffect.ADDED
        assert after.observations[-1].attachment is expected
        assert observation_trust(after.observations[-1]) <= EvidenceTrust.CAPPED_POSITIVE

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
        ("read_before", "asked_of", "counted"),
        [
            # Read doubtfully, and made out by the look: one reading for the tree.
            (_in_the_hand("triangular"), "tree", ["look-1-1"]),
            # The look says otherwise. Neither supports anything.
            (_in_the_hand("ovate"), "tree", []),
            # The tree has its reading. The same leaf under its other name adds none, whether
            # it agrees or not.
            (LEAF, "in_the_hand", ["obs-1"]),
            (LEAF.model_copy(update={"value": "ovate"}), "in_the_hand", ["obs-1"]),
            # A photograph nothing was made out in has not answered. Another one is another
            # witness.
            (_in_the_hand("not_resolvable"), "tree", ["look-1-1"]),
            (LEAF.model_copy(update={"image_id": "p2"}), "tree", ["obs-1", "look-1-1"]),
        ],
    )
    @pytest.mark.parametrize("attachment", ["confirmed_detached", "confirmed_attached"])
    def test_one_photograph_is_one_witness(self, read_before, asked_of, counted, attachment):
        after, entry = _merge(
            _packet(read_before),
            _check("leaf.shape", subject_id=asked_of),
            _result("triangular", attachment=attachment),
            vouched=self.SAID,
        )
        assert entry.effect is LedgerEffect.ADDED
        assert after.observations[0] == read_before
        assert [o.observation_id for o in positive_observations_for(after, "tree")] == counted

    @pytest.mark.parametrize("attachment", ["confirmed_detached", "confirmed_attached"])
    def test_what_the_tree_has_already_stays_the_reading_of_the_part(self, attachment):
        packet, check = _packet(self.LEAF), _check("leaf.shape", subject_id="in_the_hand")
        reply = _result("triangular", attachment=attachment)
        assert _merge(packet, check, reply, vouched=self.SAID) == _merge(packet, check, reply)

    @pytest.mark.parametrize("order", [("tree", "in_the_hand"), ("in_the_hand", "tree")])
    @pytest.mark.parametrize("attachment", ["confirmed_detached", "confirmed_attached"])
    def test_asked_under_both_names_at_once_it_still_answers_once(self, order, attachment):
        checks = [
            _check("leaf.shape", subject_id=subject, check_id=f"c{n}")
            for n, subject in enumerate(order)
        ]
        reply = _result("triangular", attachment=attachment)
        outcome = merge_results(
            _packet(),
            checks,
            {c.check_id: reply.model_copy(update={"check_id": c.check_id}) for c in checks},
            vocabulary=VOCABULARY,
            round_index=1,
            vouched=self.SAID,
        )
        (counted,) = positive_observations_for(outcome.evidence, "tree")
        assert observation_trust(counted) is EvidenceTrust.CAPPED_POSITIVE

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

    def test_a_closer_reading_of_a_credited_part_is_credited_too(self):
        before = _seen(
            feature="leaf.type", value="compound", attachment=AttachmentStatus.USER_ATTESTED
        )
        after, entry = _merge(
            _packet(before),
            _check("leaf.type", rechecks="obs-1"),
            _result("compound_pinnate", attachment="confirmed_detached"),
            vouched=self.SAID,
        )
        assert entry.effect is LedgerEffect.REFINED
        assert after.observations[0] == before
        assert observation_trust(after.observations[1]) is EvidenceTrust.CAPPED_POSITIVE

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
