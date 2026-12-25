"""Response composer.

Produces the factual answer — structured result plus plain human-readable text — **before**
the tone layer runs. The ordering is the point: the correct answer exists, in full, without
any personality applied to it.

This node also decides two things the tone layer is then not allowed to change:

* **which response format applies** (domain prompt sections 7-11): no version, with
  version, user correct, user wrong, weak photograph;
* **how hard the answer may bite** (sections 4, 5 and 12). Hard mode is a conjunction of
  conditions, not a mood, and being corrected outranks all of them.

Output language defaults to Ukrainian, as the domain prompt specifies.
"""

from __future__ import annotations

from dendro_inspector.config import TargetSelection
from dendro_inspector.graph.executor import NodeContext
from dendro_inspector.graph.state import GraphState
from dendro_inspector.knowledge.evidence_hierarchy import BAND_DECISIVE, EvidenceTier
from dendro_inspector.nodes._support import locale_of
from dendro_inspector.nodes.field_attestation import attested_evidence_ids
from dendro_inspector.schemas.decisions import (
    NO_CLAIM_STATUSES,
    RESULT_SCHEMA_VERSION,
    CaseResponse,
    DecisionStatus,
    FinalDecision,
    HeldBackBy,
    HypothesisStatement,
    HypothesisStatus,
    ResponseFormat,
    StructuredFinalResult,
    SubjectRole,
    TargetSource,
    ToneMode,
    UserClaimVerdict,
    ValidatedIdentity,
)
from dendro_inspector.schemas.evidence import ScaleQuality
from dendro_inspector.schemas.investigation import LedgerEffect
from dendro_inspector.schemas.reference import ReferenceStatus
from dendro_inspector.schemas.reviews import FindingCategory
from dendro_inspector.schemas.taxon import Confidence, Resolution

NODE = "response_composer"

DEFAULT_LOCALE = "en"

_STATUS_PHRASE: dict[str, dict[DecisionStatus, str]] = {
    "uk": {
        DecisionStatus.IDENTIFIED: "Визначено",
        DecisionStatus.PROBABLE: "Найімовірніше",
        DecisionStatus.INSUFFICIENT_EVIDENCE: "Недостатньо доказів",
        DecisionStatus.CONFLICTING_EVIDENCE: "Докази суперечать одне одному",
        DecisionStatus.UNSUPPORTED_USER_CLAIM: "Заявлений об'єкт не підтверджується фото",
        DecisionStatus.KNOWLEDGE_COVERAGE_GAP: "Довідник не покриває цей випадок",
    },
    "en": {
        DecisionStatus.IDENTIFIED: "Identified",
        DecisionStatus.PROBABLE: "Probable",
        DecisionStatus.INSUFFICIENT_EVIDENCE: "Insufficient evidence",
        DecisionStatus.CONFLICTING_EVIDENCE: "Conflicting evidence",
        DecisionStatus.UNSUPPORTED_USER_CLAIM: "Stated object type not supported by the image",
        DecisionStatus.KNOWLEDGE_COVERAGE_GAP: "This knowledge base does not cover this subject",
    },
}

_VERDICT_PHRASE: dict[str, dict[UserClaimVerdict, str]] = {
    "uk": {
        UserClaimVerdict.ACCEPTED: "приймається",
        UserClaimVerdict.POSSIBLE: "можлива, але по цьому фото не залізобетонна",
        UserClaimVerdict.DOUBTFUL: "скоріше ні",
        UserClaimVerdict.REJECTED: "не проходить",
        UserClaimVerdict.NOT_EVALUABLE: "по цьому фото я не можу її ні підтвердити, ні спростувати",
        UserClaimVerdict.NOT_PROVIDED: "—",
    },
    "en": {
        UserClaimVerdict.ACCEPTED: "accepted",
        UserClaimVerdict.POSSIBLE: "possible, but not settled by this photograph",
        UserClaimVerdict.DOUBTFUL: "doubtful",
        UserClaimVerdict.REJECTED: "does not hold",
        UserClaimVerdict.NOT_EVALUABLE: "this photograph can neither support nor refute it",
        UserClaimVerdict.NOT_PROVIDED: "—",
    },
}

_RESOLUTION_PHRASE: dict[str, dict[Resolution, str]] = {
    "uk": {
        Resolution.FAMILY: "родина",
        Resolution.GENUS: "рід",
        Resolution.SPECIES_GROUP: "група видів",
        Resolution.SPECIES: "вид",
        Resolution.UNKNOWN: "невідомо",
    },
    "en": {
        Resolution.FAMILY: "family",
        Resolution.GENUS: "genus",
        Resolution.SPECIES_GROUP: "species group",
        Resolution.SPECIES: "species",
        Resolution.UNKNOWN: "unknown",
    },
}

#: What a confirmed name's status means, in a sentence. Only the statuses a verdict that
#: names a taxon can have; the two no-claim statuses never reach this table.
_VALIDATED_PHRASE: dict[str, dict[DecisionStatus, str]] = {
    "uk": {
        DecisionStatus.IDENTIFIED: (
            "Підтверджено правилами картки довідника з високою впевненістю."
        ),
        DecisionStatus.PROBABLE: (
            "Названо за правилами картки довідника на надійних доказах; впевненість нижча "
            "за високу."
        ),
        DecisionStatus.CONFLICTING_EVIDENCE: (
            "Названо за правилами картки довідника, але надійні докази цьому суперечать."
        ),
        DecisionStatus.UNSUPPORTED_USER_CLAIM: (
            "Названо за фото; заявлений тип об'єкта ним не підтверджується."
        ),
    },
    "en": {
        DecisionStatus.IDENTIFIED: ("Confirmed by the reference card's rules at high confidence."),
        DecisionStatus.PROBABLE: (
            "Named by the reference card's rules from trusted evidence; confidence is below high."
        ),
        DecisionStatus.CONFLICTING_EVIDENCE: (
            "Named by the reference card's rules, but trusted evidence contradicts it."
        ),
        DecisionStatus.UNSUPPORTED_USER_CLAIM: (
            "Named from the photograph; the stated object type is not supported by it."
        ),
    },
}

#: How far the card rules took a hypothesis, in a sentence. Never the word a confirmed
#: name gets: a hypothesis is "most likely" and "not confirmed".
_HYPOTHESIS_PHRASE: dict[str, dict[HypothesisStatus, str]] = {
    "uk": {
        HypothesisStatus.EVIDENCE_SUPPORTED: (
            "Зчитано ознаку, яку картка довідника вважає діагностичною."
        ),
    },
    "en": {
        HypothesisStatus.EVIDENCE_SUPPORTED: (
            "A feature its reference card treats as diagnostic was read."
        ),
    },
}

#: What kept the verdict from naming the hypothesis.
_HELD_BACK_PHRASE: dict[str, dict[HeldBackBy, str]] = {
    "uk": {
        "reviewer_recommendation": "Рецензія втримала відповідь на ширшому рівні.",
        "review_finding": "Зауваження рецензії знизило відповідь на один рівень.",
        "abstention": "Система утрималася від вужчої відповіді.",
    },
    "en": {
        "reviewer_recommendation": "A review held the answer at a broader level.",
        "review_finding": "A review finding lowered the answer by one level.",
        "abstention": "The run abstained from a narrower answer.",
    },
}

#: Internal reason codes this code emits. They are identifiers, not sentences, and a reader
#: shown ``scale_absent`` under "what remains uncertain" is being handed a variable name.
#: The extractor's own limitation vocabulary is open, so anything unmapped is de-coded
#: rather than printed raw — a renderer boundary, not an exhaustive dictionary.
_REASON_PHRASE: dict[str, dict[str, str]] = {
    "uk": {
        "possible_multiple_taxa": "у кадрі може бути більше ніж одна порода",
        "scale_absent": "у кадрі немає масштабного орієнтира",
        "scale_approximate": "масштаб у кадрі лише приблизний",
        "abstained": ("система утрималася від сильнішого висновку; цей результат навмисно ширший"),
        "spend_limit_investigation": (
            "фотографії можна було переглянути ще раз, щоб розрізнити варіанти, але цього "
            "не зроблено: вичерпано ліміт витрат на цю інспекцію"
        ),
        "spend_limit_correction_retry": (
            "перевірка просила переглянути ознаки ще раз, але цього не зроблено: "
            "вичерпано ліміт витрат на цю інспекцію"
        ),
        "spend_limit_arbitration": (
            "незалежну перевірку мали провести, але не провели: "
            "вичерпано ліміт витрат на цю інспекцію"
        ),
        "knowledge_coverage_gap": (
            "частина побачених ознак не описана жодною карткою цього довідника — "
            "це межа бази знань, а не якості фото"
        ),
    },
    "en": {
        "possible_multiple_taxa": "the frame may hold more than one taxon",
        "scale_absent": "no scale reference in the frame",
        "scale_approximate": "scale in the frame is only approximate",
        "abstained": (
            "the run abstained; this verdict is deliberately broader than the evidence earned"
        ),
        "spend_limit_investigation": (
            "the photographs could have been looked at again to tell the candidates apart and "
            "were not: this inspection reached its spend limit"
        ),
        "spend_limit_correction_retry": (
            "review asked for a second look at the evidence and it was not run: this "
            "inspection reached its spend limit"
        ),
        "spend_limit_arbitration": (
            "an independent review was due and was not run: this inspection reached its spend limit"
        ),
        "knowledge_coverage_gap": (
            "some features visible in this photograph are not described by any card in this "
            "knowledge base — a limit of the reference data, not of the photograph"
        ),
    },
}


def render_reason_code(token: str, locale: str) -> str:
    """Render one internal reason code for a reader. Codes never reach the page raw."""
    phrase = _REASON_PHRASE[locale].get(token)
    if phrase is not None:
        return phrase
    return token.replace("_", " ").strip()


_LABELS: dict[str, dict[str, str]] = {
    "uk": {
        "subject": "Об'єкт",
        "version": "Версія",
        "my_verdict": "Мій вердикт",
        "features": "Ознаки",
        "why_not": "Чому не найближчі альтернативи",
        "verdict": "Вердикт",
        "confidence": "Впевненість",
        "need_photo": "Для точнішого висновку потрібне фото",
        "uncertain": "Що лишається невизначеним",
        "none_recorded": "не зафіксовано",
        "no_taxon": "по цьому фото не можна чесно визначити породу",
        "no_confirmed_taxon": "по цьому фото жодну породу не підтверджено",
        "hypothesis": "Непідтверджена гіпотеза",
        "hypothesis_line": "Ймовірно, {name} ({level}) — не підтверджено.",
        "role_target": "Саме про цей об'єкт запит.",
        "role_context": "Також у кадрі; запит не про цей об'єкт.",
        "no_target": (
            "На фото кілька об'єктів ({count}), і жоден не позначено як той, про який запит. "
            "Нижче окрема відповідь для кожного."
        ),
        "nothing_would_change": "додаткове фото вже нічого не змінить",
        "placeholder": (
            "> **Демонстраційні дані.** Довідник порід у цій збірці — мінімальний "
            "демонстраційний набір, не перевірений дендрологом. Сприймай таксономію вище "
            "як демонстрацію механіки, а не як визначення."
        ),
        "no_result": "Для цього запиту не вдалося сформувати результат.",
    },
    "en": {
        "subject": "Subject",
        "version": "Your version",
        "my_verdict": "My verdict",
        "features": "Evidence",
        "why_not": "Why not the nearest alternatives",
        "verdict": "Verdict",
        "confidence": "Confidence",
        "need_photo": "For a firmer conclusion, photograph",
        "uncertain": "What remains uncertain",
        "none_recorded": "none recorded",
        "no_taxon": "this photograph cannot honestly carry a taxon",
        "no_confirmed_taxon": "no taxon is confirmed from this photograph",
        "hypothesis": "Unconfirmed hypothesis",
        "hypothesis_line": "Most likely {name} ({level}) — not confirmed.",
        "role_target": "This is the subject the request is about.",
        "role_context": "Also in the frame; the request is not about this subject.",
        "no_target": (
            "These photographs show {count} subjects, and none is designated as the one "
            "asked about. Each has its own answer below."
        ),
        "nothing_would_change": "no further photograph would change this",
        "placeholder": (
            "> **Placeholder knowledge.** This build ships a minimal demonstration pack "
            "that has not been reviewed by a dendrologist. Treat the taxonomy above as a "
            "wiring demonstration, not as identification."
        ),
        "no_result": "No result could be produced for this case.",
    },
}


def select_format(decision: FinalDecision, tone: ToneMode) -> ResponseFormat:
    """Pick the domain prompt's response shape for this decision."""
    if decision.status in NO_CLAIM_STATUSES:
        return ResponseFormat.WEAK_PHOTO
    match decision.user_claim_verdict:
        case UserClaimVerdict.NOT_PROVIDED:
            return ResponseFormat.NO_VERSION
        case UserClaimVerdict.ACCEPTED:
            return ResponseFormat.USER_CORRECT
        case UserClaimVerdict.REJECTED if tone is ToneMode.HARD:
            return ResponseFormat.USER_WRONG
        case _:
            return ResponseFormat.WITH_VERSION


def decide_tone(state: GraphState) -> tuple[ToneMode, bool]:
    """Decide how hard the answer may bite, and whether a joke is permitted.

    Section 4 lists the conditions for hard mode as a conjunction, and section 12 makes
    correction outrank everything. Every clause below is one of the prompt's, and each is
    checkable without asking a model how confident it feels.
    """
    guard = state.guard
    decisions = state.decisions

    # Section 12: an explicit challenge calls for restraint, not an assumed admission of error.
    if guard is not None and guard.user_challenges_previous_result:
        return ToneMode.CORRECTIVE, False

    if not decisions:
        return ToneMode.CAUTIOUS, False

    accepted = {
        finding.category
        for synthesis in (state.synthesis, state.arbiter_synthesis)
        if synthesis is not None
        for finding in synthesis.accepted_findings
    }
    restraint_findings = accepted & {
        FindingCategory.COLOUR_OVERWEIGHTING,
        FindingCategory.UNSUPPORTED_CLAIM,
        FindingCategory.OVERLOOKED_ALTERNATIVE,
        FindingCategory.MISSING_DECISIVE_FEATURE,
    }

    leaders_close = any(candidate_set.leaders_are_close() for candidate_set in state.candidate_sets)

    hard = all(
        (
            bool(state.case.user_claim),
            not state.case.user_has_field_context,
            all(d.user_claim_verdict is UserClaimVerdict.REJECTED for d in decisions),
            all(d.confidence is Confidence.HIGH for d in decisions),
            all(d.evidence_tier >= int(EvidenceTier.FOLIAGE) for d in decisions),
            all(not d.abstained for d in decisions),
            not restraint_findings,
            not leaders_close,
        )
    )
    if hard:
        return ToneMode.HARD, True

    # The cautious voice opens with "I would not claim 95+ here", so it may not be used when
    # any subject in the answer sits in the 95-100 band. Bark tier alone used to force it,
    # and a card-declared diagnostic bark reading (white papery birch, prompt sections 6 and
    # 14) is bark tier in that band: the answer then said 95-100 and "not 95+" in the same
    # breath. Every other bark-tier or low-confidence answer still reads cautious.
    if any(d.confidence_band == BAND_DECISIVE for d in decisions):
        return ToneMode.MEASURED, False
    cautious = any(
        d.confidence is Confidence.LOW or d.evidence_tier <= int(EvidenceTier.BARK)
        for d in decisions
    )
    return (ToneMode.CAUTIOUS if cautious else ToneMode.MEASURED), False


def verdict_line(decision: FinalDecision, locale: str) -> str:
    """One sentence that renders the exact identity selected by the decision engine."""
    labels = _LABELS[locale]
    phrase = _STATUS_PHRASE[locale][decision.status]
    if decision.selected_taxon is None or decision.resolution is Resolution.UNKNOWN:
        # With a hypothesis on the next line, "cannot carry a taxon" would be answered by
        # the answer itself. What is true in both cases is that nothing was confirmed.
        nothing = "no_taxon" if decision.visual_hypothesis is None else "no_confirmed_taxon"
        return f"{phrase} — {labels[nothing]}."
    name = decision.selected_taxon_display_name or decision.selected_taxon
    level = _RESOLUTION_PHRASE[locale][decision.resolution]
    return f"{phrase}: {name} ({level}), {labels['confidence'].lower()} {decision.confidence_band}."


def validated_identity(decision: FinalDecision, locale: str) -> ValidatedIdentity | None:
    """The confirmed name as its own object, or None when the verdict names nothing."""
    if decision.selected_taxon is None or decision.resolution is Resolution.UNKNOWN:
        return None
    return ValidatedIdentity(
        taxon=decision.selected_taxon,
        display_name=decision.selected_taxon_display_name or decision.selected_taxon,
        resolution=decision.resolution,
        confidence=decision.confidence,
        confidence_band=decision.confidence_band,
        status=decision.status,
        explanation=_VALIDATED_PHRASE[locale].get(
            decision.status, _STATUS_PHRASE[locale][decision.status]
        ),
    )


def hypothesis_statement(decision: FinalDecision, locale: str) -> HypothesisStatement | None:
    """The decision's hypothesis with its status and its reason in words."""
    hypothesis = decision.visual_hypothesis
    if hypothesis is None:
        return None
    reason = _HELD_BACK_PHRASE[locale][hypothesis.held_back_by]
    return HypothesisStatement(
        taxon=hypothesis.taxon,
        display_name=hypothesis.display_name,
        resolution=hypothesis.resolution,
        status=hypothesis.status,
        held_back_by=hypothesis.held_back_by,
        explanation=f"{_HYPOTHESIS_PHRASE[locale][hypothesis.status]} {reason}",
    )


def hypothesis_line(statement: HypothesisStatement, locale: str) -> str:
    """The one reader-facing sentence pair for a hypothesis: the name, then why it is not more.

    It says "most likely" and "not confirmed" and never borrows a verdict's status word,
    so the line cannot be read as the answer above it.
    """
    labels = _LABELS[locale]
    named = labels["hypothesis_line"].format(
        name=statement.display_name, level=_RESOLUTION_PHRASE[locale][statement.resolution]
    )
    return f"**{labels['hypothesis']}.** {named} {statement.explanation}"


def designate_targets(
    subject_ids: tuple[str, ...],
    proposed: str | None = None,
    selection: TargetSelection = TargetSelection.SINGLE_SUBJECT,
) -> tuple[dict[str, SubjectRole], TargetSource]:
    """Decide which results are the answer. Pure, and it changes no verdict.

    A lone subject is the target because nothing else could be meant. Among several,
    nothing code can check says which one the request is about, so none is designated:
    presenting the first as the answer is how a tree in the background came to be reported
    as the tree asked about. Under ``target_selection = extractor`` the extractor's proposal
    designates one, when it names a subject that has a verdict here.
    """
    if len(subject_ids) == 1:
        return {subject_ids[0]: SubjectRole.TARGET}, TargetSource.SINGLE_SUBJECT
    if selection is TargetSelection.EXTRACTOR and proposed in subject_ids:
        return (
            {
                subject_id: SubjectRole.TARGET if subject_id == proposed else SubjectRole.CONTEXT
                for subject_id in subject_ids
            },
            TargetSource.EXTRACTOR_PROPOSAL,
        )
    return dict.fromkeys(subject_ids, SubjectRole.UNSPECIFIED), TargetSource.NONE


def build_result(
    decision: FinalDecision,
    locale: str,
    state: GraphState | None = None,
    *,
    role: SubjectRole = SubjectRole.UNSPECIFIED,
) -> StructuredFinalResult:
    supporting = _supporting_evidence(decision, state)
    ruled_out: tuple[str, ...] = ()
    if decision.nearest_alternative:
        reason = decision.strongest_contradiction or _LABELS[locale]["none_recorded"]
        ruled_out = (f"{decision.nearest_alternative}: {reason}",)
    return StructuredFinalResult(
        validated_identity=validated_identity(decision, locale),
        visual_hypothesis=hypothesis_statement(decision, locale),
        verdict=verdict_line(decision, locale),
        subject=decision.subject_id,
        subject_role=role,
        taxonomic_resolution=decision.resolution,
        confidence=decision.confidence,
        confidence_band=decision.confidence_band,
        user_claim_verdict=decision.user_claim_verdict,
        supporting_evidence=supporting,
        ruled_out=ruled_out,
        strongest_contradiction=decision.strongest_contradiction,
        nearest_alternative=decision.nearest_alternative,
        limitations=_limitations(decision, state, locale),
        best_next_photo=decision.best_next_photo,
        open_world_candidates=tuple(c.taxon for c in decision.open_world_candidates),
    )


def _supporting_evidence(
    decision: FinalDecision,
    state: GraphState | None,
) -> tuple[str, ...]:
    """Use admitted observations when an abstaining decision has no candidate summary."""
    if decision.supporting_evidence:
        return decision.supporting_evidence
    if state is None or state.evidence is None:
        return ()
    return tuple(
        f"{observation.feature} = {observation.value}"
        for observation in state.evidence.visible_observations_for(decision.subject_id)
    )[:8]


_ATTESTED_TEXT: dict[str, str] = {
    "en": (
        "{count} observation(s) of loose parts ({evidence}) were counted as this tree's on "
        "your word that every photo shows it. They support the answer but cannot settle it "
        "alone; a photo of a leaf or fruit still on the tree would."
    ),
    "uk": (
        "{count} спостереження відокремлених частин ({evidence}) зараховано цьому дереву з "
        "твоїх слів, що всі фото — його. Вони підтримують відповідь, але самі її не "
        "вирішують; фото листка чи плоду ще на дереві — вирішило б."
    ),
}

#: The two looks an investigation compared, and what came of their disagreement.
_CONTESTED_TEXT: dict[str, str] = {
    "en": (
        "{image}: two separate looks at {feature} disagreed ({first} / {second}), so neither "
        "reading was counted in favour of any tree"
    ),
    "uk": (
        "{image}: два окремі перегляди ознаки {feature} розійшлися ({first} / {second}), тому "
        "жоден не зараховано на користь якоїсь породи"
    ),
}

#: Added when the first of the two looks was trusted: see ``LedgerEntry.still_objects``.
_STILL_OBJECTS_TEXT: dict[str, str] = {
    "en": "; the first still counts against the trees it does not fit",
    "uk": "; перший і далі свідчить проти порід, яким не відповідає",
}

#: At most this many open-world hypotheses are spelled out per subject.
_MAX_OPEN_WORLD_LINES = 2

_OPEN_WORLD_TEXT: dict[str, dict[str, str]] = {
    "en": {
        "line": (
            "Outside this knowledge base: {taxon} ({resolution}) is also consistent with "
            "{count} trusted observation(s) here ({evidence}). It is a model hypothesis with "
            "no card, so no feature rule checked it and it did not shape this verdict"
            "{reference}. `dendro draft-card {taxon}` drafts a card for review."
        ),
        "covered": (
            "Also proposed: {taxon} ({resolution}), consistent with {count} trusted "
            "observation(s) here ({evidence}). The knowledge base knows it only as a broader "
            "name on {cards}, so it was not admitted as a candidate for this subject and did "
            "not shape this verdict{reference}."
        ),
        "ranked_above": " The model ranked it above the verdict's taxon.",
        "verified": "; an external reference recognises the name",
    },
    "uk": {
        "line": (
            "Поза цим довідником: {taxon} ({resolution}) також узгоджується з {count} "
            "надійними спостереженнями тут ({evidence}). Це гіпотеза моделі без картки: "
            "жодне правило ознак її не перевіряло, і на вердикт вона не вплинула"
            "{reference}. `dendro draft-card {taxon}` готує картку на перевірку."
        ),
        "covered": (
            "Також запропоновано: {taxon} ({resolution}), узгоджується з {count} надійними "
            "спостереженнями тут ({evidence}). Довідник знає цю назву лише як ширшу для "
            "{cards}, тож кандидатом для цього об'єкта її не допущено, і на вердикт вона не "
            "вплинула{reference}."
        ),
        "ranked_above": " Модель поставила її вище за таксон вердикту.",
        "verified": "; зовнішнє джерело визнає цю назву",
    },
}


def _open_world_lines(decision: FinalDecision, locale: str) -> list[str]:
    """One reader-facing line per retained open-world hypothesis, most plausible first.

    Uncovered names are missing taxonomy and get a draft-card pointer; names a card already
    declares in a broader form are said to be known, just not admitted for this subject.
    """
    text = _OPEN_WORLD_TEXT.get(locale, _OPEN_WORLD_TEXT["en"])
    ranked = sorted(decision.open_world_candidates, key=lambda c: c.proposed_rank)
    lines: list[str] = []
    for candidate in ranked[:_MAX_OPEN_WORLD_LINES]:
        verified = candidate.reference_status is ReferenceStatus.EXTERNALLY_VERIFIED
        # A name some card already declares (a genus of a carded species) is not missing
        # taxonomy: saying "outside this knowledge base" and suggesting a new card for it
        # was false. golden-020 retained `robinia`, which `robinia_pseudoacacia` declares.
        template = text["line"] if candidate.uncovered else text["covered"]
        line = template.format(
            taxon=candidate.taxon,
            resolution=candidate.resolution.value,
            count=len(candidate.supporting_evidence_ids),
            evidence=", ".join(candidate.supporting_evidence_ids[:4]),
            reference=text["verified"] if verified else "",
            cards=", ".join(candidate.covered_by[:3]),
        )
        if decision.open_world_conflict and not lines:
            line += text["ranked_above"]
        lines.append(line)
    return lines


def _contested_lines(
    decision: FinalDecision, state: GraphState | None, locale: str
) -> tuple[str, ...]:
    """Readings two looks disagreed about: a reader comparing photographs should know.

    Told of the subject that was asked about and of the one the first reading counted for. The
    uploader can have said that a loose part is this tree's.
    """
    if state is None or state.evidence is None:
        return ()
    own = {row.observation_id for row in state.evidence.observations_for(decision.subject_id)}
    return tuple(
        _CONTESTED_TEXT.get(locale, _CONTESTED_TEXT["en"]).format(
            image=entry.image_id,
            feature=entry.feature,
            first=entry.earlier_value,
            second=entry.value,
        )
        + (
            _STILL_OBJECTS_TEXT.get(locale, _STILL_OBJECTS_TEXT["en"])
            if entry.still_objects
            else ""
        )
        for record in state.investigations
        if record.applied
        for entry in record.ledger
        if entry.effect is LedgerEffect.CONTESTED
        and (entry.subject_id == decision.subject_id or entry.rechecked_id in own)
    )


def _limitations(
    decision: FinalDecision,
    state: GraphState | None,
    locale: str,
) -> tuple[str, ...]:
    """Combine decision questions with limitations already recorded in the evidence packet.

    Two channels meet here: prose the graph already wrote, and reason codes. The codes go
    through :func:`render_reason_code`, because this tuple is printed to a person.
    """
    items = [render_reason_code("abstained", locale)] if decision.abstained else []
    # A stage the spend limit left out is a fact about this run, not about the photograph
    # or the tree. It goes ahead of everything the eight-item cap below could drop.
    if state is not None:
        items.extend(
            render_reason_code(f"spend_limit_{stop}", locale) for stop in state.budget_stops
        )
    # Ahead of the reviewer prose, and deliberately: the eight-item cap below means a late
    # entry is a dropped entry, and this is the one limitation a reader cannot infer from
    # the photograph they took. Everything else here describes their image; this describes
    # ours. Skipped when the gap *is* the verdict, where the status line already says so and
    # the photo planner names the features — this line is for the run that did reach a claim
    # while part of its evidence sat outside the cards, and nothing else would mention it.
    coverage = state.quality.knowledge_coverage if state and state.quality else None
    if (
        coverage is not None
        and coverage.has_potential_gap
        and decision.status is not DecisionStatus.KNOWLEDGE_COVERAGE_GAP
    ):
        items.append(render_reason_code("knowledge_coverage_gap", locale))
    # Also ahead of the reviewer prose, for the same reason: with open-world discovery on,
    # a trusted hypothesis outside the cards is kept on the decision, and this is the only
    # place a reader learns the model saw something the knowledge base cannot name.
    items.extend(_open_world_lines(decision, locale))
    attested = (
        attested_evidence_ids(state.evidence, decision.subject_id)
        if state is not None and state.evidence is not None
        else ()
    )
    if attested:
        items.append(
            _ATTESTED_TEXT.get(locale, _ATTESTED_TEXT["en"]).format(
                count=len(attested), evidence=", ".join(attested[:6])
            )
        )
    items.extend(_contested_lines(decision, state, locale))
    items.extend(decision.unresolved_questions)
    if state is None or state.evidence is None:
        return tuple(items)

    evidence = state.evidence
    items.extend(render_reason_code(token, locale) for token in evidence.context_limitations)
    if evidence.possible_multiple_taxa:
        items.append(render_reason_code("possible_multiple_taxa", locale))

    subject = next(
        (item for item in evidence.subjects if item.subject_id == decision.subject_id),
        None,
    )
    image_ids = set(subject.image_ids) if subject is not None else set()
    for limitation in evidence.image_limitations:
        if subject is not None and limitation.image_id not in image_ids:
            continue
        if subject is None and decision.subject_id != "case":
            continue
        if limitation.notes:
            items.append(limitation.notes)
        if limitation.scale is not ScaleQuality.EXACT:
            rendered = render_reason_code(f"scale_{limitation.scale.value}", locale)
            items.append(f"{limitation.image_id}: {rendered}")

    return tuple(dict.fromkeys(items))[:8]


def _render_block(
    result: StructuredFinalResult,
    decision: FinalDecision,
    state: GraphState,
    locale: str,
    response_format: ResponseFormat,
) -> str:
    labels = _LABELS[locale]
    lines = [f"### {labels['subject']}: {result.subject}", ""]
    # Only where a reader could otherwise take the wrong block for the answer. A lone
    # subject reads exactly as it did before roles existed.
    if result.subject_role is SubjectRole.CONTEXT:
        lines += [f"*{labels['role_context']}*", ""]
    elif result.subject_role is SubjectRole.TARGET and len(state.decisions) > 1:
        lines += [f"*{labels['role_target']}*", ""]

    if response_format is not ResponseFormat.NO_VERSION and state.case.user_claim:
        lines.append(f"**{labels['version']}:** {state.case.user_claim}")
        lines.append(
            f"**{labels['my_verdict']}:** {_VERDICT_PHRASE[locale][decision.user_claim_verdict]}"
        )
        lines.append("")

    lines.append(f"**{labels['verdict']}.** {result.verdict}")
    lines.append("")

    if result.visual_hypothesis is not None:
        lines.append(hypothesis_line(result.visual_hypothesis, locale))
        lines.append("")

    lines.append(f"**{labels['features']}:**")
    if result.supporting_evidence:
        lines.extend(f"- {item}" for item in result.supporting_evidence)
    else:
        lines.append(f"- {labels['none_recorded']}")
    lines.append("")

    if result.ruled_out:
        lines.append(f"**{labels['why_not']}:**")
        lines.extend(f"- {item}" for item in result.ruled_out)
        lines.append("")

    lines.append(f"**{labels['uncertain']}:**")
    if result.limitations:
        lines.extend(f"- {item}" for item in result.limitations)
    else:
        lines.append(f"- {labels['none_recorded']}")
    lines.append("")

    lines.append(f"**{labels['confidence']}:** {result.confidence_band}")
    lines.append("")

    if result.best_next_photo:
        lines.append(
            f"**{labels['need_photo']}:** `{result.best_next_photo.target}` — "
            f"{result.best_next_photo.reason}"
        )
    else:
        lines.append(f"**{labels['need_photo']}:** {labels['nothing_would_change']}")
    return "\n".join(lines)


def render_human_readable(
    results: tuple[StructuredFinalResult, ...],
    decisions: tuple[FinalDecision, ...],
    state: GraphState,
    *,
    locale: str,
    response_format: ResponseFormat,
    placeholder_knowledge: bool,
) -> str:
    if not results:
        return _LABELS[locale]["no_result"]

    # The answer comes first. The sort is stable, so nothing moves unless a designated
    # target was not already the first subject.
    ordered = sorted(
        zip(results, decisions, strict=False),
        key=lambda pair: pair[0].subject_role is not SubjectRole.TARGET,
    )
    blocks = [
        _render_block(result, decision, state, locale, response_format)
        for result, decision in ordered
    ]
    text = "\n\n---\n\n".join(blocks)
    if len(results) > 1 and all(
        result.subject_role is SubjectRole.UNSPECIFIED for result in results
    ):
        text = _LABELS[locale]["no_target"].format(count=len(results)) + "\n\n" + text
    if placeholder_knowledge:
        text += "\n\n" + _LABELS[locale]["placeholder"]
    return text


async def run(state: GraphState, ctx: NodeContext) -> GraphState:
    locale = locale_of(state)
    tone, joke_allowed = decide_tone(state)
    roles, target_source = designate_targets(
        tuple(decision.subject_id for decision in state.decisions),
        state.proposed_target_subject_id,
        ctx.config.graph.target_selection,
    )
    results = tuple(
        build_result(decision, locale, state, role=roles[decision.subject_id])
        for decision in state.decisions
    )
    targets = tuple(
        decision for decision in state.decisions if roles[decision.subject_id] is SubjectRole.TARGET
    )
    # The response shape follows the subject the request is about. With none designated
    # it follows the first, as it always has.
    lead = targets[0] if len(targets) == 1 else (state.decisions[0] if state.decisions else None)
    response_format = select_format(lead, tone) if lead is not None else ResponseFormat.NO_VERSION
    placeholder = any(
        (card := ctx.knowledge.try_taxon(decision.selected_taxon)) is not None
        and card.placeholder_content
        for decision in state.decisions
        if decision.selected_taxon
    ) or any(
        leader is not None
        and (card := ctx.knowledge.try_taxon(leader.taxon)) is not None
        and card.placeholder_content
        for candidate_set in state.candidate_sets
        if (leader := candidate_set.leader) is not None
    )
    response = CaseResponse(
        schema_version=RESULT_SCHEMA_VERSION,
        case_id=state.case.case_id,
        results=results,
        decisions=state.decisions,
        target_subject_ids=tuple(decision.subject_id for decision in targets),
        target_source=target_source,
        human_readable=render_human_readable(
            results,
            state.decisions,
            state,
            locale=locale,
            response_format=response_format,
            placeholder_knowledge=placeholder,
        ),
        tone_mode=tone,
        response_format=response_format,
        joke_allowed=joke_allowed,
        locale=locale,
    )
    return state.evolve(response=response)
