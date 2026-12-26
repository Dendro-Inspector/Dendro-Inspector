"""What targeted looks are allowed to do to an evidence packet.

A correction retry replaces the packet with a new extraction, so a reading the second pass
did not repeat is gone. Here the packet only accumulates. A look can add a reading, and it
can take trust away from one; it can never raise the trust of a reading already there, and
no reading is removed. (A feature listed as absent leaves that list once it has been read.)

The rules are asymmetric on purpose, because the second look is at the same photograph:

* agreement adds nothing. One photograph read twice is one piece of evidence. A declared
  narrower value is added beside the general one only while it counts for no more than that
  one does, because a doubt about the first look is not settled by the second, and only where
  it repeats no reading of that place and contradicts none of that photograph;
* disagreement disarms both readings. They stay in the packet as ``obscured``, which the
  trust boundary already treats as "seen, and unable to support a taxon", so neither can
  name one. A contradiction stays visible as a contradiction;
* what a look takes away is support, never an objection. A trusted reading that ruled a taxon
  out still rules it out after a look disputed it or placed it on another tree. Whoever asks
  for the look knows the hypotheses, and must not be able to clear one by having the evidence
  against it read again;
* only a reading can be read again. Where the photograph gave none there is nothing to repeat,
  dispute or take away, and a look is a first look even if the check names that attempt;
* ownership can only be lowered. A second look that does not see the leaf attached is a
  reason to doubt it; one that does is the same kind of claim as the first. Where the
  uploader has said whose part a photograph shows, no look takes that away: they were there,
  and a close view of a leaf in a hand cannot show the tree it came from. Their word also
  covers what a look is the first to make out there. It covers parts only, and nothing new
  is added that the look placed on another tree;
* the tree and its loose part are one witness in a photograph, whichever is asked about. What
  one look read of the part, a look under its other name repeats or disputes. What a look sees
  on the tree itself needs nobody's word.

Pure functions over contracts. No taxon, card or model is consulted.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from dendro_inspector.knowledge.blinding import names_a_taxon
from dendro_inspector.knowledge.evidence_hierarchy import (
    EvidenceTier,
    EvidenceTrust,
    observation_trust,
    requires_attachment,
    tier_of_feature,
)
from dendro_inspector.schemas.evidence import (
    AttachmentStatus,
    EvidencePacket,
    Observation,
    ObservationSource,
    Reliability,
    Visibility,
    WoodSurface,
    is_positive_reading,
    requires_wood_surface,
)
from dendro_inspector.schemas.investigation import (
    CheckOutcome,
    CheckRejection,
    CheckResult,
    EvidenceCheck,
    LedgerEffect,
    LedgerEntry,
    RejectedCheck,
    SubjectMatch,
)
from dendro_inspector.schemas.taxon import ValueVocabulary

#: Subject, photograph, feature, and the observation read again, if one is.
type QuestionKey = tuple[str, str, str, str | None]

#: Strongest first. A look may move a part's ownership right along this order, never left.
_OWNERSHIP: tuple[AttachmentStatus, ...] = (
    AttachmentStatus.CONFIRMED_ATTACHED,
    AttachmentStatus.USER_ATTESTED,
    AttachmentStatus.UNKNOWN,
    AttachmentStatus.CONFIRMED_DETACHED,
)


def _was_read(observation: Observation) -> bool:
    """Whether the photograph gave a reading. A word of the model's own may say it did not."""
    return observation.visibility is not Visibility.NOT_VISIBLE and is_positive_reading(
        observation.value
    )


def _rejection(
    check: EvidenceCheck,
    evidence: EvidencePacket,
    image_ids: Collection[str],
    asked: Collection[QuestionKey],
    names: frozenset[str],
) -> CheckRejection | None:
    if check.subject_id not in {subject.subject_id for subject in evidence.subjects}:
        return "unknown_subject"
    if check.image_id not in image_ids:
        return "unknown_image"
    if tier_of_feature(check.feature) <= EvidenceTier.CONTEXT:
        return "context_only_feature"
    if names_a_taxon(check.feature, names):
        return "names_a_taxon"
    there = {
        observation.observation_id: observation
        for observation in evidence.observations_for(check.subject_id)
        if observation.feature == check.feature and observation.image_id == check.image_id
    }
    if check.rechecks is not None and check.rechecks not in there:
        return "recheck_mismatch"
    if _question(question_key(check), evidence) in asked:
        return "already_asked"
    readings = {row for row, observation in there.items() if _was_read(observation)}
    if readings and check.rechecks not in readings:
        return "already_read"
    return None


def question_key(check: EvidenceCheck) -> QuestionKey:
    """What makes two checks the same question, whatever they are called."""
    return (check.subject_id, check.image_id, check.feature, check.rechecks)


def _question(key: QuestionKey, evidence: EvidencePacket) -> QuestionKey:
    """The question in ``key``. Naming a failed reading asks the same as naming none."""
    subject_id, image_id, feature, rechecks = key
    read = any(
        observation.observation_id == rechecks and _was_read(observation)
        for observation in evidence.observations
    )
    return (subject_id, image_id, feature, rechecks if read else None)


def admit_checks(
    checks: Sequence[EvidenceCheck],
    evidence: EvidencePacket,
    *,
    image_ids: Collection[str],
    asked: Collection[QuestionKey],
    limit: int,
    names: frozenset[str] = frozenset(),
) -> tuple[tuple[EvidenceCheck, ...], tuple[RejectedCheck, ...]]:
    """Keep the checks that are about this case and have not been asked. Order is the model's.

    Nothing here judges whether a check is a good idea; that is the investigator's to decide.
    The refusals are the ones without which a look could reach another case's photograph,
    turn a disagreement into an extra reading, or be repeated until it said the right thing.
    """
    accepted: list[EvidenceCheck] = []
    rejected: list[RejectedCheck] = []
    known = {_question(key, evidence) for key in asked}
    for check in checks:
        reason = _rejection(check, evidence, image_ids, known, names)
        if reason is None and len(accepted) >= limit:
            reason = "over_limit"
        if reason is not None:
            rejected.append(RejectedCheck(check_id=check.check_id, reason=reason))
            continue
        known.add(_question(question_key(check), evidence))
        accepted.append(check)
    return tuple(accepted), tuple(rejected)


@dataclass(frozen=True, slots=True)
class LedgerOutcome:
    evidence: EvidencePacket
    entries: tuple[LedgerEntry, ...]
    objections: tuple[Observation, ...]
    """Trusted readings this round lowered, as they were: see ``GraphState.objections``."""


def _observation(check: EvidenceCheck, result: CheckResult, observation_id: str) -> Observation:
    """Bind a reading to the check that asked for it.

    Subject, photograph and feature come from the check, never from the reply, so a look
    cannot file what it saw under another tree. A part whose attachment, or a cut whose
    surface, was not stated is recorded as unknown, which the trust boundary discounts.
    """
    attachment = (
        result.attachment or AttachmentStatus.UNKNOWN
        if requires_attachment(check.feature)
        else None
    )
    if attachment is AttachmentStatus.USER_ATTESTED:
        # Only the uploader's own statement sets this; a model saying it proves nothing.
        attachment = AttachmentStatus.UNKNOWN
    return Observation(
        observation_id=observation_id,
        feature=check.feature,
        value=result.value or "not_resolvable",
        subject_id=check.subject_id,
        source=ObservationSource.IMAGE,
        visibility=result.visibility or Visibility.PARTIAL,
        reliability=result.reliability or Reliability.LOW,
        image_id=check.image_id,
        region=check.region,
        attachment=attachment,
        wood_surface=(
            result.wood_surface or WoodSurface.UNKNOWN
            if requires_wood_surface(check.feature)
            else None
        ),
        notes=result.notes,
    )


def _creditable(reading: Observation) -> bool:
    """Whether the uploader's word can carry this reading of a part.

    It says whose the part is. It repairs no doubt about what was read, and places nothing
    the look could not place.
    """
    return (
        reading.attachment not in (None, AttachmentStatus.UNKNOWN)
        and reading.reliability is not Reliability.LOW
        and reading.visibility in (Visibility.CLEAR, Visibility.PARTIAL)
    )


def _credited(reading: Observation, tree: str) -> Observation:
    """The reading as the tree's by the uploader's word: at capped trust, and never more."""
    if not _creditable(reading):
        return reading
    return reading.model_copy(
        update={"subject_id": tree, "attachment": AttachmentStatus.USER_ATTESTED}
    )


def _on_their_word(
    tree: str,
    fresh: Observation,
    result: CheckResult,
    named: Observation | None,
    readings: Iterable[Observation],
    vouched: Mapping[tuple[str, str], str],
    vocabulary: ValueVocabulary,
    *,
    recorded: Collection[str],
    foreign: bool,
) -> tuple[Observation, CheckResult, Observation | None]:
    """A look at a part the uploader said is ``tree``'s: the reading, the reply, what it repeats.

    The tree and its loose parts are one witness in a photograph. So the look is a second one at
    the reading the tree was credited with, whether or not it says so, and at one nobody could
    vouch for where it says something else. Otherwise it is the first to make the part out, and
    the tree is credited with it unless a reading of its own was on record before this round.

    Whose the part is they have said, so a look that cannot tell counts too, if it saw enough to
    be credited. Not about a reading that never rested on their word, and not where the
    photograph also shows a part that is not theirs (``foreign``: a look found one): they did
    not say which of them the look has seen.
    """
    if result.subject_match is SubjectMatch.OTHER:
        return fresh, result, named
    parts = [
        other
        for other in readings
        if other.image_id == fresh.image_id
        and requires_attachment(other.feature)
        and _was_read(other)
    ]
    theirs = [o for o in parts if vouched.get((o.subject_id, fresh.image_id or "")) == tree]
    here = [other for other in theirs if other.feature == fresh.feature]
    earlier = named
    if named is None or named.subject_id != tree:
        attested = (o for o in here if o.attachment is AttachmentStatus.USER_ATTESTED)
        earlier = next(attested, named)
    if result.subject_match is SubjectMatch.UNCLEAR:
        on_its_own = (
            earlier is not None
            and earlier.subject_id == tree
            and earlier.attachment is not AttachmentStatus.USER_ATTESTED
        )
        if on_its_own or foreign or len(theirs) < len(parts) or not _creditable(fresh):
            return fresh, result, earlier
        result = result.model_copy(update={"subject_match": SubjectMatch.SAME})
    if earlier is None and result.outcome is CheckOutcome.READ:
        own = [o for o in here if o.subject_id == tree and o.observation_id in recorded]
        disputed = (
            other
            for other in here
            if other not in own
            and not vocabulary.compatible(other.feature, fresh.value, other.value)
        )
        earlier = next(disputed, None)
        if earlier is None and not own:
            fresh = _credited(fresh, tree)
    return fresh, result, earlier


def photographs_with_foreign_parts(
    checks: Iterable[EvidenceCheck],
    results: Mapping[str, CheckResult],
    vouched: Mapping[tuple[str, str], str],
) -> frozenset[str]:
    """Where a look found a part that the uploader's word is not about.

    It was asked about as theirs and is something else's, or it is somebody else's and was read.
    """
    return frozenset(
        check.image_id
        for check in checks
        if requires_attachment(check.feature)
        and (result := results.get(check.check_id)) is not None
        and (
            result.subject_match is SubjectMatch.OTHER
            if (check.subject_id, check.image_id) in vouched
            else result.subject_match is SubjectMatch.SAME
            and _as_read(result, None).outcome is CheckOutcome.READ
        )
    )


def refined_readings(
    checks: Iterable[EvidenceCheck], entries: Iterable[LedgerEntry]
) -> dict[str, str]:
    """For each closer value a round added, the reading its look was pointed at."""
    named = {check.check_id: check.rechecks for check in checks}
    return {
        entry.observation_id: origin
        for entry in entries
        if entry.effect is LedgerEffect.REFINED
        and entry.observation_id is not None
        and (origin := named.get(entry.check_id) or entry.rechecked_id) is not None
    }


def _disarmed(observation: Observation) -> Observation:
    return observation.model_copy(
        update={"visibility": Visibility.OBSCURED, "reliability": Reliability.LOW}
    )


def _weaker(first: AttachmentStatus, second: AttachmentStatus) -> AttachmentStatus:
    return max(first, second, key=_OWNERSHIP.index)


def _lowered(owned: AttachmentStatus, seen: AttachmentStatus, *, vouched: bool) -> AttachmentStatus:
    """A part's ownership after a look that saw it as ``seen``.

    What the uploader vouched for falls to their word and no lower: a look can doubt that the
    part was seen on the tree, and not that they know where it came from.
    """
    if vouched:
        seen = min(seen, AttachmentStatus.USER_ATTESTED, key=_OWNERSHIP.index)
    return _weaker(owned, seen)


def _narrower(vocabulary: ValueVocabulary, feature: str, value: str, than: str) -> bool:
    return vocabulary.retrieval_relation(feature, value, than) == "observed_narrower"


def _recheck(
    earlier: Observation,
    fresh: Observation,
    result: CheckResult,
    vocabulary: ValueVocabulary,
    elsewhere: Collection[str],
    *,
    vouched: bool,
) -> tuple[LedgerEffect, Observation, Observation | None]:
    """The effect of a second look, the earlier reading after it, and any new observation.

    ``elsewhere`` holds the other values read of this feature on this photograph. Bark is
    recorded once per height, so a second look that returns one of those landed on another
    part of the trunk: it neither confirms this reading nor disputes it. ``vouched``: the
    uploader's word covers the earlier reading too, however it came to count.
    """
    attested = earlier.attachment is AttachmentStatus.USER_ATTESTED
    if attested and result.subject_match is not SubjectMatch.SAME:
        return LedgerEffect.SUBJECT_UNCLEAR, earlier, None
    if result.subject_match is SubjectMatch.OTHER:
        # Somebody else's part. Said of the reading itself and not of the subject: the packet
        # keeps it, and it stops counting for this tree, or counts on the uploader's word.
        if earlier.attachment is not None:
            return (
                LedgerEffect.OWNERSHIP_LOWERED,
                earlier.model_copy(
                    update={
                        "attachment": _lowered(
                            earlier.attachment, AttachmentStatus.UNKNOWN, vouched=vouched
                        )
                    }
                ),
                None,
            )
        return LedgerEffect.OWNERSHIP_LOWERED, _disarmed(earlier), None
    if result.subject_match is SubjectMatch.UNCLEAR:
        return LedgerEffect.SUBJECT_UNCLEAR, earlier, None
    if result.outcome is not CheckOutcome.READ:
        # Not being able to repeat a reading is silence about it, not a denial.
        return LedgerEffect.NOT_RESOLVED, earlier, None
    if not vocabulary.compatible(earlier.feature, fresh.value, earlier.value):
        if any(vocabulary.compatible(earlier.feature, fresh.value, other) for other in elsewhere):
            return LedgerEffect.NOT_RESOLVED, earlier, None
        return LedgerEffect.CONTESTED, _disarmed(earlier), _disarmed(fresh)
    if attested:
        # A closer reading of a part counts on the word the first one counts on. Credited
        # before the two are compared, or a disputed reading would be let back in by it.
        fresh = _credited(fresh, earlier.subject_id)
    if earlier.attachment is not None and fresh.attachment is not None:
        lowered = _lowered(earlier.attachment, fresh.attachment, vouched=vouched)
        if lowered is not earlier.attachment and not attested:
            return (
                LedgerEffect.OWNERSHIP_LOWERED,
                earlier.model_copy(update={"attachment": lowered}),
                None,
            )
        weaker = _weaker(earlier.attachment, fresh.attachment)
        fresh = fresh.model_copy(update={"attachment": weaker})
    # Trusted above the general reading, a narrower one would raise it under another name.
    if (
        _narrower(vocabulary, earlier.feature, fresh.value, earlier.value)
        and observation_trust(fresh) <= observation_trust(earlier)
        and (not attested or _creditable(fresh))
    ):
        return LedgerEffect.REFINED, earlier, fresh
    return LedgerEffect.CONFIRMED, earlier, None


def _whose(reading: Observation, vouched: Mapping[tuple[str, str], str]) -> str:
    """The witness behind a reading: a tree and the parts vouched for as its own are one."""
    if not requires_attachment(reading.feature):
        return reading.subject_id
    return vouched.get((reading.subject_id, reading.image_id or ""), reading.subject_id)


def _contradicted(
    closer: Observation,
    readings: Iterable[Observation],
    vouched: Mapping[tuple[str, str], str],
    vocabulary: ValueVocabulary,
) -> bool:
    """Whether anything read in that photograph speaks against a ``closer`` value.

    Added all the same, the value would answer that objection. A tree and the loose parts
    vouched for as its own are one witness, so a reading of either can object.
    """
    return any(
        other.feature == closer.feature
        and other.image_id == closer.image_id
        and _whose(other, vouched) == _whose(closer, vouched)
        and _was_read(other)
        and not vocabulary.compatible(closer.feature, closer.value, other.value)
        for other in readings
    )


def _duplicate_refinements(
    checks: Sequence[EvidenceCheck],
    entries: Sequence[LedgerEntry],
    closer: Mapping[str, Observation],
    readings: Mapping[str, Observation],
    *,
    recorded: Collection[str],
    refined: Mapping[str, str],
    vouched: Mapping[tuple[str, str], str],
) -> set[str]:
    """The ``closer`` values that repeat a detail of one region. A detail counts once there.

    Two heights of one trunk can be independent. Repeating the same detail at the same
    height cannot raise its trust. The region is that of the reading first looked at again:
    the checks may word it differently. A check that names the region of another reading has
    looked there too. A part nobody could place on the tree is another one than the part seen
    there.

    What was read there before stands, by the extraction or in an earlier round. Of one
    round's details the weakest is kept, and of equal ones that of the look at the tree itself,
    independent of check order. A detail counted on the uploader's word repeats any earlier
    reading of it, under either name of the part.
    """
    origins = {**refined, **refined_readings(checks, entries)}

    def region(reading: Observation) -> str | None:
        while (origin := readings.get(origins.get(reading.observation_id, ""))) is not None:
            reading = origin
        return reading.region

    def placed(reading: Observation) -> bool:
        return reading.attachment not in (
            AttachmentStatus.UNKNOWN,
            AttachmentStatus.CONFIRMED_DETACHED,
        )

    def same_place(one: Observation, other: Observation) -> bool:
        here, there = region(one), region(other)
        return here == there or (one.region or here) == there or here == (other.region or there)

    def same_part(detail: Observation, other: Observation) -> bool:
        if detail.attachment is AttachmentStatus.USER_ATTESTED and other.observation_id in recorded:
            return detail.subject_id == _whose(other, vouched)
        return (detail.subject_id, placed(detail)) == (other.subject_id, placed(other))

    def repeats(detail: Observation, other: Observation) -> bool:
        return (
            (detail.image_id, detail.feature, detail.value)
            == (other.image_id, other.feature, other.value)
            and same_place(detail, other)
            and same_part(detail, other)
        )

    asked_of = {check.check_id: check.subject_id for check in checks}
    weakest_first = sorted(
        (
            observation_trust(detail),
            asked_of[entry.check_id] != detail.subject_id,
            origins[detail.observation_id],
            asked_of[entry.check_id],
            detail.observation_id,
        )
        for entry in entries
        if (detail := closer.get(entry.observation_id or "")) is not None
    )
    kept = [o for o in readings.values() if o.observation_id in recorded and _was_read(o)]
    for *_, observation_id in weakest_first:
        detail = closer[observation_id]
        if not any(repeats(detail, other) for other in kept):
            kept.append(detail)
    return set(closer) - {o.observation_id for o in kept}


def _as_read(result: CheckResult, listed: Collection[str] | None) -> CheckResult:
    """The reply without a value that is no reading: "nothing seen", or a word not ``listed``.

    Whose part it is was still seen, so the rest of the reply is read on.
    """
    if result.value is None or (
        result.visibility is not Visibility.NOT_VISIBLE
        and is_positive_reading(result.value)
        and (listed is None or result.value in listed)
    ):
        return result
    return result.model_copy(update={"outcome": CheckOutcome.NOT_RESOLVABLE})


def merge_results(
    evidence: EvidencePacket,
    checks: Sequence[EvidenceCheck],
    results: Mapping[str, CheckResult],
    *,
    vocabulary: ValueVocabulary,
    round_index: int,
    closed: Mapping[str, Collection[str]] = MappingProxyType({}),
    vouched: Mapping[tuple[str, str], str] = MappingProxyType({}),
    foreign_parts: Collection[str] = (),
    refined: Mapping[str, str] = MappingProxyType({}),
) -> LedgerOutcome:
    """Account for every accepted check and return the packet it leaves.

    Results are read by the id of the check that asked. A result for a check nobody made is
    not looked at, and a check without a result is recorded as such.

    ``closed`` holds the features whose values are a complete, described list. A word that
    is not on the list is not a reading of such a feature: kept, a near-synonym would
    contradict every card that states the feature in the listed word. Elsewhere a word of
    the model's own is an honest reading, as it is for the extractor.

    ``vouched`` holds whose the parts in a photograph are by the uploader's word: from the
    subject asked about and the photograph to their tree. A new reading they cover is filed
    under that tree, and its entry keeps the subject that was asked about. ``foreign_parts``
    names the photographs in which an earlier look found a part of something else: see
    :func:`photographs_with_foreign_parts`. ``refined`` holds what the rounds before this one
    read closer: see :func:`refined_readings`.
    """
    readings = {observation.observation_id: observation for observation in evidence.observations}
    recorded = frozenset(readings)
    # Observations and inferences are cited by the same kind of id.
    taken = {*recorded, *(inference.inference_id for inference in evidence.inferences)}
    replies = {
        check.check_id: _as_read(results[check.check_id], closed.get(check.feature))
        for check in checks
        if check.check_id in results
    }
    foreign = {*foreign_parts, *photographs_with_foreign_parts(checks, results, vouched)}
    # What a look sees on the tree itself needs nobody's word, and leaves it nothing to add.
    on_the_tree = {
        (check.subject_id, check.image_id, check.feature)
        for check in checks
        if (reply := replies.get(check.check_id)) is not None
        and reply.outcome is CheckOutcome.READ
        and reply.visibility is not Visibility.OBSCURED
        and reply.subject_match is SubjectMatch.SAME
        and reply.attachment is AttachmentStatus.CONFIRMED_ATTACHED
    }
    # Assign ids before deciding how the looks interact. Both the id of a new reading
    # and the order of the ledger must follow the accepted checks.
    fresh_by_check = {
        check.check_id: _observation(check, reply, _free_id(round_index, index, taken))
        for index, check in enumerate(checks, start=1)
        if (reply := replies.get(check.check_id)) is not None
    }

    def priority(check: EvidenceCheck) -> tuple[int, int]:
        """Resolve a tree's own reading before interpreting looks at its loose part."""
        tree = vouched.get((check.subject_id, check.image_id))
        if tree is None or not requires_attachment(check.feature):
            return 0, 0
        named = readings.get(check.rechecks) if check.rechecks else None
        if named is not None and _was_read(named):
            return (0 if check.subject_id == tree else 1), 0
        # A clear first reading can represent both names. A doubtful one cannot.
        fresh = fresh_by_check.get(check.check_id)
        if fresh is None or not _creditable(fresh):
            return 3, 0
        # Of two compatible first readings take the detail once. The general
        # reading then confirms it and cannot become an extra witness.
        broader = sum(
            _narrower(vocabulary, check.feature, fresh.value, other.value)
            for other in fresh_by_check.values()
            if other.image_id == check.image_id
            and other.feature == check.feature
            and vouched.get((other.subject_id, check.image_id)) == tree
        )
        return 2, -broader

    # Held back until it is known what else the round read there, whichever look came first.
    closer: dict[str, Observation] = {}
    # What the looks read of the parts they were asked about, also where it added no reading.
    seen: list[Observation] = []
    objections: dict[str, Observation] = {}
    entries: list[LedgerEntry] = []
    for check in sorted(checks, key=priority):
        named = readings.get(check.rechecks) if check.rechecks is not None else None
        # A failed reading is nothing to read again: a look that names one is a first look.
        earlier = named if named is not None and _was_read(named) else None
        result = replies.get(check.check_id)
        new: Observation | None = None
        if result is None:
            effect = LedgerEffect.NOT_RETURNED
        else:
            fresh = fresh_by_check[check.check_id]
            # The uploader vouches for the parts in a photograph, never for a trunk behind them.
            tree = (
                vouched.get((check.subject_id, check.image_id))
                if requires_attachment(check.feature)
                else None
            )
            if tree is not None and (tree, check.image_id, check.feature) not in on_the_tree:
                fresh, result, earlier = _on_their_word(
                    tree,
                    fresh,
                    result,
                    earlier,
                    readings.values(),
                    vouched,
                    vocabulary,
                    recorded=recorded,
                    foreign=check.image_id in foreign,
                )
            if result.outcome is CheckOutcome.READ and result.subject_match is SubjectMatch.SAME:
                seen.append(fresh)
            if earlier is not None:
                effect, readings[earlier.observation_id], new = _recheck(
                    earlier,
                    fresh,
                    result,
                    vocabulary,
                    elsewhere=tuple(
                        other.value
                        for other in readings.values()
                        if other.observation_id in recorded
                        and other.observation_id != earlier.observation_id
                        and other.subject_id == earlier.subject_id
                        and other.feature == earlier.feature
                        and other.image_id == earlier.image_id
                        and _was_read(other)
                    ),
                    vouched=tree == earlier.subject_id and _creditable(earlier),
                )
            elif result.subject_match is SubjectMatch.OTHER:
                effect = LedgerEffect.OTHER_SUBJECT
            elif result.subject_match is SubjectMatch.UNCLEAR:
                effect = LedgerEffect.SUBJECT_UNCLEAR
            elif result.outcome is not CheckOutcome.READ:
                effect = LedgerEffect.NOT_RESOLVED
            else:
                effect, new = LedgerEffect.ADDED, fresh
        if new is not None:
            (closer if effect is LedgerEffect.REFINED else readings)[new.observation_id] = new
        # A reading this round added has ruled nothing out yet.
        objects = (
            earlier is not None
            and earlier.observation_id in recorded
            and readings[earlier.observation_id] is not earlier
            and observation_trust(earlier) is not EvidenceTrust.CONTEXT_ONLY
        )
        if earlier is not None and objects:
            objections.setdefault(earlier.observation_id, earlier)
        compared = earlier if earlier is not None else named
        entries.append(
            LedgerEntry(
                check_id=check.check_id,
                subject_id=check.subject_id,
                feature=check.feature,
                image_id=check.image_id,
                effect=effect,
                observation_id=new.observation_id if new is not None else None,
                rechecked_id=compared.observation_id if compared is not None else None,
                earlier_value=compared.value if compared is not None else None,
                value=result.value if result is not None else None,
                still_objects=objects,
            )
        )

    positions = {check.check_id: i for i, check in enumerate(checks)}
    entries.sort(key=lambda entry: positions[entry.check_id])
    read_there = (*readings.values(), *seen)
    duplicates = _duplicate_refinements(
        checks, entries, closer, readings, recorded=recorded, refined=refined, vouched=vouched
    )
    entries = [
        entry.model_copy(update={"effect": LedgerEffect.CONFIRMED, "observation_id": None})
        if entry.observation_id in closer
        and (
            entry.observation_id in duplicates
            or _contradicted(closer[entry.observation_id], read_there, vouched, vocabulary)
        )
        else entry
        for entry in entries
    ]
    # A dispute points at just one reading. When several doubtful looks
    # stayed on loose subjects, none of them can outvote the disagreement.
    for reading in seen:
        tree = vouched.get((reading.subject_id, reading.image_id or ""))
        if (
            tree is not None
            and (tree, reading.image_id, reading.feature) not in on_the_tree
            and reading.is_attached
            and reading.observation_id in readings
            and _contradicted(reading, seen, vouched, vocabulary)
        ):
            readings[reading.observation_id] = _disarmed(readings[reading.observation_id])
    everything = readings | closer
    added = [everything[e.observation_id] for e in entries if e.observation_id is not None]

    payload = evidence.model_dump(mode="python")
    payload["observations"] = (*(readings[o.observation_id] for o in evidence.observations), *added)
    read_now = {observation.feature for observation in added}
    payload["absent_features"] = tuple(
        feature for feature in evidence.absent_features if feature not in read_now
    )
    return LedgerOutcome(
        evidence=EvidencePacket.model_validate(payload),
        entries=tuple(entries),
        objections=tuple(objections.values()),
    )


def _free_id(round_index: int, index: int, taken: Collection[str]) -> str:
    """An id of its own for a new reading, so earlier citations keep their meaning."""
    candidate = f"look-{round_index}-{index}"
    while candidate in taken:
        candidate = f"{candidate}x"
    return candidate
