"""What targeted looks are allowed to do to an evidence packet.

A correction retry replaces the packet with a new extraction, so a reading the second pass
did not repeat is gone. Here the packet only accumulates. A look can add a reading, and it
can take trust away from one; it can never raise the trust of a reading already there, and
no reading is removed. (A feature listed as absent leaves that list once it has been read.)

The rules are asymmetric on purpose, because the second look is at the same photograph:

* agreement adds nothing. One photograph read twice is one piece of evidence. A declared
  narrower value is added beside the general one only while it counts for no more than that
  one does, because a doubt about the first look is not settled by the second, and only where
  it contradicts no other reading of that photograph;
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
  is added that the look placed on another tree.

Pure functions over contracts. No taxon, card or model is consulted.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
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


def _first_vouched_look(
    fresh: Observation,
    tree: str,
    check: EvidenceCheck,
    readings: Collection[Observation],
    vouched: Mapping[tuple[str, str], str],
    vocabulary: ValueVocabulary,
) -> Observation:
    """A first look at a part the uploader said is this tree's.

    The tree and its loose part are one witness in a photograph, whichever is asked about.
    The tree gets no second reading of a feature from it, and none that contradicts what was
    read of the part: that is a disagreement, and it supports nothing. What such a look read
    of the part stays the part's own.
    """
    answered = any(
        other.subject_id == tree
        or (
            vouched.get((other.subject_id, check.image_id)) == tree
            and not vocabulary.compatible(check.feature, fresh.value, other.value)
        )
        for other in readings
        if (other.image_id, other.feature) == (check.image_id, check.feature) and _was_read(other)
    )
    if not answered:
        return _credited(fresh, tree)
    return _disarmed(fresh) if fresh.subject_id == tree else fresh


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
    # Trusted above the general reading, a narrower one would raise it under another name. And
    # beside a reading that contradicts it, it would answer an objection of that photograph.
    if (
        _narrower(vocabulary, earlier.feature, fresh.value, earlier.value)
        and observation_trust(fresh) <= observation_trust(earlier)
        and all(vocabulary.compatible(earlier.feature, fresh.value, other) for other in elsewhere)
    ):
        return LedgerEffect.REFINED, earlier, fresh
    return LedgerEffect.CONFIRMED, earlier, None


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
    under that tree, and its entry keeps the subject that was asked about.
    """
    observations = {
        observation.observation_id: observation for observation in evidence.observations
    }
    # Observations and inferences are cited by the same kind of id.
    taken = {*observations, *(inference.inference_id for inference in evidence.inferences)}
    added: list[Observation] = []
    objections: list[Observation] = []
    entries: list[LedgerEntry] = []
    for index, check in enumerate(checks, start=1):
        named = observations.get(check.rechecks) if check.rechecks is not None else None
        # A failed reading is nothing to read again: a look that names one is a first look.
        earlier = named if named is not None and _was_read(named) else None
        result = results.get(check.check_id)
        new: Observation | None = None
        if result is None:
            effect = LedgerEffect.NOT_RETURNED
        else:
            result = _as_read(result, closed.get(check.feature))
            fresh = _observation(check, result, _free_id(round_index, index, taken))
            # The uploader vouches for the parts in a photograph, never for a trunk behind them.
            tree = (
                vouched.get((check.subject_id, check.image_id))
                if requires_attachment(check.feature)
                else None
            )
            if tree is not None and earlier is None:
                readings = (*observations.values(), *added)
                fresh = _first_vouched_look(fresh, tree, check, readings, vouched, vocabulary)
            if earlier is not None:
                effect, observations[earlier.observation_id], new = _recheck(
                    earlier,
                    fresh,
                    result,
                    vocabulary,
                    elsewhere=tuple(
                        other.value
                        for other in observations.values()
                        if other.observation_id != earlier.observation_id
                        and other.subject_id == earlier.subject_id
                        and other.feature == earlier.feature
                        and other.image_id == earlier.image_id
                        and _was_read(other)
                    ),
                    vouched=tree == earlier.subject_id and _creditable(earlier),
                )
            elif result.subject_match is SubjectMatch.OTHER:
                effect = LedgerEffect.OTHER_SUBJECT
            elif result.subject_match is SubjectMatch.UNCLEAR and (
                tree is None or fresh.is_attached
            ):
                # The uploader's word answers whose it is, but not for a reading that would
                # count on the look's own claim to have seen the part attached.
                effect = LedgerEffect.SUBJECT_UNCLEAR
            elif result.outcome is not CheckOutcome.READ:
                effect = LedgerEffect.NOT_RESOLVED
            else:
                effect, new = LedgerEffect.ADDED, fresh
        if new is not None:
            added.append(new)
        objects = (
            earlier is not None
            and observations[earlier.observation_id] is not earlier
            and observation_trust(earlier) is not EvidenceTrust.CONTEXT_ONLY
        )
        if earlier is not None and objects:
            objections.append(earlier)
        entries.append(
            LedgerEntry(
                check_id=check.check_id,
                subject_id=check.subject_id,
                feature=check.feature,
                image_id=check.image_id,
                effect=effect,
                observation_id=new.observation_id if new is not None else None,
                rechecked_id=named.observation_id if named is not None else None,
                earlier_value=named.value if named is not None else None,
                value=result.value if result is not None else None,
                still_objects=objects,
            )
        )

    payload = evidence.model_dump(mode="python")
    payload["observations"] = (*observations.values(), *added)
    read_now = {observation.feature for observation in added}
    payload["absent_features"] = tuple(
        feature for feature in evidence.absent_features if feature not in read_now
    )
    return LedgerOutcome(
        evidence=EvidencePacket.model_validate(payload),
        entries=tuple(entries),
        objections=tuple(objections),
    )


def _free_id(round_index: int, index: int, taken: Collection[str]) -> str:
    """An id of its own for a new reading, so earlier citations keep their meaning."""
    candidate = f"look-{round_index}-{index}"
    while candidate in taken:
        candidate = f"{candidate}x"
    return candidate
