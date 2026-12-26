"""Pure matching helpers over taxon cards.

These functions are deterministic and model-free. They exist so that a reviewer can say
"the card requires needles or cones for high confidence and neither is visible" as a
checkable fact rather than a model opinion.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass

from dendro_inspector.knowledge.evidence_hierarchy import (
    EvidenceTier,
    contextual_observations_for,
    decisive_observations_for,
    positive_observations_for,
    project_observation,
    tier_of_feature,
)
from dendro_inspector.schemas.evidence import (
    EvidencePacket,
    Observation,
    Reliability,
    is_positive_reading,
)
from dendro_inspector.schemas.taxon import (
    ConfidenceException,
    DiagnosticCombination,
    ExceptionCeiling,
    FeatureExpectation,
    LifeStage,
    Resolution,
    TaxonCard,
    resolution_rank,
)

#: The observation that records how old the trunk looks. It is context, never evidence for
#: a taxon: it only decides which age-specific card rules apply.
LIFE_STAGE_FEATURE = "trunk.life_stage"


def observed_life_stages(observations: Iterable[Observation]) -> frozenset[str]:
    """The trunk ages read for this subject; empty when nobody read one."""
    return frozenset(
        observation.value
        for observation in observations
        if observation.feature == LIFE_STAGE_FEATURE and is_positive_reading(observation.value)
    )


def applicable_rules(
    expectations: tuple[FeatureExpectation, ...], stages: frozenset[str]
) -> tuple[FeatureExpectation, ...]:
    """Rules that hold at the observed trunk age.

    An age-specific rule only applies when that age was read. With no age reading it is held
    back: young beech-smooth bark on an old trunk is not disagreement, and neither is old
    furrowed bark on a sapling. Rules for any age always apply.
    """
    return tuple(
        expectation
        for expectation in expectations
        if expectation.life_stage is LifeStage.ANY or expectation.life_stage.value in stages
    )


#: Which declared ceiling wins when a card earns more than one exception at once.
_CEILING_ORDER: dict[ExceptionCeiling, int] = {
    ExceptionCeiling.MEDIUM: 0,
    ExceptionCeiling.HIGH: 1,
    ExceptionCeiling.VERY_HIGH: 2,
}


@dataclass(frozen=True, slots=True)
class CardMatch:
    """How one subject's evidence lines up against one taxon card."""

    taxon_id: str
    strong_hits: tuple[str, ...]
    supporting_hits: tuple[str, ...]
    contradiction_hits: tuple[str, ...]
    disqualifying_hits: tuple[str, ...]
    missing_for_high_confidence: tuple[str, ...]
    full_strong_hits: tuple[str, ...]
    self_contradiction_hits: tuple[str, ...] = ()

    @property
    def has_contradiction(self) -> bool:
        return bool(self.contradiction_hits)

    @property
    def is_disqualified(self) -> bool:
        return bool(self.disqualifying_hits)

    @property
    def contradicts_own_card(self) -> bool:
        """Whether the evidence disagrees with this card on a path the card calls decisive."""
        return bool(self.self_contradiction_hits)

    @property
    def high_confidence_supported(self) -> bool:
        return not self.missing_for_high_confidence and bool(self.full_strong_hits)


def _matches(
    expectations: tuple[FeatureExpectation, ...], observations: tuple[Observation, ...]
) -> tuple[str, ...]:
    hits: list[str] = []
    for expectation in expectations:
        for observation in observations:
            if (
                observation.feature == expectation.feature
                and observation.value in expectation.values
            ):
                hits.append(observation.observation_id)
    return tuple(hits)


def self_contradiction_hits(
    card: TaxonCard, observations: tuple[Observation, ...]
) -> tuple[str, ...]:
    """Evidence that disagrees with the card on a path the card itself calls decisive.

    A card's ``strong_positive_features`` are its own statement of what this taxon looks
    like. Reading that exact feature clearly and getting a *different* value is not the
    absence of a hit — it is disagreement on the card's own terms, and the dendrological
    reading is blunt: beech bark is smooth, this bark is scaly, therefore not beech.

    Live case ``20260510_100131`` is why this exists. ``bark.texture = fine_scales`` sat in
    the packet while ``fagus`` declares ``bark.texture: smooth_grey`` as strong-positive, and
    ``fagus`` was admitted anyway — opened by ``trunk.form = straight_cylindrical``, a
    supporting feature that describes most trees. It then travelled into four model calls,
    roughly 260 seconds of a 354-second run, and the reviewers argued about a beech whose
    own card the evidence already contradicted.

    Distinct from ``contradictions``, which a card author writes out explicitly for another
    taxon's features. This needs no new card data: it is already implied by every card that
    names a strong positive.

    Five things deliberately do **not** veto. The first four are silence rather than
    disagreement, and promoting silence into contradiction would abstain on nearly every
    photograph:

    * the card's strong path was never observed;
    * it was observed with a value reporting a failure to read it
      (:data:`~dendro_inspector.schemas.evidence.UNREADABLE_VALUES`) rather than a reading;
    * the observation belongs to another subject — callers pass same-subject observations;
    * the observation is not trusted positive evidence — callers filter that first.

    The fifth is not silence but agreement: **the same path also carries a reading this card
    declares**. One organ read twice is the normal case, not a conflict. The domain prompt
    says so itself for the taxon that exposed this: section 14 gives Betula
    ``bark.pattern = white_papery_with_black_marks`` as the diagnostic reading *and* then
    says the base of an old trunk may be dark and cracked (line 436). A packet holding both
    describes one birch from two heights. Vetoing it removed the candidate its own decisive
    feature had just matched — and the same shape removed generic ``populus`` when the
    prompt's own list of permitted leaf shapes (line 449) was read at two specificities, and
    both ``prunus`` and ``prunus_armeniaca`` when one fruit was described as a drupe and as
    an apricot in the same packet.

    Scoped to the path, not the card: a match on ``fruit.type`` says nothing about
    ``bark.texture``, so live case ``20260510_100131`` still vetoes — that packet read
    ``bark.texture`` once, as ``fine_scales``, and never as ``smooth_grey``. Explicit
    ``contradictions`` are unaffected, which is where a genuinely exclusive pair such as
    ``leaf.arrangement`` opposite-versus-alternate is adjudicated.

    Nor is a *different word for the same reading* disagreement. The card's
    :class:`~dendro_inspector.schemas.taxon.ValueVocabulary` declares where one organ is
    described at two levels of detail — an apricot is a drupe, a broad five-lobed palmate
    leaf is a palmate lobed leaf, beech bark the prompt allows to be less than perfectly
    smooth with age is still beech bark. Those readings lack the detail the card names, or
    add detail beyond it; neither denies it. Only declared relations count, so a value
    nobody has related to the card's own is still disagreement.

    A value explicitly accepted as supporting on the same path is compatible too. It does
    not earn a strong hit, and does not excuse a different, incompatible observation on
    that path: generic thorns cannot conceal a reading of branched trunk thorns.
    """
    # Only rules that hold at the observed trunk age can be disagreed with; any strong value,
    # whatever its age, still counts as agreement on its path.
    stages = observed_life_stages(observations)
    declared: dict[str, set[str]] = {}
    for expectation in applicable_rules(card.strong_positive_features, stages):
        declared.setdefault(expectation.feature, set()).update(expectation.values)
    every_strong: dict[str, set[str]] = {}
    for expectation in card.strong_positive_features:
        every_strong.setdefault(expectation.feature, set()).update(expectation.values)
    supporting: dict[str, set[str]] = {}
    for expectation in card.supporting_features:
        supporting.setdefault(expectation.feature, set()).update(expectation.values)
    vocabulary = card.value_vocabulary
    satisfied = {
        observation.feature
        for observation in observations
        if observation.value in every_strong.get(observation.feature, frozenset())
        and is_positive_reading(observation.value)
    }
    return tuple(
        observation.observation_id
        for observation in observations
        if observation.feature in declared
        and observation.feature not in satisfied
        and is_positive_reading(observation.value)
        and observation.value not in supporting.get(observation.feature, ())
        and not any(
            vocabulary.compatible(observation.feature, observation.value, value)
            for value in declared[observation.feature]
        )
    )


@dataclass(frozen=True, slots=True)
class ConfidenceExceptionHit:
    """One card-declared exception that this subject's evidence actually earns."""

    exception: ConfidenceException
    evidence_ids: tuple[str, ...]


def confidence_exception_for(
    card: TaxonCard,
    evidence: EvidencePacket,
    subject_id: str,
    resolution: Resolution,
) -> ConfidenceExceptionHit | None:
    """The strongest exception this card declares that this evidence and claim earn.

    The evidence-tier ceilings exist because "definitely an oak, from the bark" is the most
    common way this kind of system embarrasses itself (domain prompt FAILURE 8). They were
    also unconditional, which put them in direct conflict with the same prompt: section 6
    lists characteristic white papery birch bark among its 95-100 examples, while the
    ceiling said no bark observation could ever be more than `low`. The card lost silently,
    so a correctly identified birch could not be reported above 50-69/100 no matter what the
    photograph showed.

    A default with declared exceptions, not a loosened default. Four conditions, all
    required, and each one is a thing that went wrong somewhere:

    * the card declares this exact feature *and* value — a pale trunk is not white papery
      bark, and generic peeling bark is not either;
    * every required reading is present at decisive trust — reliably read, whether or not it
      filled the frame, which is the same trust the rest of the policy asks for;
    * the claim is no narrower than the exception's own ``max_resolution`` — recognising the
      genus from bark is not the same assertion as naming the species;
    * nothing in the same packet contradicts the card being lifted, on its own terms or on
      the terms it wrote out for other taxa. An exception is not a way to out-argue the
      evidence that the card is wrong.

    Returns the strongest earned exception, so a card may declare several without their
    order in the file deciding the answer.
    """
    if not card.confidence_exceptions:
        return None
    match = match_card(card, evidence, subject_id)
    if match.has_contradiction or match.contradicts_own_card:
        return None
    decisive = decisive_observations_for(evidence, subject_id)
    earned: list[ConfidenceExceptionHit] = []
    for exception in card.confidence_exceptions:
        if resolution_rank(resolution) > resolution_rank(exception.max_resolution):
            continue
        matched: list[str] = []
        for expectation in exception.requires:
            hits = _matches((expectation,), decisive)
            if not hits:
                matched = []
                break
            matched.extend(hits)
        if not matched:
            continue
        earned.append(
            ConfidenceExceptionHit(exception=exception, evidence_ids=tuple(dict.fromkeys(matched)))
        )
    if not earned:
        return None
    return max(earned, key=lambda hit: _CEILING_ORDER[hit.exception.ceiling])


@dataclass(frozen=True, slots=True)
class DiagnosticCombinationHit:
    """One card-declared combination that this subject's evidence completes."""

    combination: DiagnosticCombination
    evidence_ids: tuple[str, ...]


def completed_combinations(
    card: TaxonCard,
    evidence: EvidencePacket,
    subject_id: str,
    *,
    cited: Collection[str] | None = None,
) -> tuple[DiagnosticCombinationHit, ...]:
    """Every combination this card declares that this evidence completes, in card order.

    A combination is permission to name a taxon from readings its card calls shared one by
    one (see :class:`~dendro_inspector.schemas.taxon.DiagnosticCombination`). Four
    conditions, all required:

    * every row is read — each feature with one of its declared values — by a trusted
      observation of this subject. Capped trust is enough, because a resin streak on a
      chainsawn log end is real evidence that can never be prepared end grain;
    * at least one row is read above ``low`` reliability. A conjunction of nothing but
      doubtful readings names nothing, but a solid reading of one organ corroborated by a
      doubtful look at another is how a weathered log is recognised: live case photo-095 read
      pine bark clearly and the rings of an oblique, weathered cut end only loosely, and
      requiring both rows solid left a pine stump unnamed by three models;
    * when ``cited`` is given, every row is read by an observation in it. Naming is about
      what a verdict rests on, so a row sitting uncited in the packet does not count;
    * nothing in the packet contradicts the card, on its own terms or on the terms it wrote
      out for other taxa. A combination is not a way to out-argue contrary evidence.
    """
    if not card.diagnostic_combinations:
        return ()
    match = match_card(card, evidence, subject_id)
    if match.has_contradiction or match.contradicts_own_card:
        return ()
    readable = tuple(
        observation
        for observation in positive_observations_for(evidence, subject_id)
        if cited is None or observation.observation_id in cited
    )
    solid = frozenset(
        observation.observation_id
        for observation in readable
        if observation.reliability is not Reliability.LOW
    )
    earned: list[DiagnosticCombinationHit] = []
    for combination in card.diagnostic_combinations:
        matched: list[str] = []
        anchored = False
        for expectation in combination.requires:
            hits = _matches((expectation,), readable)
            if not hits:
                matched = []
                break
            anchored = anchored or any(hit in solid for hit in hits)
            matched.extend(hits)
        if matched and anchored:
            earned.append(
                DiagnosticCombinationHit(
                    combination=combination, evidence_ids=tuple(dict.fromkeys(matched))
                )
            )
    return tuple(earned)


def diagnostic_combination_for(
    card: TaxonCard,
    evidence: EvidencePacket,
    subject_id: str,
    *,
    cited: Collection[str] | None = None,
) -> DiagnosticCombinationHit | None:
    """The completed combination with the narrowest ``max_resolution``, if any.

    So a card may declare several without their order in the file deciding the answer. It never
    touches confidence: nothing here is read by any confidence step.
    """
    return max(
        completed_combinations(card, evidence, subject_id, cited=cited),
        key=lambda hit: resolution_rank(hit.combination.max_resolution),
        default=None,
    )


@dataclass(frozen=True, slots=True)
class OwedCombination:
    """A combination this subject's evidence has not finished; ``read`` may be empty."""

    combination: DiagnosticCombination
    read: tuple[FeatureExpectation, ...]
    owed: tuple[FeatureExpectation, ...]


def owed_combination(
    card: TaxonCard, evidence: EvidencePacket, subject_id: str
) -> OwedCombination | None:
    """The card's combination closest to complete, with the rows still to be read.

    What a person does with a log they half recognise: the bark says pine, so they look at
    the cut end. This names that next look from declared data — the rows of a combination
    that no trusted reading has supplied yet.

    Declaration order is the card author's statement of strength, strongest first. A
    combination listed after one that is already complete is never returned: finishing a
    weaker one adds nothing to a stronger one already earned. Among the rest, the one with
    the fewest rows owed wins, and declaration order breaks a tie. A combination with no
    row read yet still counts: the card is in play on other evidence, and its combination
    is still the most useful thing to look for. ``None`` when the card declares none, when
    the strongest is already complete, or when the packet contradicts the card —
    the same refusal :func:`diagnostic_combination_for` makes, because a photograph cannot
    complete a combination the evidence already argues against.
    """
    if not card.diagnostic_combinations:
        return None
    match = match_card(card, evidence, subject_id)
    if match.has_contradiction or match.contradicts_own_card:
        return None
    readable = tuple(
        observation
        for observation in positive_observations_for(evidence, subject_id)
        if observation.reliability is not Reliability.LOW
    )
    started: list[OwedCombination] = []
    for combination in card.diagnostic_combinations:
        read = tuple(
            expectation
            for expectation in combination.requires
            if _matches((expectation,), readable)
        )
        owed = tuple(expectation for expectation in combination.requires if expectation not in read)
        if not owed:
            break
        started.append(OwedCombination(combination=combination, read=read, owed=owed))
    if not started:
        return None
    return min(started, key=lambda item: len(item.owed))


def contradicted_by(card: TaxonCard, evidence: EvidencePacket, subject_id: str) -> tuple[str, ...]:
    """:func:`self_contradiction_hits` for one subject, readings a look disputed included.

    Asked of the trusted readings, and again with each disputed one as it first stood. A
    second look can take a reading's support away. It cannot clear a taxon the reading had
    ruled out, or a hypothesis could get rid of the evidence against it by asking again.

    One disputed reading does not answer for another: agreement with the card is support, and
    that is what the dispute took. A disputed trunk age still says which of its rules hold.
    """
    positive = positive_observations_for(evidence, subject_id)
    held = evidence.objections_for(subject_id)
    ages = tuple(o for o in held if o.feature == LIFE_STAGE_FEATURE)
    judged = (positive, *((*positive, *ages, disputed) for disputed in held))
    return tuple(
        dict.fromkeys(hit for readings in judged for hit in self_contradiction_hits(card, readings))
    )


def match_card(
    card: TaxonCard,
    evidence: EvidencePacket,
    subject_id: str,
) -> CardMatch:
    """Match one subject's evidence against a taxon card at the shared trust boundary.

    Positive hits must be trusted image evidence. Contextual observations stay available for
    contradiction detection, while high-confidence requirements require decisive support —
    reliably read, whether or not the feature filled the frame.
    """
    positive = positive_observations_for(evidence, subject_id)
    # Decisive requirements ask about the *reading*, not the framing. A feature read at
    # normal or high reliability through a partial view settles the requirement; only doubt
    # about the reading itself leaves it open. Checking the strictest band here is what made
    # a clearly-read bark pattern appear as support and as "not visible" in one answer.
    decisive = decisive_observations_for(evidence, subject_id)
    missing = tuple(
        requirement
        for requirement in card.required_for_high_confidence
        if not _requirement_satisfied(requirement, decisive)
    )
    contextual = contextual_observations_for(evidence, subject_id)
    contradiction_hits = _matches(
        applicable_rules(card.contradictions, observed_life_stages(contextual)), contextual
    )
    by_id = {
        observation.observation_id: observation
        for observation in (*contextual, *evidence.objections_for(subject_id))
    }
    disqualifying_hits = tuple(
        evidence_id
        for evidence_id in contradiction_hits
        if (observation := by_id.get(evidence_id)) is not None
        and project_observation(observation).supports_identification
        and tier_of_feature(observation.feature) > EvidenceTier.BARK
    )
    return CardMatch(
        taxon_id=card.taxon_id,
        strong_hits=_matches(card.strong_positive_features, positive),
        supporting_hits=_matches(card.supporting_features, positive),
        contradiction_hits=contradiction_hits,
        disqualifying_hits=disqualifying_hits,
        missing_for_high_confidence=missing,
        full_strong_hits=_matches(card.strong_positive_features, decisive),
        self_contradiction_hits=contradicted_by(card, evidence, subject_id),
    )


#: Separators of the ``required_for_high_confidence`` grammar. ``_and_`` binds tighter than
#: ``_or_``, so ``a_and_b_or_c`` reads as ``(a AND b) OR c``.
_OR = "_or_"
_AND = "_and_"


def requirement_selectors(requirement: str) -> tuple[tuple[str, ...], ...]:
    """Read one requirement token as alternatives of conjoined feature selectors.

    This function is the only definition of that grammar. A selector is a canonical
    feature path (``bark.pattern``) or a feature family (``leaf``), matched exactly or as a
    namespace prefix — there is deliberately no underscore-to-dot fallback, because
    ``bark_pattern`` and ``bark.pattern`` would then both be spellings of the same thing
    and the next malformed token would be silently absorbed instead of failing a gate.

    A selector that matches no observable feature is a requirement no evidence can ever
    satisfy. :func:`unreachable_selectors` finds those; a contract test fails on them.
    """
    return tuple(tuple(alternative.split(_AND)) for alternative in requirement.split(_OR))


def _selector_satisfied(selector: str, observations: tuple[Observation, ...]) -> bool:
    """Whether one selector names a feature this evidence actually carries."""
    return bool(selector) and any(
        observation.feature == selector or observation.feature.startswith(f"{selector}.")
        for observation in observations
    )


def _requirement_satisfied(requirement: str, observations: tuple[Observation, ...]) -> bool:
    """A token like ``needles_or_cones`` needs a full-trust named feature group."""
    return any(
        all(_selector_satisfied(selector, observations) for selector in alternative)
        for alternative in requirement_selectors(requirement)
    )


def unreachable_selectors(card: TaxonCard, features: Collection[str]) -> tuple[str, ...]:
    """Selectors in this card's requirements that no observable feature could ever match.

    ``features`` is the observable vocabulary — every feature any card declares, since that
    is the complete set of observations the knowledge base is able to use. Order-stable and
    de-duplicated. A live disjunction hides a dead limb perfectly: ``bark_pattern_or_leaf``
    kept reporting Betula's bark requirement as missing while the same decision quoted
    ``bark.pattern`` as support, because only the ``leaf`` limb was ever reachable.
    """
    return tuple(
        dict.fromkeys(
            selector
            for requirement in card.required_for_high_confidence
            for alternative in requirement_selectors(requirement)
            for selector in alternative
            if not any(
                feature == selector or feature.startswith(f"{selector}.") for feature in features
            )
        )
    )


def missing_decisive_features(
    card: TaxonCard, evidence: EvidencePacket, subject_id: str
) -> tuple[str, ...]:
    """What the card says is still needed before this taxon can carry a strong claim."""
    return match_card(card, evidence, subject_id).missing_for_high_confidence


def card_value_vocabulary(cards: Iterable[TaxonCard]) -> dict[str, frozenset[str]]:
    """Every ``feature -> values`` pair any card can match, merged across all cards.

    Matching is exact string equality on both halves, so this mapping is the complete set of
    observations the knowledge base is physically able to use. Anything outside it is
    extracted, carried through the packet, shown to every reviewer, and then silently
    discarded at the admission boundary — which is why both the extractor's vocabulary
    context and the quality gate's diagnostic are built from this one function.
    """
    vocabulary: dict[str, set[str]] = {}
    for card in cards:
        expectations = (
            *card.strong_positive_features,
            *card.supporting_features,
            *card.contradictions,
        )
        for expectation in expectations:
            vocabulary.setdefault(expectation.feature, set()).update(expectation.values)
    return {feature: frozenset(values) for feature, values in vocabulary.items()}


def unmatchable_observations(
    evidence: EvidencePacket,
    vocabulary: Mapping[str, frozenset[str]],
) -> tuple[Observation, ...]:
    """Trusted observations that no card can match on feature and value, in packet order.

    Not an error and not a model failure: an honest observation outside the vocabulary is
    worth more than a forced one inside it. It is a *coverage* measurement — of the cards
    when the feature is missing entirely, of the value list when only the value is.

    Restricted to observations that would otherwise have counted. Context-tier and
    untrusted observations never support an identification whatever the cards say, so
    counting them would inflate the gap with entries no card edit could ever recover —
    on the first live run that was the difference between a reported 46% and a real 30%.
    """
    return tuple(
        observation
        for observation in evidence.observations
        if observation.value not in vocabulary.get(observation.feature, frozenset())
        and project_observation(observation).supports_identification
    )
