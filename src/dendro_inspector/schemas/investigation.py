"""Contracts of the adaptive investigation (experimental, off by default).

One round has two model calls with different views of the case, and code between and after
them:

* the **investigator** sees the hypotheses and what is still open between them, and decides
  freely which checks would tell them apart. It reports no reading and no verdict;
* the **probe** makes those looks without being told which taxon any of them is for. It
  reports what is visible, or that it cannot tell;
* code validates the checks, binds every reading to the check that asked for it, and keeps
  an account of what each one did to the evidence.

So a hypothesis may choose where to look and never what is seen there.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import Field, model_validator

from dendro_inspector.schemas.base import (
    Contract,
    FeaturePath,
    Identifier,
    ShortText,
    ValueToken,
)
from dendro_inspector.schemas.evidence import (
    AttachmentStatus,
    Reliability,
    Visibility,
    WoodSurface,
)

#: Upper bounds on one model response. The configured number of checks is applied by code.
MAX_CHECKS_PER_PLAN = 8
MAX_RAISED_HYPOTHESES = 6


# --- the board: what code already knows about the open differential ---------------------


class HypothesisStatus(StrEnum):
    """Where one hypothesis stands on the evidence in hand."""

    ADMITTED = "admitted"
    """Proposed, and admitted by the card boundary."""
    NOT_ADMITTED = "not_admitted"
    """Proposed, and refused there: no trusted evidence matches its card."""
    NOT_PROPOSED = "not_proposed"
    """The evidence opens its card and nobody proposed it, so nobody has weighed it."""
    NO_CARD = "no_card"
    """Named without a card that could check it."""


class HypothesisView(Contract):
    """One hypothesis and the evidence that bears on it, by the cards' own rules."""

    subject_id: Identifier
    taxon: Identifier
    status: HypothesisStatus
    distinguishing_evidence_ids: tuple[Identifier, ...] = Field(
        default=(), description="Readings its card calls strong: they tell it from others."
    )
    compatible_evidence_ids: tuple[Identifier, ...] = Field(
        default=(), description="Readings its card lists as shared with other taxa."
    )
    contradicting_evidence_ids: tuple[Identifier, ...] = ()


class OpenQuestion(Contract):
    """A feature that would tell hypotheses apart and has no trusted reading yet."""

    subject_id: Identifier
    feature: FeaturePath
    bears_on: tuple[Identifier, ...] = Field(description="Hypotheses the reading would move.")
    organ_seen_on: tuple[Identifier, ...] = Field(
        default=(),
        description="Photographs on which something of the same organ was read for this subject.",
    )


class PivotalReading(Contract):
    """A reading the current standing depends on, and how much stands behind it."""

    observation_id: Identifier
    subject_id: Identifier
    feature: FeaturePath
    value: ValueToken
    image_id: Identifier | None = None
    distinguishes: tuple[Identifier, ...] = ()
    contradicts: tuple[Identifier, ...] = ()
    photographs_agreeing: int = Field(
        ge=0,
        description="Distinct photographs with a trusted reading of this value for this subject.",
    )


class ReadingConflict(Contract):
    """One feature read as things that cannot both describe one organ of one tree.

    Stated, not resolved. Bark differs between the base and the crown of one trunk, a
    reading can be wrong, and a photograph can show a different tree than the others.
    """

    subject_id: Identifier
    feature: FeaturePath
    observation_ids: tuple[Identifier, ...]
    image_ids: tuple[Identifier, ...] = ()


class DifferentialBoard(Contract):
    """The open differential, derived from the evidence and the cards. Nobody's opinion."""

    hypotheses: tuple[HypothesisView, ...] = ()
    questions: tuple[OpenQuestion, ...] = ()
    pivotal: tuple[PivotalReading, ...] = ()
    conflicts: tuple[ReadingConflict, ...] = ()
    unread_image_ids: tuple[Identifier, ...] = Field(
        default=(), description="Photographs no observation names."
    )


# --- the investigator's response ---------------------------------------------------------


class FocusBox(Contract):
    """Where to look, in thousandths of the upright photograph's width and height."""

    left: int = Field(ge=0, le=1000)
    top: int = Field(ge=0, le=1000)
    right: int = Field(ge=0, le=1000)
    bottom: int = Field(ge=0, le=1000)

    @model_validator(mode="after")
    def _has_an_area(self) -> FocusBox:
        if self.right <= self.left or self.bottom <= self.top:
            msg = "focus box needs left < right and top < bottom"
            raise ValueError(msg)
        return self


class EvidenceCheck(Contract):
    """One look the investigator asks for: one feature, one subject, one photograph."""

    check_id: Identifier
    subject_id: Identifier
    image_id: Identifier
    feature: FeaturePath
    region: str | None = Field(
        default=None,
        max_length=120,
        description=(
            "Where in the photograph, in words that describe the place and not a taxon: "
            "`lower trunk, left of the path`."
        ),
    )
    focus: FocusBox | None = Field(
        default=None,
        description=(
            "Box around the region, in thousandths of the photograph's width and height, "
            "for a close-up from the original file. Omit it when the whole frame matters."
        ),
    )
    rechecks: Identifier | None = Field(
        default=None,
        description=(
            "The `observation_id` to read a second time, when the point is to test a "
            "reading already in the packet. Same subject, photograph and feature."
        ),
    )
    bears_on: tuple[Identifier, ...] = Field(
        default=(), description="Taxa whose standing the answer would change."
    )


class RaisedHypothesis(Contract):
    """An alternative the investigator wants weighed. A name to test, never support."""

    subject_id: Identifier
    taxon: Identifier
    reason: ShortText


class InvestigationPlan(Contract):
    """What the investigator decided to look at. An empty `checks` ends the investigation."""

    hypotheses: tuple[RaisedHypothesis, ...] = Field(default=(), max_length=MAX_RAISED_HYPOTHESES)
    checks: tuple[EvidenceCheck, ...] = Field(default=(), max_length=MAX_CHECKS_PER_PLAN)
    stop_note: ShortText | None = Field(
        default=None, description="With no checks: why no look at these photographs would help."
    )

    @model_validator(mode="after")
    def _check_ids_are_unique(self) -> InvestigationPlan:
        ids = [check.check_id for check in self.checks]
        if len(ids) != len(set(ids)):
            msg = "duplicate check_id in investigation plan"
            raise ValueError(msg)
        return self


# --- the probe's response ----------------------------------------------------------------


class CheckOutcome(StrEnum):
    READ = "read"
    NOT_RESOLVABLE = "not_resolvable"
    """Looked, and could not tell. Not a statement that the feature is absent."""


class SubjectMatch(StrEnum):
    """Whether the place looked at belongs to the subject the check is about."""

    SAME = "same"
    OTHER = "other"
    UNCLEAR = "unclear"


class CheckResult(Contract):
    """What one look showed. The feature, photograph and subject stay the check's own."""

    check_id: Identifier
    subject_match: SubjectMatch = Field(
        description=(
            "Whether what you looked at belongs to the described subject: `same`, `other` "
            "when it is a different tree or piece, `unclear` when the photographs do not show."
        )
    )
    outcome: CheckOutcome
    value: ValueToken | None = Field(
        default=None, description="The reading. Required for `read`, omitted otherwise."
    )
    visibility: Visibility | None = None
    reliability: Reliability | None = None
    attachment: AttachmentStatus | None = Field(
        default=None,
        description="For a leaf, needle, fruit, cone or branch: is it visibly attached?",
    )
    wood_surface: WoodSurface | None = Field(
        default=None, description="For exposed wood: the kind of surface looked at."
    )
    notes: ShortText | None = None

    @model_validator(mode="after")
    def _a_reading_is_complete(self) -> CheckResult:
        if self.outcome is CheckOutcome.READ and None in (
            self.value,
            self.visibility,
            self.reliability,
        ):
            msg = f"check {self.check_id!r}: `read` needs value, visibility and reliability"
            raise ValueError(msg)
        return self


class ProbeReport(Contract):
    results: tuple[CheckResult, ...] = Field(default=(), max_length=MAX_CHECKS_PER_PLAN)

    @model_validator(mode="after")
    def _one_result_per_check(self) -> ProbeReport:
        ids = [result.check_id for result in self.results]
        if len(ids) != len(set(ids)):
            msg = "duplicate check_id in probe report"
            raise ValueError(msg)
        return self


# --- what code made of it ----------------------------------------------------------------

CheckRejection = Literal[
    "unknown_subject",
    "unknown_image",
    "context_only_feature",
    # The feature path itself names a taxon, so the question would give its answer away.
    "names_a_taxon",
    # The feature was already read there. A second look has to name that reading (`rechecks`),
    # so that a disagreement counts as a disagreement and not as one more reading.
    "already_read",
    "recheck_mismatch",
    # Answered before in this run, or listed twice. Asking until the answer changes is not a
    # check.
    "already_asked",
    "over_limit",
]


class RejectedCheck(Contract):
    check_id: Identifier
    reason: CheckRejection


class LedgerEffect(StrEnum):
    """What one look did to the evidence."""

    ADDED = "added"
    """A feature nobody had read there, though somebody may have tried. One new observation."""
    CONFIRMED = "confirmed"
    """The second look agrees. Nothing is added: the same photograph agreeing with itself is
    not a second piece of evidence. A narrower value that would count for more than the reading
    it narrows is no more than agreement either."""
    REFINED = "refined"
    """The second look read a declared narrower value of the same thing. Added beside it, with
    no better attachment and no more trust than that reading has."""
    CONTESTED = "contested"
    """The two looks disagree. Both stay in the packet and neither supports anything."""
    OWNERSHIP_LOWERED = "ownership_lowered"
    """The second look did not see the part attached, or saw it on something else."""
    NOT_RESOLVED = "not_resolved"
    SUBJECT_UNCLEAR = "subject_unclear"
    OTHER_SUBJECT = "other_subject"
    NOT_RETURNED = "not_returned"


#: Effects that change the packet, and so are news to everything downstream.
CHANGING_EFFECTS: frozenset[LedgerEffect] = frozenset(
    {
        LedgerEffect.ADDED,
        LedgerEffect.REFINED,
        LedgerEffect.CONTESTED,
        LedgerEffect.OWNERSHIP_LOWERED,
    }
)


class LedgerEntry(Contract):
    """One look, accounted for. Every accepted check has exactly one entry."""

    check_id: Identifier
    subject_id: Identifier
    feature: FeaturePath
    image_id: Identifier
    effect: LedgerEffect
    observation_id: Identifier | None = Field(
        default=None, description="The observation this look added, if it added one."
    )
    rechecked_id: Identifier | None = Field(
        default=None,
        description=(
            "The reading this look was compared with. The check may not have named it: a tree "
            "and the loose part the uploader said is its own are one witness."
        ),
    )
    earlier_value: ValueToken | None = None
    value: ValueToken | None = None
    still_objects: bool = Field(
        default=False,
        description=(
            "The look took support away from a trusted reading. It counts for no tree now, "
            "or only on the uploader's word, and still counts against the trees it does not "
            "fit."
        ),
    )


class StopReason(StrEnum):
    """Why the investigation ended after this round."""

    NO_CHECK_REQUESTED = "no_check_requested"
    ALL_CHECKS_REJECTED = "all_checks_rejected"
    NO_NEW_INFORMATION = "no_new_information"
    ROUND_BUDGET_SPENT = "round_budget_spent"
    SPEND_LIMIT_REACHED = "spend_limit_reached"
    """Left out under a limit of the run. A shadow round is left out under any limit that is
    set, `deadline_seconds` included, whether or not it was near."""
    NO_PHOTOGRAPHS = "no_photographs"
    UNUSABLE_RESPONSE = "unusable_response"
    PROVIDER_FAILED = "provider_failed"
    """Shadow mode only: the call failed, and the answer it was not part of goes on."""
    SHADOW_ONLY = "shadow_only"


class InvestigationTrigger(StrEnum):
    OPEN_DIFFERENTIAL = "open_differential"
    REVIEW_CORRECTION = "review_correction"


class InvestigationRecord(Contract):
    """One round, whole: what was open, what was asked, what was seen, what it changed."""

    round_index: int = Field(ge=1)
    trigger: InvestigationTrigger = InvestigationTrigger.OPEN_DIFFERENTIAL
    applied: bool = Field(description="False in shadow mode: recorded, and nothing changed.")
    evidence_revision: int | None = Field(
        default=None, ge=1, description="The evidence revision this round started from."
    )
    board: DifferentialBoard = DifferentialBoard()
    plan: InvestigationPlan | None = Field(default=None, description="As the model returned it.")
    accepted: tuple[EvidenceCheck, ...] = Field(
        default=(), description="The checks sent to the probe, as it was given them."
    )
    rejected: tuple[RejectedCheck, ...] = ()
    region_withheld: tuple[Identifier, ...] = Field(
        default=(),
        description="Checks whose region wording named a taxon and was not shown to the probe.",
    )
    close_ups: tuple[Identifier, ...] = Field(
        default=(), description="Checks for which a close-up of the original was sent."
    )
    report: ProbeReport | None = Field(default=None, description="As the model returned it.")
    ledger: tuple[LedgerEntry, ...] = ()
    stop_reason: StopReason | None = Field(
        default=None, description="None when another round could follow."
    )

    @property
    def changed_evidence(self) -> bool:
        return self.applied and any(entry.effect in CHANGING_EFFECTS for entry in self.ledger)
