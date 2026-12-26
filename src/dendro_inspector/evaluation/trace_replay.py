"""Replay a stored run's evidence through today's deterministic decision logic.

A live run records, in its trace, every observation the extractor produced and every
candidate the generator proposed together with what admission did to it. That is enough to
ask a narrow question offline and for free: *given exactly that evidence and those
proposals, what does the current code decide?*

The replay scripts the fake provider with the recorded packet and proposals. Reviewers are
replayed one of two ways:

* ``neutral`` (the default) gives every reviewer a pass with no findings. It measures the
  deterministic layer — admission, card matching, tiers, ceilings, the claim cap — and
  nothing a reviewer model added. That is the layer a knowledge or admission change touches,
  which makes it the right before/after instrument for one, and the wrong instrument for
  judging a model.
* ``recorded`` gives every reviewer the review it returned in the live run, read from the
  trace's ``review_rounds``. It measures what today's adjudication and decision rules make
  of those same reviews, which is the instrument for a change to how review binds a
  verdict. A trace written before reviews were recorded cannot be replayed this way, and
  the replay says so rather than substituting neutral reviewers.

What a trace does not carry is reconstructed conservatively and reported by
:func:`replay_gaps`, never invented:

* Subject kinds are read from ``evidence_context`` where the trace has it. Older traces do
  not record them: they are inferred from the subject id's wording, and
  :func:`replay_fidelity` checks that the rebuilt packet assigns every observation the trust
  and tier the live run recorded. A record whose trust does not reproduce is flagged.
* Evidence the uploader vouched for (``user_attested``) is re-derived rather than copied.
  A trace with evidence history replays each statement from its recorded outcome, on the
  raw packet. Without history the reading is replayed as ``unknown`` on the tree, because
  the subject and status it was filed under were not recorded. Readings credited by the
  earlier field-context rule, which needed no statement, replay uncredited;
  :func:`replay_gaps` and :func:`replay_fidelity` report them.
* Inferences are replayed where the trace has them. From an older trace, a proposal that
  cited an inference id loses that id.
* Older traces omit wood surfaces. They replay as ``unknown``, never as prepared end grain;
  any resulting trust or tier change is reported by :func:`replay_fidelity`.
* A rejected proposal's resolution and score are not recorded. Resolution is read from the
  taxon id's shape and the score is taken as ``weak``; admission recomputes both anyway.
* Without evidence history, only the last internal review round is replayed. A retried run
  uses that round's reviews on every pass, so the earlier retry route is not reconstructed.
* The case's own inputs — declared object type, location, the user's claim and note — are
  not in the trace. A record that used any of them replays without it.
* The photographs a case submitted are recorded from trace schema 6 (``photo_coverage``).
  A replay then holds every photograph the extraction was given, read or not, so it
  accounts for the same photographs; one that was never sent is left out. An older trace
  replays only the photographs its evidence names, and its coverage stays unknown.
* A spend limit is replayed as a count of requests only. Scripted calls report no token
  usage and repeat no repair attempt, so a run that a token limit stopped, or that a
  repair attempt took to its request limit, routes on in a replay, asks for a response it
  never recorded, and is reported unavailable.
* An investigation (trace schema 7) replays from its recorded plans and readings in
  ``recorded`` mode: code checks, merges and re-ranks them again, so a change to the
  evidence ledger can be measured. A round whose response was unusable was not recorded and
  makes the route unavailable, except in shadow mode, where no round follows it and no answer
  depends on it. So does a round in which today's code accepts other checks than the run did,
  because a reading is filed under the number of its check and answers no other question, or
  adds other readings, or under other ids, than the recorded proposals and reviews were given.
  ``neutral`` mode starts from the evidence the investigation left and answers for the
  investigator with "nothing to check". A run recorded without an investigation cannot be
  replayed with one: nobody made the looks.
* Evidence an investigation left has no raw packet, so ``neutral`` mode hands the final
  ledger back as the extraction and does not apply the uploader's statements to it again.
  If no rounds were recorded, the packets alone must show that each merge only added
  readings. A lowered reading could otherwise lose the objection it still carries. An
  extraction cannot carry what only code sets: a lowered reading that still rules a tree out,
  or a part credited on the uploader's word. Evidence that holds either is unavailable in
  ``neutral`` mode and replays in ``recorded`` mode.
* A reviewer whose model a review plan did not call (``model_called: false``) left no
  response. A replay that reaches it with evidence history reports the route as unavailable
  rather than scripting a pass. The other direction is allowed: a replay run with adaptive
  routing switched on may leave recorded reviews unread, which is the route under test.

Schema-3 traces also carry complete raw and effective packets by extraction revision. The
audit reads the final effective artifact, while replay gives the fake extractor its original
raw packet and the generator its original proposal. This preserves notes, parent/component
attribution and rejected candidates without guessing them from the compact ledger. The
``recorded`` mode starts at the first extraction and consumes each revision's proposals
and reviews in sequence, bound to its graph retry index. Missing responses and divergent
routes fail explicitly. ``neutral`` mode still starts at the final extraction. Neither
mode reproduces the original case inputs or unsuccessful provider repair attempts.

A replay runs under the caller's settings unless it is asked for the run's own. That
matters for the route: a run recorded with the arbiter called on every decision leaves an
arbiter response that a replay under the default escalation policy never reads, and the
replay is then unavailable. ``settings="recorded"`` takes the escalation and graph
settings from the trace's ``runtime_identity`` (trace schema 5) and applies the caller's
explicit overrides on top, so the recorded route is reproduced and only the policy under
test differs. A trace that records no settings is unavailable that way, never replayed
under the caller's settings instead.
"""

from __future__ import annotations

import json
import tempfile
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from dendro_inspector.config import (
    Adapter,
    AppConfig,
    EscalationPolicy,
    GraphConfig,
    InvestigationMode,
    ProviderConfig,
    Role,
)
from dendro_inspector.graph.executor import partial_trace_of
from dendro_inspector.knowledge.evidence_hierarchy import (
    EvidenceTrust,
    observation_trust,
    project_observation,
    requires_attachment,
)
from dendro_inspector.knowledge.evidence_ledger import question_key
from dendro_inspector.observability.events import LEGACY_TRACE_SCHEMA_VERSION
from dendro_inspector.observability.evidence_history import EvidenceRevision
from dendro_inspector.providers.base import GRAPH_RETRY_INDEX, StructuredOutputError
from dendro_inspector.providers.fake import UnscriptedCallError
from dendro_inspector.schemas.evidence import (
    AttachmentStatus,
    EvidencePacket,
    Observation,
    PhotoStatus,
    SubjectKind,
    WoodSurface,
    requires_wood_surface,
)
from dendro_inspector.schemas.input import (
    AttestationSource,
    CaseInput,
    ImageRef,
    PartAttestation,
)
from dendro_inspector.schemas.investigation import EvidenceCheck, InvestigationRecord, StopReason

#: Subject-id words that name a kind. Checked in order; the first hit wins.
_KIND_WORDS: tuple[tuple[str, SubjectKind], ...] = (
    ("log", SubjectKind.LOG),
    ("split", SubjectKind.SPLIT_WOOD),
    ("wood", SubjectKind.WOOD_SURFACE),
    ("bark", SubjectKind.BARK_SURFACE),
    ("branch", SubjectKind.BRANCH),
    ("shoot", SubjectKind.BRANCH),
    ("twig", SubjectKind.BRANCH),
    ("cone", SubjectKind.DETACHED_PART),
    ("fruit", SubjectKind.DETACHED_PART),
    ("nut", SubjectKind.DETACHED_PART),
    ("leaf", SubjectKind.DETACHED_PART),
    ("tree", SubjectKind.STANDING_TREE),
    ("trunk", SubjectKind.STANDING_TREE),
    ("crown", SubjectKind.STANDING_TREE),
)

_OBSERVATION_FIELDS = (
    "observation_id",
    "subject_id",
    "feature",
    "value",
    "source",
    "image_id",
    "visibility",
    "reliability",
    "attachment",
    "wood_surface",
)

_NEUTRAL_REVIEWS = {
    "reviewer:botanical_reviewer": {"reviewer": "botanical", "status": "pass", "findings": []},
    "reviewer:confusion_reviewer": {"reviewer": "confusion", "status": "pass", "findings": []},
    "reviewer:confidence_reviewer": {"reviewer": "confidence", "status": "pass", "findings": []},
    "arbiter:arbiter": {"reviewer": "arbiter", "status": "pass", "findings": []},
}

#: The investigator's "nothing to check". A neutral replay measures the evidence it is given.
_NEUTRAL_INVESTIGATION: dict[str, dict[str, Any]] = {
    "primary:investigator": {"hypotheses": [], "checks": []}
}

#: Which fake-provider key answers for each recorded reviewer.
_REVIEW_KEYS = {
    "botanical": "reviewer:botanical_reviewer",
    "confusion": "reviewer:confusion_reviewer",
    "confidence": "reviewer:confidence_reviewer",
    "arbiter": "arbiter:arbiter",
}

#: How an investigation round ends when one of its calls left no response to record.
_RESPONSE_LOST = frozenset({StopReason.UNUSABLE_RESPONSE, StopReason.PROVIDER_FAILED})

#: How a replay answers for the reviewers; see the module docstring.
ReviewReplay = Literal["neutral", "recorded"]

#: Whose escalation and graph settings a replay runs under; see the module docstring.
ReplaySettings = Literal["configured", "recorded"]

#: Recorded settings a replay never takes over: the shadow assessment is an extra model
#: call that decides nothing, and a wall-clock limit means nothing to a scripted run. What
#: the limit did to the route is kept: see :func:`config_as_recorded`.
_NOT_REPLAYED_SETTINGS: dict[str, object] = {"vision_shadow": False, "deadline_seconds": None}

#: Settings that cannot change which calls a scripted run makes, so a difference in one
#: is never offered as the reason a recorded route was not followed. A deadline is, in a
#: replay with a shadow investigation: that is the one stage it leaves out.
_NOT_ROUTE_SETTINGS = frozenset(
    {
        "image_max_edge_px",
        "vision_shadow_max_images",
        "vision_shadow_max_bytes",
        "vision_shadow_timeout_seconds",
        *_NOT_REPLAYED_SETTINGS,
    }
)

#: Marks something a replay had to do without because the trace predates its recording.
MISSING_FROM_LEGACY_TRACE = "missing_from_legacy_trace"


class ReplayUnavailableError(ValueError):
    """The trace lacks what the requested replay needs, and nothing may stand in for it."""


@contextmanager
def reading_trace() -> Iterator[None]:
    """Refuse a stored record that does not have the shape the code inside reads.

    Much of a trace is read by key before any contract has checked it, so a damaged row
    surfaces as a missing key, a wrong type or a number that is none. Only decoding belongs in
    here: around anything else this would report a bug as a damaged record.
    """
    try:
        yield
    except ReplayUnavailableError:
        raise
    except ValidationError as exc:
        first = exc.errors()[0]
        field = ".".join(str(part) for part in first["loc"])
        reason = f"{field}: {first['msg']}" if field else first["msg"]
        raise ReplayUnavailableError(f"evidence: invalid {exc.title} ({reason})") from exc
    except (AttributeError, LookupError, OverflowError, TypeError, ValueError) as exc:
        msg = f"trace: damaged or unknown shape ({type(exc).__name__}: {exc})"
        raise ReplayUnavailableError(msg) from exc


def _recorded_settings(trace: Mapping[str, Any]) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    """The escalation and graph settings a trace recorded, or two empty mappings."""
    recorded = (trace.get("runtime_identity") or {}).get("config") or {}
    escalation, graph = recorded.get("escalation"), recorded.get("graph")
    if not isinstance(escalation, Mapping) or not isinstance(graph, Mapping):
        return {}, {}
    return escalation, graph


def config_as_recorded(
    trace: Mapping[str, Any],
    config: AppConfig,
    graph_overrides: Mapping[str, object] | None = None,
) -> AppConfig:
    """``config`` with the escalation and graph settings the run recorded.

    ``graph_overrides`` are the caller's explicit choices for this replay (the policy
    under test) and win over the recorded value. Providers, prompts and knowledge stay the
    caller's: a replay scripts its own provider and reads today's cards.

    A shadow investigation the recorded deadline left out is switched off: the replay has no
    deadline that would leave it out again. One with a plan, in a trace from before a
    deadline did that, is replayed.
    """
    escalation, graph = _recorded_settings(trace)
    if not escalation or not graph:
        raise ReplayUnavailableError(
            "settings: the trace records no run settings (trace schema 5 or later does)"
        )
    try:
        recorded_graph = GraphConfig.model_validate(dict(graph))
        recorded_escalation = EscalationPolicy.model_validate(dict(escalation))
    except ValidationError as exc:
        fields = ", ".join(sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()}))
        raise ReplayUnavailableError(
            f"settings: the recorded settings do not fit this version ({fields})"
        ) from exc
    replayed = dict(_NOT_REPLAYED_SETTINGS)
    if (
        recorded_graph.investigation is InvestigationMode.SHADOW
        and recorded_graph.deadline_seconds is not None
        and all(record.plan is None for record in investigations_from_trace(trace))
    ):
        replayed["investigation"] = InvestigationMode.OFF
    return config.model_copy(
        update={
            "escalation": recorded_escalation,
            "graph": recorded_graph.model_copy(update={**replayed, **dict(graph_overrides or {})}),
        }
    )


def _settings_hint(trace: Mapping[str, Any], config: AppConfig) -> str:
    """Why a recorded route may not be this replay's: the settings that differ, if any."""
    escalation, graph = _recorded_settings(trace)
    current = {
        "escalation": config.escalation.model_dump(mode="json"),
        "graph": config.graph.model_dump(mode="json"),
    }
    not_route_settings = _NOT_ROUTE_SETTINGS
    if config.graph.investigation is InvestigationMode.SHADOW:
        not_route_settings -= {"deadline_seconds"}
    differing = [
        f"{group}.{name}"
        for group, recorded in (("escalation", escalation), ("graph", graph))
        for name, value in sorted(recorded.items())
        if name not in not_route_settings
        and name in current[group]
        and current[group][name] != value
    ]
    if not differing:
        return ""
    shown = ", ".join(differing[:4]) + (", ..." if len(differing) > 4 else "")
    return (
        f"; the run recorded other settings than this replay uses ({shown}): "
        "replay with the recorded settings to follow its route"
    )


@dataclass(frozen=True, slots=True)
class StoredRecord:
    """One stored run, reduced to what a replay and an audit need."""

    case_id: str
    source: str
    trace: Mapping[str, Any]
    decisions: tuple[Mapping[str, Any], ...]
    field_context: bool


def load_record(path: Path) -> StoredRecord | None:
    """Read a ``*.full.json`` case record, or ``None`` when it carries no trace."""
    return record_from_payload(json.loads(path.read_text(encoding="utf-8")), path)


@reading_trace()
def record_from_payload(payload: Any, path: Path) -> StoredRecord | None:
    """Shared decoder for callers that also need metadata from the surrounding record."""
    result = payload.get("result") if isinstance(payload, dict) else None
    trace = result.get("trace") if isinstance(result, dict) else None
    if not isinstance(result, dict) or not isinstance(trace, dict):
        return None
    if "evidence_observations" not in trace:
        return None
    response = result.get("response") or {}
    upload = payload.get("upload") or {}
    decisions = tuple(response.get("decisions") or ())
    if not all(
        isinstance(row, dict) and isinstance(row.get("selected_taxon"), str | None)
        for row in decisions
    ):
        raise ReplayUnavailableError(f"response: invalid decisions in {path}")
    return StoredRecord(
        case_id=str(payload.get("case_id") or trace.get("case_id") or path.stem),
        source=str(path),
        trace=trace,
        decisions=decisions,
        field_context=bool(upload.get("field_context")),
    )


def subject_kind(subject_id: str) -> SubjectKind:
    """The kind a subject id's wording names, or ``unknown``."""
    lowered = subject_id.lower()
    for word, kind in _KIND_WORDS:
        if word in lowered:
            return kind
    return SubjectKind.UNKNOWN


def _observations(trace: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for stored in trace.get("evidence_observations") or ():
        row = {key: stored.get(key) for key in _OBSERVATION_FIELDS}
        if requires_wood_surface(str(row["feature"])) and row["wood_surface"] is None:
            # Legacy records lack this field. Match Observation's conservative fallback
            # explicitly, since the fake extractor validates GeneratedObservation.
            row["wood_surface"] = WoodSurface.UNKNOWN.value
        if row.get("attachment") == AttachmentStatus.USER_ATTESTED.value:
            # Only code sets this, after extraction, and only from an explicit statement.
            # The model-side status it replaced was not recorded.
            row["attachment"] = AttachmentStatus.UNKNOWN.value
        rows.append({key: value for key, value in row.items() if value is not None})
    return rows


def trace_schema_version(trace: Mapping[str, Any]) -> int:
    """The trace's own shape version; traces written before the field existed are 1."""
    return int(trace.get("trace_schema_version") or LEGACY_TRACE_SCHEMA_VERSION)


def _subjects(
    observations: Sequence[Mapping[str, Any]], trace: Mapping[str, Any] | None = None
) -> list[dict[str, Any]]:
    """The packet's subjects: as recorded where the trace has them, else rebuilt.

    Recorded subjects include the ones nothing was observed on, each of which still gets a
    verdict of its own. Rebuilding from observations cannot see those, and has to guess
    every kind from the wording of its id.
    """
    recorded = ((trace or {}).get("evidence_context") or {}).get("subjects")
    if recorded:
        return [
            {
                "subject_id": subject["subject_id"],
                "kind": subject["kind"],
                "image_ids": list(subject.get("image_ids") or ()),
            }
            for subject in recorded
        ]
    images: dict[str, list[str]] = {}
    for observation in observations:
        bucket = images.setdefault(str(observation["subject_id"]), [])
        image = observation.get("image_id")
        if image and image not in bucket:
            bucket.append(str(image))
    return [
        {"subject_id": subject, "kind": subject_kind(subject).value, "image_ids": image_ids}
        for subject, image_ids in images.items()
    ]


def _packet_payload(trace: Mapping[str, Any]) -> dict[str, Any]:
    """The recorded packet as the extractor would return it, with what the trace kept."""
    observations = _observations(trace)
    payload: dict[str, Any] = {
        "subjects": _subjects(observations, trace),
        "observations": observations,
    }
    context = trace.get("evidence_context")
    if context:
        payload.update(
            inferences=[dict(inference) for inference in context.get("inferences") or ()],
            absent_features=list(context.get("absent_features") or ()),
            context_limitations=list(context.get("context_limitations") or ()),
            image_limitations=[
                {key: value for key, value in limitation.items() if value is not None}
                for limitation in context.get("image_limitations") or ()
            ],
            possible_multiple_taxa=bool(context.get("possible_multiple_taxa")),
            instruction_like_content_detected=bool(
                context.get("instruction_like_content_detected")
            ),
        )
    return payload


def evidence_history_from_trace(trace: Mapping[str, Any]) -> tuple[EvidenceRevision, ...]:
    """Read ordered artifacts and verify content hashes before trusting their contents."""
    history = tuple(
        EvidenceRevision.model_validate(row) for row in trace.get("evidence_history") or ()
    )
    if any(item.revision != index for index, item in enumerate(history, start=1)):
        raise ReplayUnavailableError("evidence_history: revisions must be contiguous and ordered")
    return history


def investigations_from_trace(trace: Mapping[str, Any]) -> tuple[InvestigationRecord, ...]:
    """The investigation rounds a trace recorded. Empty before trace schema 7."""
    return tuple(
        InvestigationRecord.model_validate(row) for row in trace.get("investigations") or ()
    )


def _only_added_readings(before: EvidencePacket, after: EvidencePacket) -> bool:
    """A look may append readings and remove their features from the absent list."""
    added = after.observations[len(before.observations) :]
    if not added:
        return False
    read = {observation.feature for observation in added}
    return after == before.model_copy(
        update={
            "observations": (*before.observations, *added),
            "absent_features": tuple(f for f in before.absent_features if f not in read),
        }
    )


def _same_witness(
    check: EvidenceCheck, reading: Observation, history: Sequence[EvidenceRevision]
) -> bool:
    """Whether the check was a second look at this reading, at the end of the given history.

    Of its own subject a check names the reading. Another subject's it reaches only through
    the uploader's statement, and code picks it.
    """
    if check.subject_id == reading.subject_id:
        return check.rechecks == reading.observation_id
    if not requires_attachment(check.feature):
        return False
    from dendro_inspector.nodes.field_attestation import attested_parts

    # Statements belong to the extraction and carry through all the looks that follow.
    outcomes = next(
        (row.attestations for row in reversed(history) if row.origin == "extraction"), ()
    )
    covered = attested_parts(outcomes, history[-1].effective)
    tree = covered.get((check.subject_id, check.image_id))
    return tree is not None and tree == covered.get((reading.subject_id, check.image_id))


def _lowered(before: EvidencePacket, after: EvidencePacket) -> set[str]:
    """The readings that counted in a packet and are not in the next one as they were."""
    left = {observation.observation_id: observation for observation in after.observations}
    return {
        observation.observation_id
        for observation in before.observations
        if left.get(observation.observation_id) != observation
        and observation_trust(observation) is not EvidenceTrust.CONTEXT_ONLY
    }


def _investigation_gap(
    trace: Mapping[str, Any], history: Sequence[EvidenceRevision], reviews: ReviewReplay | None
) -> str | None:
    """A changed packet needs the round that changed it, including any objections."""
    rounds = investigations_from_trace(trace)
    merged = [row for row in history if row.origin == "investigation"]
    objecting = [
        record
        for record in rounds
        if record.applied and any(entry.still_objects for entry in record.ledger)
    ]
    # A packet audit can count observations and looks from a history without its rounds. It
    # needs their bindings where one objects, and where a trusted reading was lowered.
    lowered = any(
        _lowered(before.effective, after.effective)
        for before, after in pairwise(history)
        if after.origin == "investigation"
    )
    if reviews is None and not objecting and not lowered:
        return None
    if any(not record.changed_evidence for record in objecting):
        return "objections: unchanged round cannot lower a reading"
    changes = [record for record in rounds if record.changed_evidence]
    if len(changes) != len(merged):
        if (
            reviews == "neutral"
            and not rounds
            and all(
                1 < row.revision <= len(history)
                and _only_added_readings(history[row.revision - 2].effective, row.effective)
                for row in merged
            )
        ):
            return None
        return "investigations: rounds do not match the recorded evidence revisions"
    for record, revision in zip(changes, merged, strict=True):
        prior = record.evidence_revision
        if prior is None or not 1 <= prior < len(history) or prior != revision.revision - 1:
            return f"investigations: round {record.round_index} cites the wrong evidence revision"
        readings = {o.observation_id: o for o in history[prior - 1].effective.observations}
        accepted = {check.check_id: check for check in record.accepted}
        for entry in record.ledger:
            if not entry.still_objects:
                continue
            check = accepted.get(entry.check_id)
            if (
                check is None
                or check.subject_id != entry.subject_id
                or check.image_id != entry.image_id
                or check.feature != entry.feature
            ):
                return f"objections: no matching accepted check in round {record.round_index}"
            reading = readings.get(entry.rechecked_id or "")
            if (
                reading is None
                or reading.image_id != entry.image_id
                or reading.feature != entry.feature
                or reading.value != entry.earlier_value
                or not _same_witness(check, reading, history[:prior])
            ):
                return f"objections: no matching original reading in round {record.round_index}"
        held = {entry.rechecked_id for entry in record.ledger if entry.still_objects}
        if held != _lowered(history[prior - 1].effective, revision.effective):
            return (
                f"objections: round {record.round_index} lowered other readings than its "
                "ledger accounts for"
            )
    return None


def objections_from_trace(trace: Mapping[str, Any]) -> tuple[Observation, ...]:
    """Trusted readings an investigation lowered, as they stood before the look that did it."""
    history = {row.revision: row.effective for row in evidence_history_from_trace(trace)}
    first: dict[str, Observation] = {}
    for record in investigations_from_trace(trace):
        packet = history.get(record.evidence_revision or 0)
        if not record.applied or packet is None:
            continue
        lowered = {entry.rechecked_id for entry in record.ledger if entry.still_objects}
        for observation in packet.observations:
            if observation.observation_id in lowered:
                first.setdefault(observation.observation_id, observation)
    return tuple(first.values())


def packet_from_trace(trace: Mapping[str, Any]) -> EvidencePacket:
    """The recorded evidence as a packet. Inferences only where the trace recorded them.

    Whoever admits candidates on it is held to the same objections the run was.
    """
    history = evidence_history_from_trace(trace)
    if gap := _investigation_gap(trace, history, None):
        raise ReplayUnavailableError(gap)
    if history:
        return history[-1].effective.with_objections(objections_from_trace(trace))
    return EvidencePacket.model_validate(_packet_payload(trace))


def _original_score(taxon: str, admitted_score: str, demoted: Sequence[str]) -> str:
    for entry in demoted:
        name, _, change = str(entry).partition(":")
        if name == taxon and "->" in change:
            return change.split("->", 1)[0]
    return admitted_score


def proposals_from_trace(trace: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The generator's proposals, rebuilt from admitted and dropped support."""
    history = evidence_history_from_trace(trace)
    if history:
        proposal = history[-1].candidate_proposal
        if proposal is not None:
            return [group.model_dump(mode="json") for group in proposal.sets]
    sets = []
    for validation in trace.get("candidate_validations") or ():
        admitted = {item["taxon"]: item for item in validation.get("admitted") or ()}
        dropped: dict[str, list[str]] = {}
        for detail in validation.get("dropped_support") or ():
            dropped.setdefault(detail["taxon"], []).append(detail["evidence_id"])
        candidates: list[dict[str, Any]] = []
        for taxon in validation.get("proposed_taxa") or ():
            item = admitted.get(taxon)
            support = [*(item or {}).get("supporting_evidence_ids", ()), *dropped.get(taxon, ())]
            candidates.append(
                {
                    "taxon": taxon,
                    "resolution": item["resolution"]
                    if item
                    else ("species" if "_" in taxon else "genus"),
                    "supporting_evidence_ids": list(dict.fromkeys(support)),
                    "contradicting_evidence_ids": list(
                        (item or {}).get("contradicting_evidence_ids", ())
                    ),
                    "missing_decisive_features": [],
                    "score": _original_score(
                        taxon,
                        item["score"] if item else "weak",
                        validation.get("demoted_scores") or (),
                    ),
                    "rank": len(candidates) + 1,
                }
            )
        if candidates:
            sets.append({"subject_id": validation["subject_id"], "candidates": candidates})
    return sets


def _review_response(reviewer: Mapping[str, Any]) -> dict[str, Any]:
    """One recorded review as the reviewer model returned it.

    Only the model's own findings go back in. The code-raised ones were merged into the
    review after the call, and the replayed node raises them again from the same evidence;
    scripting them as model output would file them twice, once under the wrong origin. A
    finding returns with the subject the reviewer named, since adjudication resolves scope
    itself. The recorded status is the one after that merge, which a second merge leaves as
    it is.
    """
    response: dict[str, Any] = {
        "reviewer": reviewer["reviewer"],
        "status": reviewer["status"],
        "findings": [
            {
                key: value
                for key, value in {
                    "finding_id": finding["finding_id"],
                    "category": finding["category"],
                    "severity": finding["severity"],
                    "summary": finding["summary"],
                    "evidence_ids": list(finding.get("evidence_ids") or ()),
                    "subject_id": finding.get("raised_subject_id"),
                    "proposed_taxon": finding.get("proposed_taxon"),
                    "required_action": finding["required_action"],
                    "impact": finding["impact"],
                }.items()
                if value is not None
            }
            for finding in reviewer.get("findings") or ()
            if finding.get("origin") == "model"
        ],
        "recommended_candidates": [
            {
                "taxon": candidate["taxon"],
                "resolution": candidate["resolution"],
                "supporting_evidence_ids": list(candidate.get("supporting_evidence_ids") or ()),
                "contradicting_evidence_ids": list(
                    candidate.get("contradicting_evidence_ids") or ()
                ),
                "missing_decisive_features": list(candidate.get("missing_decisive_features") or ()),
                "score": candidate["score"],
                "rank": candidate["rank"],
            }
            for candidate in reviewer.get("recommended_candidates") or ()
        ],
    }
    for key in ("recommended_resolution", "recommended_confidence", "subject_id"):
        if reviewer.get(key) is not None:
            response[key] = reviewer[key]
    return response


def _replayed_rounds(trace: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    """The rounds a replay scripts: the last internal one, then the arbiter's."""
    rounds = tuple(trace.get("review_rounds") or ())
    internal = [item for item in rounds if item.get("stage") == "internal"]
    arbiter = [item for item in rounds if item.get("stage") == "arbiter"]
    last = max(internal, key=lambda item: int(item.get("round") or 0), default=None)
    return tuple(item for item in (last, arbiter[-1] if arbiter else None) if item is not None)


def reviews_from_trace(trace: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Fake-provider responses for the reviewers, from the reviews the trace recorded.

    A reviewer the run never called keeps its neutral pass: a replay that reaches it under a
    different policy has nothing recorded to give it, and :func:`replay_gaps` says which.
    """
    if trace_schema_version(trace) <= LEGACY_TRACE_SCHEMA_VERSION:
        msg = f"review_rounds: {MISSING_FROM_LEGACY_TRACE}"
        raise ReplayUnavailableError(msg)
    responses: dict[str, dict[str, Any]] = {
        key: dict(response) for key, response in _NEUTRAL_REVIEWS.items()
    }
    for recorded in _replayed_rounds(trace):
        for reviewer in recorded.get("reviewers") or ():
            key = _REVIEW_KEYS.get(str(reviewer.get("reviewer")))
            if key is not None and _model_called(reviewer):
                responses[key] = _review_response(reviewer)
    return responses


def _model_called(reviewer: Mapping[str, Any]) -> bool:
    """Whether a recorded review is a model's answer. Absent in older traces, where it is.

    A review plan can leave a reviewer's model uncalled; its record then holds what its code
    raised and nothing a model said. Scripting that as the model's response would invent a
    pass nobody gave.
    """
    return bool(reviewer.get("model_called", True))


def _response_sequences(
    trace: Mapping[str, Any], history: tuple[EvidenceRevision, ...]
) -> dict[str, list[dict[str, Any]]]:
    """Bind every recorded model response to the graph pass that produced it.

    Empty sequences deliberately reject reviewers or candidate calls the recording never
    reached. They must not acquire neutral stand-ins when a policy change alters routing.
    """
    sequences: dict[str, list[dict[str, Any]]] = {
        key: []
        for key in (
            "primary:evidence_extractor",
            "primary:candidate_generator",
            "primary:investigator",
            "primary:evidence_probe",
            *_REVIEW_KEYS.values(),
        )
    }
    extractions = 0
    for revision in history:
        metadata = {GRAPH_RETRY_INDEX: revision.retry_index}
        if revision.origin == "extraction":
            if revision.retry_index != extractions:
                raise ReplayUnavailableError(
                    "evidence_history: graph retry indices must start at zero"
                )
            if revision.raw is None:
                raise ReplayUnavailableError(
                    f"raw_evidence: revision {revision.revision} was not recorded"
                )
            extractions += 1
            sequences["primary:evidence_extractor"].append(
                {"response": revision.raw.model_dump(mode="json"), "metadata": metadata}
            )
        if revision.candidate_proposal is not None:
            sequences["primary:candidate_generator"].append(
                {
                    "response": revision.candidate_proposal.model_dump(mode="json"),
                    "metadata": metadata,
                }
            )

    for record in investigations_from_trace(trace):
        if record.applied and record.stop_reason in _RESPONSE_LOST:
            # Left out, the next round's response would be read as this one's. No round follows
            # one that was only recorded: there the replay loses the call again.
            raise ReplayUnavailableError(
                f"investigation: round {record.round_index} ended in {record.stop_reason} "
                "and its response was not recorded"
            )
        # The plan as returned, refused checks included: code refuses them again.
        if record.plan is not None:
            sequences["primary:investigator"].append(
                {"response": record.plan.model_dump(mode="json")}
            )
        if record.report is not None:
            sequences["primary:evidence_probe"].append(
                {"response": record.report.model_dump(mode="json")}
            )

    seen: set[tuple[int, int, str]] = set()
    previous = 0
    for recorded in trace.get("review_rounds") or ():
        revision_id = recorded.get("evidence_revision")
        if not isinstance(revision_id, int) or not 1 <= revision_id <= len(history):
            raise ReplayUnavailableError("review_rounds: missing or unknown evidence revision")
        if revision_id < previous:
            raise ReplayUnavailableError("review_rounds: evidence revisions are out of order")
        previous = revision_id
        revision = history[revision_id - 1]
        if revision.candidate_proposal is None:
            raise ReplayUnavailableError(
                f"candidate_proposal: revision {revision_id} was not recorded"
            )
        retry_index = revision.retry_index
        if trace.get("investigations"):
            # A pass may produce several revisions or keep the last one unchanged.
            # Review sees the latest packet available at the end of that pass.
            retry_index = (
                int(recorded.get("round") or 1) - 1
                if recorded.get("stage") == "internal"
                else int(trace.get("retries") or 0)
            )
            latest = next(
                (row.revision for row in reversed(history) if row.retry_index <= retry_index),
                None,
            )
            if revision_id != latest:
                raise ReplayUnavailableError(
                    f"review_rounds: revision {revision_id} was not current at retry {retry_index}"
                )
        for reviewer in recorded.get("reviewers") or ():
            name = str(reviewer.get("reviewer"))
            key = _REVIEW_KEYS.get(name)
            if key is None or (revision_id, retry_index, key) in seen:
                raise ReplayUnavailableError("review_rounds: unknown or repeated reviewer")
            stage = "arbiter" if name == "arbiter" else "internal"
            if recorded.get("stage") != stage:
                raise ReplayUnavailableError("review_rounds: reviewer is bound to the wrong stage")
            if reviewer.get("findings_omitted"):
                raise ReplayUnavailableError(
                    f"review:{name}: revision {revision_id} has omitted findings"
                )
            seen.add((revision_id, retry_index, key))
            if not _model_called(reviewer):
                # Nothing was returned, so nothing is scripted: a replay that reaches this
                # reviewer finds no response and reports that it cannot follow this route.
                continue
            sequences[key].append(
                {
                    "response": _review_response(reviewer),
                    "metadata": {GRAPH_RETRY_INDEX: retry_index},
                }
            )
    return sequences


def _require_recorded_checks(
    trace: Mapping[str, Any], replayed: Sequence[InvestigationRecord], hint: str
) -> None:
    """Refuse a replay that asked for other looks than the run made.

    Checks are numbered in the order they are accepted, and a recorded reading knows its check
    by that number alone. Where today's code accepts one more or one fewer, a reading would
    answer a question it was not asked. The wording of a region may differ: it does not say
    which question was asked. The candidates and reviews that followed a round saw the
    readings it added and cite them by id, so today's code has to add the same ones under the
    same ids. Nothing follows a round that was only recorded.
    """

    def looks(record: InvestigationRecord) -> tuple[object, ...]:
        return tuple((check.check_id, question_key(check)) for check in record.accepted)

    def ids(record: InvestigationRecord) -> dict[str, str]:
        return {row.check_id: row.observation_id for row in record.ledger if row.observation_id}

    for recorded, now in zip(investigations_from_trace(trace), replayed, strict=False):
        if looks(recorded) != looks(now):
            raise ReplayUnavailableError(
                f"investigation: round {recorded.round_index} accepts other checks than the "
                f"recorded readings answer{hint}"
            )
        if recorded.applied and ids(recorded) != ids(now):
            raise ReplayUnavailableError(
                f"investigation: round {recorded.round_index} adds other readings, or under "
                "other ids, than the recorded candidates and reviews were given"
            )


def _credited_without_statement(
    trace: Mapping[str, Any], history: Sequence[EvidenceRevision]
) -> bool:
    """Whether the run credited a reading that no recorded statement accounts for."""
    if any(revision.attestations for revision in history):
        return False
    return any(
        row.get("attachment") == AttachmentStatus.USER_ATTESTED.value
        for row in trace.get("evidence_observations") or ()
    )


def _merged_by_investigation(history: Sequence[EvidenceRevision]) -> bool:
    """Whether code merged looks into the final evidence, so that no extraction returned it."""
    return bool(history) and history[-1].origin == "investigation"


def _lost_to_a_neutral_replay(
    trace: Mapping[str, Any], history: Sequence[EvidenceRevision]
) -> tuple[str, ...]:
    """What the final evidence holds that a scripted extraction cannot carry.

    Without the objections a replay could name a tree the run had ruled out. Without the
    credited part it could lose a name the run had earned.
    """
    lost = []
    if objections_from_trace(trace):
        lost.append("objections: neutral replay cannot carry what a lowered reading rules out")
    # A raw packet is credited again from the recorded statements. Merged evidence has none.
    if _merged_by_investigation(history) and any(
        observation.attachment is AttachmentStatus.USER_ATTESTED
        for observation in history[-1].effective.observations
    ):
        lost.append(
            "field_attestation: neutral replay cannot carry a part credited on the uploader's word"
        )
    return tuple(lost)


def _recorded_attestations(history: Sequence[EvidenceRevision]) -> tuple[PartAttestation, ...]:
    """The uploader's statements, rebuilt from the outcomes the run recorded.

    Every extraction of a run receives the same statements, so the first revision that
    recorded any is the whole set. The author's own words are not in the trace.
    """
    for revision in history:
        if revision.attestations:
            return tuple(
                PartAttestation(
                    attestation_id=outcome.attestation_id,
                    part_image_ids=outcome.part_image_ids,
                    tree_image_ids=outcome.tree_image_ids,
                    source=AttestationSource(outcome.source),
                )
                for outcome in revision.attestations
            )
    return ()


def replay_gaps(trace: Mapping[str, Any], reviews: ReviewReplay = "neutral") -> tuple[str, ...]:
    """What this replay reconstructs or omits, as ``what: why`` entries. Empty when nothing."""
    gaps: list[str] = []
    history = evidence_history_from_trace(trace)
    if history:
        gaps.append("case_inputs: original user context and image files are not recorded")
        if history[-1].raw is None and reviews != "recorded":
            gaps.append("raw_evidence: not recorded; reconstructed from the final ledger")
    if gap := _investigation_gap(trace, history, reviews):
        gaps.append(gap)
    if _credited_without_statement(trace, history):
        gaps.append(
            "field_attestation: readings credited by the earlier field-context rule "
            "replay uncredited"
        )
    legacy = trace_schema_version(trace) <= LEGACY_TRACE_SCHEMA_VERSION
    if legacy:
        gaps.extend(
            f"{what}: {MISSING_FROM_LEGACY_TRACE}"
            for what in ("subject_kinds", "inferences", "packet_flags", "plan")
        )
    if reviews != "recorded":
        if len(history) > 1:
            gaps.append("evidence_history: neutral replay uses only the final extraction")
        gaps.extend(_lost_to_a_neutral_replay(trace, history))
        return tuple(gaps)
    if legacy:
        gaps.append(f"review_rounds: {MISSING_FROM_LEGACY_TRACE}")
        return tuple(gaps)
    if history:
        try:
            _response_sequences(trace, history)
        except ReplayUnavailableError as exc:
            gaps.append(str(exc))
        if any(
            call.get("validation_failures")
            for event in trace.get("events") or ()
            for call in event.get("provider_calls") or ()
        ):
            gaps.append("provider_repairs: unsuccessful responses were not recorded")
        return tuple(gaps)
    rounds = tuple(trace.get("review_rounds") or ())
    replayed = _replayed_rounds(trace)
    internal_rounds = sum(1 for item in rounds if item.get("stage") == "internal")
    if internal_rounds > 1:
        gaps.append(f"review_rounds: only the last of {internal_rounds} internal rounds replays")
    called = {
        str(r.get("reviewer"))
        for item in replayed
        for r in item.get("reviewers") or ()
        if _model_called(r)
    }
    gaps.extend(
        f"review:{reviewer}: not called in the recorded run; neutral if this replay calls it"
        for reviewer in _REVIEW_KEYS
        if rounds and reviewer not in called
    )
    gaps.extend(
        f"review:{reviewer.get('reviewer')}: {reviewer['findings_omitted']} findings omitted"
        for item in replayed
        for reviewer in item.get("reviewers") or ()
        if reviewer.get("findings_omitted")
    )
    return tuple(gaps)


def fixture_from_trace(
    trace: Mapping[str, Any], *, reviews: ReviewReplay = "neutral"
) -> dict[str, Any]:
    """A fake-provider scenario that replays this trace; see the module docstring."""
    packet = _packet_payload(trace)
    history = evidence_history_from_trace(trace)
    if gap := _investigation_gap(trace, history, reviews):
        raise ReplayUnavailableError(gap)
    if reviews != "recorded" and (lost := _lost_to_a_neutral_replay(trace, history)):
        raise ReplayUnavailableError(
            "; ".join((*lost, "replay with the recorded reviews and settings"))
        )
    if history:
        raw = history[-1].raw
        if raw is not None:
            packet = raw.model_dump(mode="json")
    plan = trace.get("plan") or {}
    fixture: dict[str, Any] = {
        "scenario": "trace-replay",
        "description": f"Recorded evidence and proposals, replayed with {reviews} reviewers.",
        "responses": {
            "primary:planner": {
                "target_features": list(plan.get("target_features") or ()),
                "expect_multiple_subjects": bool(
                    plan.get(
                        "expect_multiple_subjects",
                        len({o["subject_id"] for o in packet["observations"]}) > 1,
                    )
                ),
                "bark_only_input": bool(plan.get("bark_only_input", False)),
                "split_firewood_input": bool(plan.get("split_firewood_input", False)),
                "notes": [],
            },
            "primary:evidence_extractor": packet,
            "primary:candidate_generator": {"sets": proposals_from_trace(trace)},
            **_NEUTRAL_INVESTIGATION,
            **(reviews_from_trace(trace) if reviews == "recorded" else _NEUTRAL_REVIEWS),
        },
    }
    if reviews == "recorded" and history:
        fixture["response_sequences"] = _response_sequences(trace, history)
        # Keep only the one-time planner response. Every other call must consume history.
        fixture["responses"] = {"primary:planner": fixture["responses"]["primary:planner"]}
    return fixture


def replay_fidelity(record: StoredRecord) -> tuple[str, ...]:
    """Observations whose rebuilt trust or tier differs from what the live run recorded."""
    packet = packet_from_trace(record.trace)
    stored = {row["observation_id"]: row for row in record.trace["evidence_observations"]}
    mismatches = []
    for observation in packet.observations:
        projection = project_observation(observation)
        row = stored.get(observation.observation_id)
        if (
            row is None
            or projection.trust.name.lower() != row.get("trust")
            or int(projection.tier) != row.get("tier")
        ):
            mismatches.append(observation.observation_id)
    return tuple(mismatches)


def _case_input(record: StoredRecord, reviews: ReviewReplay = "neutral") -> CaseInput:
    context = record.trace.get("evidence_context") or {}
    referenced = {
        str(row["image_id"]) for row in record.trace["evidence_observations"] if row.get("image_id")
    }
    # A subject or a limitation may name a photograph nothing was observed on, and the
    # extractor refuses a packet that references an image the case does not hold.
    referenced.update(
        str(image_id)
        for subject in context.get("subjects") or ()
        for image_id in subject.get("image_ids") or ()
    )
    referenced.update(
        str(limitation["image_id"]) for limitation in context.get("image_limitations") or ()
    )
    history = evidence_history_from_trace(record.trace)
    for revision in history:
        raw = revision.raw
        if raw is not None:
            referenced.update(o.image_id for o in raw.observations if o.image_id is not None)
            referenced.update(image for subject in raw.subjects for image in subject.image_ids)
            referenced.update(limitation.image_id for limitation in raw.image_limitations)
        if revision.photo_coverage is not None:
            # Every photograph the extraction was given, so a missing one stays missing.
            referenced.update(
                photo.image_id
                for photo in revision.photo_coverage.photos
                if photo.status is not PhotoStatus.UNAVAILABLE
            )
    attestations = _recorded_attestations(history)
    for attestation in attestations:
        referenced.update(attestation.part_image_ids)
        referenced.update(attestation.tree_image_ids)
    if reviews != "recorded" and _merged_by_investigation(history):
        # The looks were merged after the statements had been applied. Applied again, a
        # statement would credit a look the run did not.
        attestations = ()
    images = sorted(referenced) or ["img-1"]
    return CaseInput(
        case_id="trace-replay",
        images=tuple(ImageRef(image_id=image, path=Path(f"{image}.jpg")) for image in images),
        user_has_field_context=record.field_context,
        part_attestations=attestations,
    )


async def replay(
    record: StoredRecord,
    *,
    config: AppConfig,
    root: Path,
    reviews: ReviewReplay = "neutral",
    settings: ReplaySettings = "configured",
    graph_overrides: Mapping[str, object] | None = None,
) -> Any:
    """Run the graph on the recorded evidence; returns the final graph state.

    ``settings`` chooses whose escalation and graph settings the replay runs under:
    ``config`` as given, or the run's own from its trace with ``graph_overrides`` applied
    on top. ``graph_overrides`` is read only in the second case; a caller replaying under
    its own settings has already put its overrides in ``config``.

    Raises :class:`ReplayUnavailableError` for legacy traces without recorded reviews,
    incomplete history, evidence a neutral replay cannot carry, a trace without the settings
    it was asked to replay under, a graph route that cannot consume the recorded responses,
    an investigation that accepts other checks than the recorded one or adds other readings,
    or a damaged record.
    """
    from dendro_inspector.runner import run_case

    with reading_trace():
        if settings == "recorded":
            config = config_as_recorded(record.trace, config, graph_overrides)
        hint = _settings_hint(record.trace, config) if settings == "configured" else ""
        fixture = fixture_from_trace(record.trace, reviews=reviews)
        case = _case_input(record, reviews)
    with tempfile.TemporaryDirectory() as directory:
        fixtures = Path(directory)
        (fixtures / "trace-replay.json").write_text(json.dumps(fixture), encoding="utf-8")
        fake = ProviderConfig(adapter=Adapter.FAKE, scenario="trace-replay")
        replay_config = config.model_copy(
            update={
                "providers": {Role.PRIMARY: fake, Role.REVIEWER: fake, Role.ARBITER: fake},
                "fixtures_root": fixtures,
            }
        )
        try:
            result = await run_case(case, config=replay_config, root=root)
        except StructuredOutputError as exc:
            # The record scripted every response, so the one that no contract accepts is its own.
            raise ReplayUnavailableError(f"recorded_response: {str(exc).splitlines()[0]}") from exc
        except UnscriptedCallError as exc:
            if "response_sequences" not in fixture:
                raise
            if (partial := partial_trace_of(exc)) is not None:
                _require_recorded_checks(record.trace, partial.investigations, hint)
            raise ReplayUnavailableError(f"replay_route: {exc}{hint}") from exc
    if "response_sequences" in fixture:
        _require_recorded_checks(record.trace, result.trace.investigations, hint)
        consumed = Counter(
            f"{call.role}:{call.node}"
            for event in result.trace.events
            for call in event.provider_calls
            if call.failure is None
        )
        # A review plan this replay applied may leave a recorded review unread. That is the
        # route under test, not a divergence; every other unread response still is one.
        skipped = Counter(
            _REVIEW_KEYS[reviewer.value]
            for plan in result.trace.routing_history
            if plan.applied
            for reviewer in plan.skipped_reviewers
        )
        for key, sequence in fixture["response_sequences"].items():
            if len(sequence) - consumed[key] > skipped[key]:
                raise ReplayUnavailableError(
                    f"replay_route: consumed {consumed[key]} of {len(sequence)} responses "
                    f"for {key}{hint}"
                )
    return result.state
