"""What a second look may do to the evidence: add, or take trust away, and never more."""

from __future__ import annotations

import pytest

from dendro_inspector.knowledge.evidence_hierarchy import (
    EvidenceTrust,
    observation_trust,
    positive_observations_for,
    requires_attachment,
)
from dendro_inspector.knowledge.evidence_ledger import admit_checks, merge_results, question_key
from dendro_inspector.knowledge.taxon_cards import match_card
from dendro_inspector.schemas.evidence import (
    AttachmentStatus,
    EvidencePacket,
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


def _outcome(packet, check, result):
    return merge_results(
        packet,
        (check,),
        {result.check_id: result} if result else {},
        vocabulary=VOCABULARY,
        round_index=1,
    )


def _merge(packet, check, result):
    outcome = _outcome(packet, check, result)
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

    def test_silence_does_not_deny_a_reading(self):
        before = _packet(_seen())
        after, entry = _merge(
            before, _check(rechecks="obs-1"), _result(None, outcome="not_resolvable")
        )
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


class TestWhatTheUploaderVouchedFor:
    """The uploader was there. A close view of a leaf cannot show the tree it came from."""

    LEAF = _seen(
        feature="leaf.shape", value="triangular", attachment=AttachmentStatus.USER_ATTESTED
    )

    @pytest.mark.parametrize("match", list(SubjectMatch))
    @pytest.mark.parametrize("attachment", ["confirmed_detached", "unknown", "confirmed_attached"])
    def test_a_look_that_agrees_does_not_take_it_away(self, match, attachment):
        before = _packet(self.LEAF)
        after, entry = _merge(
            before,
            _check("leaf.shape", rechecks="obs-1"),
            _result("triangular", subject_match=match, attachment=attachment),
        )
        assert entry.effect in {LedgerEffect.CONFIRMED, LedgerEffect.SUBJECT_UNCLEAR}
        assert after == before

    @pytest.mark.parametrize(
        ("attachment", "reliability", "expected"),
        [
            ("confirmed_detached", "high", AttachmentStatus.USER_ATTESTED),
            # Attached to the twig in the photograph, which is not the tree itself.
            ("confirmed_attached", "high", AttachmentStatus.USER_ATTESTED),
            ("unknown", "high", AttachmentStatus.UNKNOWN),
            ("confirmed_detached", "low", AttachmentStatus.CONFIRMED_DETACHED),
        ],
    )
    def test_a_new_reading_of_that_photograph_is_theirs_and_stays_capped(
        self, attachment, reliability, expected
    ):
        after, entry = _merge(
            _packet(self.LEAF),
            _check("leaf.petiole"),
            _result(
                "long_flattened",
                subject_match="unclear",
                attachment=attachment,
                reliability=reliability,
            ),
        )
        assert entry.effect is LedgerEffect.ADDED
        assert after.observations[-1].attachment is expected
        assert observation_trust(after.observations[-1]) <= EvidenceTrust.CAPPED_POSITIVE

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
        after, entry = _merge(before, _check(feature), _result("x", subject_match=match))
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
    PACKET = _packet(_seen(), _seen("obs-2", "trunk.form", "not_visible"))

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

    def test_a_failed_reading_may_be_tried_again_without_calling_it_a_recheck(self):
        accepted, rejected = self._admit(_check("trunk.form"))
        assert len(accepted) == 1
        assert rejected == ()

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
