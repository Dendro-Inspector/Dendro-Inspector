"""The hybrid cascade, for evaluation only: Pl@ntNet first, the cards next, the graph last.

Three stages per unit, each tried only when the one before it named nothing:

* **Fast.** Pl@ntNet identifies every photograph on its own. The unit is named with the genus
  of the photograph Pl@ntNet scored highest, when that score reaches ``threshold``.
* **Verify.** The graph's first stages run exactly as in arm V
  (:mod:`dendro_inspector.evaluation.validated`): input guard, planner, evidence extractor,
  evidence quality, and nothing after them. The candidates are every genus Pl@ntNet listed on
  any photograph with a score of at least ``floor``. Each is checked against its cards on the
  recorded evidence with arm V's own card check (:func:`validated.check`). The unit is named
  only when exactly one candidate genus is confirmed on an organism with no card of that genus
  contradicted on it; with ``one_organism`` (the default), only when the evidence shows one
  organism. No model names the tree in this stage.
* **Deep.** The full graph runs as an unchanged inspection, on a fresh context, and its answer
  is the unit's answer. It does not reuse the Verify stage's extraction: an inspection would
  not, and the cost of Verify is then counted as what it is, an overhead on the units it
  could not name.

Every stage that ran is recorded: Pl@ntNet's raw replies per photograph (never the key), the
Verify trace and card checks, the Deep trace and response, tokens and wall time per stage. The
Fast and Verify decisions are taken from the recorded replies and evidence, so a stored record
replays to the same decisions offline (:func:`replay`); the Deep answer is the graph's own and
is read back, not recomputed.

Nothing here changes how an inspection runs. ``card_confirmed`` has arm V's meaning: recorded
observations match a feature the card calls strong. It is not a botanical identification.
"""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Protocol

from dendro_inspector.config import Role
from dendro_inspector.evaluation import model_alone, validated
from dendro_inspector.evaluation.coverage_report import _genus
from dendro_inspector.evaluation.label_scoring import (
    Grade,
    ReferenceLabel,
    SubjectAnswer,
    grade_record,
    parse_names,
)
from dendro_inspector.evaluation.trace_replay import packet_from_trace
from dendro_inspector.graph.executor import GraphRunResult, NodeContext, partial_trace_of, run_graph
from dendro_inspector.knowledge.loader import KnowledgeBase
from dendro_inspector.nodes import build_registry
from dendro_inspector.schemas.base import Contract
from dendro_inspector.schemas.evidence import EvidencePacket
from dendro_inspector.schemas.input import CaseInput

ARM = "hybrid"
#: Bumped whenever a rule in :func:`fast_decide` or :func:`verify_decide` changes.
RULES_VERSION = 1
FAST_THRESHOLD = 0.7
CANDIDATE_FLOOR = 0.0
CASE_SUBJECT = validated.CASE_SUBJECT
#: How the Fast stage prepares and sends a photograph; part of every run's identity.
PLANTNET_REQUEST = {
    "endpoint": "v2/identify/all",
    "organs": "auto",
    "nb_results": 5,
    "image_max_edge_px": 1600,
    "metadata": "stripped",
}


class Stage(StrEnum):
    FAST = "fast"
    VERIFY = "verify"
    DEEP = "deep"


ALL_STAGES: tuple[Stage, ...] = (Stage.FAST, Stage.VERIFY, Stage.DEEP)


class FastReason(StrEnum):
    AT_OR_ABOVE_THRESHOLD = "at_or_above_threshold"
    BELOW_THRESHOLD = "below_threshold"
    NO_GENUS = "no_genus"


class VerifyReason(StrEnum):
    CONFIRMED = "confirmed"
    NO_EVIDENCE = "no_evidence"
    EVIDENCE_INSUFFICIENT = "evidence_insufficient"
    NO_CANDIDATES = "no_candidates"
    NO_CARD = "no_card_for_any_candidate"
    SEVERAL_ORGANISMS = "several_organisms"
    NONE_CONFIRMED = "none_confirmed"
    SEVERAL_CONFIRMED = "several_confirmed"


class PlantNetGenus(Contract):
    genus: str
    score: float


class PlantNetPhoto(Contract):
    """Pl@ntNet's reply for one photograph, reduced to what the decisions read."""

    image_id: str
    http: int
    genera: tuple[PlantNetGenus, ...] = ()
    version: str | None = None


class FastDecision(Contract):
    answered: bool
    reason: FastReason
    genus: str | None = None
    score: float | None = None
    image_id: str | None = None
    threshold: float


class CandidateVerdict(Contract):
    genus: str
    verdict: Literal["confirmed", "contradicted", "unsupported", "no_card"]
    confirmed_on: tuple[str, ...] = ()
    evidence: tuple[validated.EvidenceRef, ...] = ()


class VerifyDecision(Contract):
    named: bool
    reason: VerifyReason
    genus: str | None = None
    subject_id: str | None = None
    candidates: tuple[CandidateVerdict, ...] = ()
    organisms: int = 0


def parse_plantnet(image_id: str, reply: Mapping[str, Any]) -> PlantNetPhoto:
    """A recorded reply (``{"http": status, "data": body}``) as the decisions read it.

    Genera come from ``otherResults.genus``, lower case, best first. Any status other than 200
    (404 is Pl@ntNet's "species not found") lists no genus.
    """
    http = int(reply.get("http") or 0)
    body = reply.get("data")
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    if http != 200:
        return PlantNetPhoto(image_id=image_id, http=http)
    rows = ((data.get("otherResults") or {}).get("genus")) or ()
    genera = []
    for row in rows:
        name = ((row.get("genus") or {}).get("scientificName") or "").strip().lower()
        if name:
            genera.append(PlantNetGenus(genus=name, score=float(row.get("score") or 0.0)))
    genera.sort(key=lambda g: -g.score)
    version = data.get("version")
    return PlantNetPhoto(
        image_id=image_id,
        http=http,
        genera=tuple(genera),
        version=str(version) if version else None,
    )


def fast_decide(photos: Sequence[PlantNetPhoto], threshold: float = FAST_THRESHOLD) -> FastDecision:
    """Name the unit with the best photograph's genus when its score reaches ``threshold``.

    The best photograph is the one whose top genus has the highest score; on a tie, the
    earlier photograph. Below the threshold that genus is kept on the decision, unanswered.
    """
    best: tuple[str, float, str] | None = None
    for photo in photos:
        if not photo.genera:
            continue
        top = photo.genera[0]
        if best is None or top.score > best[1]:
            best = (top.genus, top.score, photo.image_id)
    if best is None:
        return FastDecision(answered=False, reason=FastReason.NO_GENUS, threshold=threshold)
    genus, score, image_id = best
    answered = score >= threshold
    return FastDecision(
        answered=answered,
        reason=FastReason.AT_OR_ABOVE_THRESHOLD if answered else FastReason.BELOW_THRESHOLD,
        genus=genus,
        score=score,
        image_id=image_id,
        threshold=threshold,
    )


def candidates(photos: Sequence[PlantNetPhoto], floor: float = CANDIDATE_FLOOR) -> tuple[str, ...]:
    """Every genus listed on any photograph with a score >= ``floor``, best score first."""
    best: dict[str, float] = {}
    for photo in photos:
        for g in photo.genera:
            if g.score >= floor:
                best[g.genus] = max(best.get(g.genus, 0.0), g.score)
    return tuple(sorted(best, key=lambda name: (-best[name], name)))


def _verdict(
    knowledge: KnowledgeBase,
    packet: EvidencePacket,
    genus: str,
    groups: Mapping[str, Sequence[str]],
) -> CandidateVerdict:
    """One candidate against its cards, per organism, with arm V's rule: a card contradicted on
    any part of an organism confirms nothing there; another card of the genus still may."""
    checks = validated.check(knowledge, packet, genus)
    if not checks:
        return CandidateVerdict(genus=genus, verdict="no_card")
    confirmed_on: list[str] = []
    cited: dict[str, validated.EvidenceRef] = {}
    contradicted = False
    for root, members in groups.items():
        mine = [c for c in checks if c.subject_id in set(members)]
        bad = {c.card for c in mine if c.verdict is validated.Verdict.CONTRADICTED}
        contradicted = contradicted or bool(bad)
        refs = [
            ref
            for c in mine
            if c.verdict is validated.Verdict.CONFIRMED and c.card not in bad
            for ref in c.strong
        ]
        if refs:
            confirmed_on.append(root)
            for ref in refs:
                cited.setdefault(ref.observation_id, ref)
    if confirmed_on:
        return CandidateVerdict(
            genus=genus,
            verdict="confirmed",
            confirmed_on=tuple(confirmed_on),
            evidence=tuple(cited.values()),
        )
    return CandidateVerdict(genus=genus, verdict="contradicted" if contradicted else "unsupported")


def verify_decide(
    packet: EvidencePacket | None,
    candidate_genera: Sequence[str],
    knowledge: KnowledgeBase,
    *,
    evidence_sufficient: bool,
    one_organism: bool = True,
) -> VerifyDecision:
    """Name the unit when exactly one candidate genus is confirmed by its cards."""
    if packet is None or not packet.subjects:
        return VerifyDecision(named=False, reason=VerifyReason.NO_EVIDENCE)
    groups = validated.organisms(packet)
    if not evidence_sufficient:
        return VerifyDecision(
            named=False, reason=VerifyReason.EVIDENCE_INSUFFICIENT, organisms=len(groups)
        )
    if not candidate_genera:
        return VerifyDecision(named=False, reason=VerifyReason.NO_CANDIDATES, organisms=len(groups))
    verdicts = tuple(_verdict(knowledge, packet, g, groups) for g in candidate_genera)
    if one_organism and len(groups) > 1:
        # Checked and recorded, so a later binding rule can be measured; nothing is named.
        return VerifyDecision(
            named=False,
            reason=VerifyReason.SEVERAL_ORGANISMS,
            candidates=verdicts,
            organisms=len(groups),
        )
    confirmed = [v for v in verdicts if v.verdict == "confirmed"]
    if len(confirmed) == 1:
        return VerifyDecision(
            named=True,
            reason=VerifyReason.CONFIRMED,
            genus=confirmed[0].genus,
            subject_id=confirmed[0].confirmed_on[0],
            candidates=verdicts,
            organisms=len(groups),
        )
    if confirmed:
        reason = VerifyReason.SEVERAL_CONFIRMED
    elif all(v.verdict == "no_card" for v in verdicts):
        reason = VerifyReason.NO_CARD
    else:
        reason = VerifyReason.NONE_CONFIRMED
    return VerifyDecision(named=False, reason=reason, candidates=verdicts, organisms=len(groups))


def final_decisions(
    fast: FastDecision | None,
    verify: VerifyDecision | None,
    deep_response: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """The unit's answer in the stored-case decision shape, from the stage that decided."""
    if fast is not None and fast.answered:
        return [
            {
                "subject_id": CASE_SUBJECT,
                "selected_taxon": fast.genus,
                "resolution": "genus",
                "status": "plantnet_score",
                "abstained": False,
                "stage": Stage.FAST.value,
                "score": fast.score,
                "image_id": fast.image_id,
            }
        ]
    if verify is not None and verify.named:
        evidence = next(
            (v.evidence for v in verify.candidates if v.genus == verify.genus and v.evidence), ()
        )
        return [
            {
                "subject_id": verify.subject_id,
                "selected_taxon": verify.genus,
                "resolution": "genus",
                "status": "card_confirmed",
                "abstained": False,
                "stage": Stage.VERIFY.value,
                "evidence": [ref.model_dump(mode="json") for ref in evidence],
            }
        ]
    if deep_response is not None and deep_response.get("decisions"):
        return [
            {**dict(decision), "stage": Stage.DEEP.value} for decision in deep_response["decisions"]
        ]
    reason: str | None
    if deep_response is not None:
        last, reason = Stage.DEEP, "graph_made_no_decision"
    elif verify is not None:
        last, reason = Stage.VERIFY, verify.reason.value
    else:
        last, reason = Stage.FAST, fast.reason.value if fast is not None else None
    return [
        {
            "subject_id": CASE_SUBJECT,
            "selected_taxon": None,
            "resolution": "unknown",
            "status": "abstained",
            "abstained": True,
            "stage": last.value,
            "abstention_reason": reason,
        }
    ]


def _usage(events: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    calls = [call for event in events for call in event.get("provider_calls") or ()]
    return {
        "calls": len(calls),
        "input_tokens": sum(int(c.get("input_tokens") or 0) for c in calls),
        "cached_input_tokens": sum(int(c.get("cached_input_tokens") or 0) for c in calls),
        "output_tokens": sum(int(c.get("output_tokens") or 0) for c in calls),
    }


class PlantNetClient(Protocol):
    """Identifies one photograph; returns ``{"http": status, "data": parsed JSON body}``.

    Implementations raise on a failed request (network, quota) rather than return it: a unit
    whose photographs could not all be identified fails, so nothing is decided on half a set.
    """

    async def identify(self, path: Path) -> Mapping[str, Any]: ...

    # A reply read from a cache instead of sent carries ``"cached": True``; it is recorded as
    # reused, not as a request.


#: Builds a fresh context for one stage (the graph records into its context's trace).
ContextFactory = Callable[[Stage], NodeContext]


def run_identity(
    *,
    code_commit_sha: str | None,
    config_sha256: str,
    knowledge_sha256: str,
    domain_prompt_sha256: str,
    image_max_edge_px: int | None,
    extractor: str,
    deep: str,
    threshold: float,
    floor: float,
    one_organism: bool,
    stages: Sequence[Stage],
) -> dict[str, Any]:
    """What makes two hybrid records comparable; a run resumes only into an identical one."""
    return {
        "rules_version": RULES_VERSION,
        "code_commit_sha": code_commit_sha,
        "config_sha256": config_sha256,
        "knowledge_sha256": knowledge_sha256,
        "domain_prompt_sha256": domain_prompt_sha256,
        "image_max_edge_px": image_max_edge_px,
        "extractor": extractor,
        "deep": deep,
        "threshold": threshold,
        "floor": floor,
        "one_organism": one_organism,
        "stages": [Stage(s).value for s in stages],
        "plantnet_request": dict(PLANTNET_REQUEST),
    }


async def run_unit(
    case: CaseInput,
    contexts: ContextFactory,
    plantnet: PlantNetClient,
    *,
    unit_id: str,
    photos: Sequence[Mapping[str, Any]],
    field_context: bool,
    code_commit_sha: str | None,
    started_at: str,
    threshold: float = FAST_THRESHOLD,
    floor: float = CANDIDATE_FLOOR,
    one_organism: bool = True,
    stages: Sequence[Stage] = ALL_STAGES,
    identity: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run the stages in order until one names the unit; a failure fails the unit.

    ``photos`` are the unit's photographs as recorded (``name``, ``sha256``) in the order of
    ``case.images``. Contexts from ``contexts`` are closed here.
    """
    stages = tuple(Stage(s) for s in stages)
    started = time.monotonic()
    walls: dict[str, float] = {}
    arm: dict[str, Any] = {
        "rules_version": RULES_VERSION,
        "run_identity": dict(identity) if identity is not None else None,
        "photos": [dict(p) for p in photos],
        "field_context": field_context,
        "threshold": threshold,
        "floor": floor,
        "one_organism": one_organism,
        "stages_planned": [s.value for s in stages],
    }
    error: str | None = None
    fast: FastDecision | None = None
    verify: VerifyDecision | None = None
    deep_response: Mapping[str, Any] | None = None
    trace: Mapping[str, Any] = {}
    models: dict[str, str] = {}
    walked: GraphRunResult | None = None
    try:
        if Stage.FAST in stages or Stage.VERIFY in stages:
            replies: list[dict[str, Any]] = []
            for image, photo in zip(case.images, photos, strict=True):
                reply = await plantnet.identify(Path(image.path))
                replies.append(
                    {
                        "image_id": image.image_id,
                        "name": photo.get("name"),
                        "sha256": photo.get("sha256"),
                        "http": int(reply.get("http") or 0),
                        "data": reply.get("data"),
                        "cached": bool(reply.get("cached")),
                    }
                )
            walls["plantnet"] = round(time.monotonic() - started, 1)
            reused = sum(r["cached"] for r in replies)
            arm["plantnet"] = {
                "requests": len(replies) - reused,
                "reused": reused,
                "replies": replies,
            }
            parsed = [parse_plantnet(r["image_id"], r) for r in replies]
            fast = fast_decide(parsed, threshold)
            arm["fast"] = fast.model_dump(mode="json")
            if Stage.FAST not in stages:  # Verify alone: the Fast answer is not taken
                fast = fast.model_copy(update={"answered": False})
            if not fast.answered and Stage.VERIFY in stages:
                cands = candidates(parsed, floor)
                ctx = contexts(Stage.VERIFY)
                stage_start = time.monotonic()
                try:
                    try:
                        walked = await run_graph(
                            case, ctx, build_registry(), stop_before=validated.STOP_BEFORE
                        )
                        verify_trace = walked.trace.model_dump(mode="json")
                    except Exception as exc:
                        partial = partial_trace_of(exc)
                        arm["verify"] = {
                            "ran": True,
                            "candidates": list(cands),
                            "trace": partial.model_dump(mode="json") if partial else None,
                        }
                        raise
                    primary = ctx.providers.get(Role.PRIMARY)
                    models["extractor"] = f"{primary.adapter_name}:{primary.model}"
                finally:
                    await ctx.providers.aclose()
                walls["verify"] = round(time.monotonic() - stage_start, 1)
                assert walked is not None  # a failed walk raised above
                quality = walked.state.quality
                sufficient = bool(quality and quality.sufficient)
                verify = verify_decide(
                    packet_from_trace(verify_trace),
                    cands,
                    _knowledge(ctx),
                    evidence_sufficient=sufficient,
                    one_organism=one_organism,
                )
                arm["verify"] = {
                    "ran": True,
                    "candidates": list(cands),
                    "evidence_sufficient": sufficient,
                    "insufficient_reasons": list(quality.insufficient_reasons) if quality else [],
                    "stopped_before": (
                        walked.stopped_before.value if walked.stopped_before else None
                    ),
                    "decision": verify.model_dump(mode="json"),
                    "usage": _usage(verify_trace.get("events") or ()),
                    "trace": verify_trace,
                }
        named = (fast is not None and fast.answered) or (verify is not None and verify.named)
        if not named and Stage.DEEP in stages:
            ctx = contexts(Stage.DEEP)
            stage_start = time.monotonic()
            try:
                try:
                    result = await run_graph(case, ctx, build_registry())
                except Exception as exc:
                    partial = partial_trace_of(exc)
                    arm["deep"] = {
                        "ran": True,
                        "trace": partial.model_dump(mode="json") if partial else None,
                    }
                    raise
                models["deep"] = ",".join(
                    f"{role.value}={p.adapter_name}:{p.model}"
                    for role in (Role.PRIMARY, Role.REVIEWER, Role.ARBITER)
                    if (p := _provider(ctx, role)) is not None
                )
            finally:
                await ctx.providers.aclose()
            walls["deep"] = round(time.monotonic() - stage_start, 1)
            response = result.state.final_response or result.state.response
            deep_trace = result.trace.model_dump(mode="json")
            deep_response = response.model_dump(mode="json") if response is not None else None
            arm["deep"] = {
                "ran": True,
                "response": deep_response,
                "usage": _usage(deep_trace.get("events") or ()),
                "trace": deep_trace,
            }
            if deep_response is None:
                error = "the graph produced no response"
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"[:2000]
    walls["total"] = round(time.monotonic() - started, 1)
    arm["wall_seconds"] = walls
    # result.trace holds the last graph walk (Deep, else Verify), partial on a failure. Verify's
    # trace stays with its stage only when Deep ran too (verify_trace_of finds either).
    if "deep" in arm:
        trace = arm["deep"].pop("trace", None) or {}
    elif "verify" in arm:
        trace = arm["verify"].pop("trace", None) or {}
    failed = error is not None
    result_body: dict[str, Any] = {"trace": dict(trace), ARM: arm}
    if not failed:
        decisions = final_decisions(fast, verify, deep_response)
        arm["final_stage"] = decisions[0]["stage"] if decisions else None
        result_body["response"] = {"decisions": decisions, "target_subject_ids": []}
    return {
        "unit": unit_id,
        "case_id": case.case_id,
        "arm": ARM,
        "code_commit_sha": code_commit_sha,
        "models": models,
        "started_at": started_at,
        "wall_seconds": walls.get("total", 0.0),
        "exit_code": 1 if failed else 0,
        **({"error": error} if error else {}),
        "failure" if failed else "result": result_body,
    }


def _provider(ctx: NodeContext, role: Role) -> Any:
    try:
        return ctx.providers.get(role)
    except Exception:  # a role the configuration does not set
        return None


def _knowledge(ctx: NodeContext) -> KnowledgeBase:
    return ctx.knowledge


def verify_trace_of(stored: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The trace the Verify stage recorded, wherever the record keeps it."""
    result = stored.get("result") or {}
    arm = result.get(ARM) or {}
    verify = arm.get("verify") or {}
    if not verify.get("ran"):
        return None
    found = verify["trace"] if "trace" in verify else result.get("trace")
    return found if isinstance(found, Mapping) else None


def replay(
    stored: Mapping[str, Any], knowledge: KnowledgeBase
) -> tuple[FastDecision | None, VerifyDecision | None, list[dict[str, Any]]]:
    """Re-decide a stored record from its recorded replies and evidence, offline.

    The Deep answer is the graph's own and is read back from the record.
    """
    result = stored["result"]
    arm = result[ARM]
    fast = verify = None
    replies = (arm.get("plantnet") or {}).get("replies")
    stages = {Stage(s) for s in arm.get("stages_planned") or ()}
    if replies is not None:
        parsed = [parse_plantnet(r["image_id"], r) for r in replies]
        fast = fast_decide(parsed, float(arm["threshold"]))
        if Stage.FAST not in stages:
            fast = fast.model_copy(update={"answered": False})
        verify_arm = arm.get("verify") or {}
        if verify_arm.get("ran"):
            trace = verify_trace_of(stored)
            verify = verify_decide(
                packet_from_trace(trace) if trace else None,
                candidates(parsed, float(arm["floor"])),
                knowledge,
                evidence_sufficient=bool(verify_arm.get("evidence_sufficient")),
                one_organism=bool(arm["one_organism"]),
            )
    deep = (arm.get("deep") or {}).get("response")
    return fast, verify, final_decisions(fast, verify, deep)


def replay_matches(stored: Mapping[str, Any], knowledge: KnowledgeBase) -> bool:
    """Whether today's rules reach exactly the decisions the record stores."""
    fast, verify, decisions = replay(stored, knowledge)
    arm = stored["result"][ARM]
    if fast is not None and arm.get("fast") is not None:
        recorded = FastDecision.model_validate(arm["fast"])
        if Stage.FAST not in {Stage(s) for s in arm.get("stages_planned") or ()}:
            recorded = recorded.model_copy(update={"answered": False})
        if recorded != fast:
            return False
    if verify is not None:
        recorded_verify = (arm.get("verify") or {}).get("decision")
        if recorded_verify is None or VerifyDecision.model_validate(recorded_verify) != verify:
            return False
    stored_decisions = json.loads(json.dumps(stored["result"]["response"]["decisions"]))
    return bool(json.loads(json.dumps(decisions)) == stored_decisions)


def subject_answers(
    stored: Mapping[str, Any], knowledge: KnowledgeBase
) -> tuple[SubjectAnswer, ...]:
    """What the record committed to, per subject, read as the graph's scorer reads answers."""
    answers = []
    for decision in ((stored.get("result") or {}).get("response") or {}).get("decisions") or ():
        taxon = decision.get("selected_taxon")
        resolution = str(decision.get("resolution") or "unknown")
        genus = _genus(knowledge, taxon, resolution)
        genera: tuple[str, ...] = ()
        broader: tuple[str, ...] = ()
        if genus is not None:
            genera, broader = parse_names(genus)
        elif taxon and resolution != "unknown":
            broader = (str(taxon).lower(),)
        answers.append(SubjectAnswer(str(decision.get("subject_id")), genera, broader))
    return tuple(answers)


def grade(stored: Mapping[str, Any], label: ReferenceLabel, knowledge: KnowledgeBase) -> Grade:
    """Grade a hybrid record against a label with the graph's own scorer."""
    return grade_record(
        subject_answers(stored, knowledge), model_alone.reference_with_family(knowledge, label)
    )


def final_stage(stored: Mapping[str, Any]) -> str | None:
    """The stage whose answer the record holds (fast, verify or deep), or None if failed."""
    stage = ((stored.get("result") or {}).get(ARM) or {}).get("final_stage")
    return str(stage) if stage is not None else None


# ------------------------------------------------------------------ run folders (as arm V)
PLAN = "plan.json"


def write_plan(directory: Path, unit_ids: Sequence[str], identity: Mapping[str, Any]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    plan = {"arm": ARM, "run_identity": dict(identity), "units": list(unit_ids)}
    (directory / PLAN).write_text(json.dumps(plan, indent=1) + "\n", encoding="utf-8")


def decided(path: Path) -> bool:
    if not path.exists():
        return False
    stored = json.loads(path.read_text(encoding="utf-8"))
    return stored.get("arm") == ARM and "result" in stored


def resume_conflicts(
    stored: Mapping[str, Any],
    identity: Mapping[str, Any],
    *,
    photo_sha256: Sequence[str],
    field_context: bool,
) -> tuple[str, ...]:
    """What differs between a decided record and the run that would reuse it."""
    arm = stored["result"][ARM]
    recorded = arm.get("run_identity") or {}
    differ = [key for key in identity if recorded.get(key) != identity[key]]
    if [photo.get("sha256") for photo in arm.get("photos") or ()] != list(photo_sha256):
        differ.append("photos")
    if bool(arm.get("field_context")) != field_context:
        differ.append("field_context")
    return tuple(differ)


@dataclass(frozen=True, slots=True)
class Progress:
    planned: int
    decided: tuple[str, ...]
    failed: tuple[str, ...]
    not_run: tuple[str, ...]

    def line(self) -> str:
        state = "complete" if not self.not_run else "INCOMPLETE"
        return (
            f"plan {state}: {self.planned} units, {len(self.decided)} decided, "
            f"{len(self.failed)} failed, {len(self.not_run)} not run yet"
        )


def progress(directory: Path) -> Progress:
    decided_units, failed, not_run = [], [], []
    for unit, stored in validated.planned_records(directory).records.items():
        if stored is None:
            not_run.append(unit)
        elif stored.get("arm") == ARM and "result" in stored:
            decided_units.append(unit)
        else:
            failed.append(unit)
    return Progress(
        planned=len(decided_units) + len(failed) + len(not_run),
        decided=tuple(decided_units),
        failed=tuple(failed),
        not_run=tuple(not_run),
    )


def replay_run(directory: Path, knowledge: KnowledgeBase) -> validated.ReplaySummary:
    checked, differing = 0, []
    for unit, stored in validated.planned_records(directory).records.items():
        if stored is None or stored.get("arm") != ARM or "result" not in stored:
            continue
        checked += 1
        if not replay_matches(stored, knowledge):
            differing.append(unit)
    return validated.ReplaySummary(checked=checked, differing=tuple(differing))


def report(
    records: Mapping[str, Mapping[str, Any] | None],
    labels: Mapping[str, ReferenceLabel],
    knowledge: KnowledgeBase,
) -> dict[str, Any]:
    """Per unit and per final stage: graded outcome, Pl@ntNet requests, tokens, wall time.

    Units without a label are counted as unlabelled, never graded.
    """
    rows: list[dict[str, Any]] = []
    for unit, stored in records.items():
        if stored is None:
            rows.append({"unit": unit, "state": "not_run"})
            continue
        if "result" not in stored:
            rows.append({"unit": unit, "state": "failed", "error": stored.get("error")})
            continue
        arm = stored["result"][ARM]
        label = labels.get(unit)
        outcome = grade(stored, label, knowledge).outcome.value if label else "unlabelled"
        rows.append(
            {
                "unit": unit,
                "state": "decided",
                "final_stage": arm.get("final_stage"),
                "outcome": outcome,
                "plantnet_requests": (arm.get("plantnet") or {}).get("requests", 0),
                "plantnet_reused": (arm.get("plantnet") or {}).get("reused", 0),
                "verify_usage": (arm.get("verify") or {}).get("usage"),
                "deep_usage": (arm.get("deep") or {}).get("usage"),
                "wall_seconds": arm.get("wall_seconds"),
            }
        )
    by_stage: dict[str, dict[str, int]] = {}
    for row in rows:
        if row["state"] != "decided":
            continue
        counts = by_stage.setdefault(str(row["final_stage"]), {})
        counts[row["outcome"]] = counts.get(row["outcome"], 0) + 1
    overall: dict[str, int] = {}
    for counts in by_stage.values():
        for outcome, n in counts.items():
            overall[outcome] = overall.get(outcome, 0) + n
    return {"units": rows, "by_final_stage": by_stage, "overall": overall}


#: The Pl@ntNet stage of :func:`run_unit` awaits one call per photograph; kept for typing.
Identify = Callable[[Path], Awaitable[Mapping[str, Any]]]
