"""The open differential of a case, derived from its evidence and the taxon cards.

The candidate generator ranks what it thought of. It leaves no trace of a card the evidence
opened and it did not mention, or of the feature that would have told two candidates apart.
In the recorded runs of November 2026, 36 subject verdicts of the 45 unnamed cases were held
back because no distinguishing feature had been read, while in 42 of those cases the organ
that carries one was already in a photograph.

This module states that openness and decides nothing. No weight or score is introduced: what
distinguishes, what is merely compatible and what contradicts are the cards' own statements,
read through the same :func:`match_card` the verdict uses.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from itertools import combinations

from dendro_inspector.knowledge.candidate_validation import retrieve_cards
from dendro_inspector.knowledge.evidence_hierarchy import (
    EvidenceTier,
    contextual_observations_for,
    family_of,
    is_colour_feature,
    positive_observations_for,
    tier_of_feature,
)
from dendro_inspector.knowledge.loader import KnowledgeBase
from dendro_inspector.knowledge.taxon_cards import match_card
from dendro_inspector.schemas.candidates import CandidateSet
from dendro_inspector.schemas.evidence import (
    OUT_OF_VIEW_VALUES,
    EvidencePacket,
    Observation,
    ObservationSource,
    is_positive_reading,
)
from dendro_inspector.schemas.investigation import (
    DifferentialBoard,
    HypothesisStatus,
    HypothesisView,
    OpenQuestion,
    PivotalReading,
    RaisedHypothesis,
    ReadingConflict,
)

#: Open questions listed per subject for the investigator, who may ask about anything else; the
#: list only has to fit in a prompt. It is no limit on what is open: an audit counts them all.
MAX_QUESTIONS_PER_SUBJECT = 10


def _taxa_in_play(
    subject_id: str,
    evidence: EvidencePacket,
    knowledge: KnowledgeBase,
    proposed: Sequence[CandidateSet],
    admitted: Sequence[CandidateSet],
    raised: Sequence[RaisedHypothesis],
) -> dict[str, HypothesisStatus]:
    """Every hypothesis about one subject, admitted ones first, each with where it stands."""

    def taxa(sets: Iterable[CandidateSet]) -> tuple[str, ...]:
        return tuple(
            candidate.taxon
            for candidate_set in sets
            if candidate_set.subject_id == subject_id
            for candidate in candidate_set.ordered
        )

    found = dict.fromkeys(taxa(admitted), HypothesisStatus.ADMITTED)
    for taxon in taxa(proposed):
        found.setdefault(
            taxon,
            HypothesisStatus.NO_CARD
            if knowledge.try_taxon(taxon) is None
            else HypothesisStatus.NOT_ADMITTED,
        )
    for record in retrieve_cards(evidence, knowledge, (subject_id,)):
        found.setdefault(record.taxon, HypothesisStatus.NOT_PROPOSED)
    for hypothesis in raised:
        if hypothesis.subject_id == subject_id:
            found.setdefault(
                hypothesis.taxon,
                HypothesisStatus.NO_CARD
                if knowledge.try_taxon(hypothesis.taxon) is None
                else HypothesisStatus.NOT_PROPOSED,
            )
    return found


def _view(
    subject_id: str,
    taxon: str,
    status: HypothesisStatus,
    evidence: EvidencePacket,
    knowledge: KnowledgeBase,
) -> HypothesisView:
    card = knowledge.try_taxon(taxon)
    if card is None:
        return HypothesisView(subject_id=subject_id, taxon=taxon, status=status)
    match = match_card(card, evidence, subject_id)
    return HypothesisView(
        subject_id=subject_id,
        taxon=taxon,
        status=status,
        distinguishing_evidence_ids=match.strong_hits,
        compatible_evidence_ids=tuple(
            hit for hit in match.supporting_hits if hit not in match.strong_hits
        ),
        contradicting_evidence_ids=tuple(
            dict.fromkeys((*match.contradiction_hits, *match.self_contradiction_hits))
        ),
    )


def _open_questions(
    subject_id: str,
    taxa: Sequence[str],
    evidence: EvidencePacket,
    knowledge: KnowledgeBase,
    limit: int | None,
) -> tuple[OpenQuestion, ...]:
    """Unread features by which these cards differ, the ones on a photographed organ first.

    A feature bears on a card that lists it as strong, needs it for a declared combination,
    or treats a value of it as a contradiction, and on every pair a comparison card says it
    separates. Supporting features are left out: they are shared by the card's own account.
    """
    bears_on: dict[str, dict[str, None]] = {}
    for taxon in taxa:
        card = knowledge.try_taxon(taxon)
        if card is None:
            continue
        for expectation in (
            *card.strong_positive_features,
            *(row for combination in card.diagnostic_combinations for row in combination.requires),
            *card.contradictions,
        ):
            bears_on.setdefault(expectation.feature, {})[taxon] = None
    compared: set[str] = set()
    for comparison in knowledge.comparisons_for(frozenset(taxa)):
        for difference in comparison.decisive_differences:
            separated = [taxon for taxon in taxa if taxon in difference.separates]
            if len(separated) >= 2:
                compared.add(difference.feature)
                bears_on.setdefault(difference.feature, {}).update(dict.fromkeys(separated))

    read = {
        observation.feature
        for observation in positive_observations_for(evidence, subject_id)
        if is_positive_reading(observation.value)
    }
    organ_photos: dict[str, dict[str, None]] = {}
    for observation in contextual_observations_for(evidence, subject_id):
        if (
            observation.source is ObservationSource.IMAGE
            and observation.image_id is not None
            and observation.value not in OUT_OF_VIEW_VALUES
        ):
            organ_photos.setdefault(family_of(observation.feature), {})[observation.image_id] = None

    questions = [
        OpenQuestion(
            subject_id=subject_id,
            feature=feature,
            bears_on=tuple(related),
            organ_seen_on=tuple(organ_photos.get(family_of(feature), ())),
        )
        for feature, related in bears_on.items()
        if feature not in read and tier_of_feature(feature) > EvidenceTier.CONTEXT
    ]
    questions.sort(
        key=lambda question: (
            not question.organ_seen_on,
            question.feature not in compared,
            -len(question.bears_on),
            -tier_of_feature(question.feature),
            question.feature,
        )
    )
    return tuple(questions[:limit])


def _pivotal(
    subject_id: str, views: Sequence[HypothesisView], evidence: EvidencePacket
) -> tuple[PivotalReading, ...]:
    """The readings that distinguish or contradict a hypothesis, and what stands behind each.

    `photographs_agreeing` counts distinct photographs with a trusted reading. Context
    can raise an objection without furnishing another witness.
    """
    witnesses: dict[tuple[str, str], set[str]] = {}
    for reading in positive_observations_for(evidence, subject_id):
        if reading.image_id is not None and is_positive_reading(reading.value):
            witnesses.setdefault((reading.feature, reading.value), set()).add(reading.image_id)
    readings = []
    for observation in evidence.observations_for(subject_id):
        distinguishes = tuple(
            view.taxon
            for view in views
            if observation.observation_id in view.distinguishing_evidence_ids
        )
        contradicts = tuple(
            view.taxon
            for view in views
            if observation.observation_id in view.contradicting_evidence_ids
        )
        if not distinguishes and not contradicts:
            continue
        readings.append(
            PivotalReading(
                observation_id=observation.observation_id,
                subject_id=subject_id,
                feature=observation.feature,
                value=observation.value,
                image_id=observation.image_id,
                distinguishes=distinguishes,
                contradicts=contradicts,
                photographs_agreeing=len(
                    witnesses.get((observation.feature, observation.value), ())
                ),
            )
        )
    return tuple(readings)


def _conflicts(
    subject_id: str, evidence: EvidencePacket, knowledge: KnowledgeBase
) -> tuple[ReadingConflict, ...]:
    """Trusted readings of one feature that no declared relation reconciles.

    The one sign code has that two trees share a subject: each photograph was read well and
    they disagree. It is as often two heights of one trunk, so it is put as a question.
    """
    vocabulary = knowledge.vocabulary()
    by_feature: dict[str, list[Observation]] = {}
    for observation in positive_observations_for(evidence, subject_id):
        if (
            is_positive_reading(observation.value)
            and not is_colour_feature(observation.feature)
            and tier_of_feature(observation.feature) > EvidenceTier.CONTEXT
        ):
            by_feature.setdefault(observation.feature, []).append(observation)
    return tuple(
        ReadingConflict(
            subject_id=subject_id,
            feature=feature,
            observation_ids=tuple(row.observation_id for row in rows),
            image_ids=tuple(dict.fromkeys(row.image_id for row in rows if row.image_id)),
        )
        for feature, rows in by_feature.items()
        if any(
            not vocabulary.compatible(feature, first.value, second.value)
            for first, second in combinations(rows, 2)
        )
    )


def build_board(
    evidence: EvidencePacket,
    knowledge: KnowledgeBase,
    *,
    image_ids: Sequence[str],
    proposed: Sequence[CandidateSet] = (),
    admitted: Sequence[CandidateSet] = (),
    raised: Sequence[RaisedHypothesis] = (),
    question_limit: int | None = MAX_QUESTIONS_PER_SUBJECT,
) -> DifferentialBoard:
    """State what is open for every subject. Pure; the same inputs give the same board.

    Hypotheses are scoped by subject, like everything else that touches evidence: one tree's
    candidates never become questions about another. ``question_limit`` keeps the first
    questions of each subject, and ``None`` keeps them all.
    """
    hypotheses: list[HypothesisView] = []
    questions: list[OpenQuestion] = []
    pivotal: list[PivotalReading] = []
    conflicts: list[ReadingConflict] = []
    for subject in evidence.subjects:
        subject_id = subject.subject_id
        standing = _taxa_in_play(subject_id, evidence, knowledge, proposed, admitted, raised)
        views = [
            _view(subject_id, taxon, status, evidence, knowledge)
            for taxon, status in standing.items()
        ]
        hypotheses.extend(views)
        questions.extend(
            _open_questions(subject_id, tuple(standing), evidence, knowledge, question_limit)
        )
        pivotal.extend(_pivotal(subject_id, views, evidence))
        conflicts.extend(_conflicts(subject_id, evidence, knowledge))
    seen = {observation.image_id for observation in evidence.observations}
    return DifferentialBoard(
        hypotheses=tuple(hypotheses),
        questions=tuple(questions),
        pivotal=tuple(pivotal),
        conflicts=tuple(conflicts),
        unread_image_ids=tuple(image for image in image_ids if image not in seen),
    )
