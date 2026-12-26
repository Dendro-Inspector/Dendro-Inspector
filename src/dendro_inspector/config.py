"""Runtime configuration.

Configuration is data. No business logic reads ``os.environ`` directly, and no commercial
model name appears in a node — nodes ask for the logical roles ``primary``, ``reviewer``
and ``arbiter`` and get whatever the registry is configured to hand them.
"""

from __future__ import annotations

import os
from enum import StrEnum
from pathlib import Path

from pydantic import Field

from dendro_inspector.schemas.base import Contract

DEFAULT_DOMAIN_PROMPT_PATH = Path("prompts/domain/system-prompt.en.md")
DEFAULT_PROMPT_MANIFEST_PATH = Path("prompts/versions.yaml")
DEFAULT_KNOWLEDGE_ROOT = Path("knowledge")
DEFAULT_NODE_PROMPT_ROOT = Path("prompts/nodes")
DEFAULT_PERSONALITY_ROOT = Path("prompts/personality")


class Role(StrEnum):
    """Logical model roles. Business logic only ever names these."""

    PRIMARY = "primary"
    REVIEWER = "reviewer"
    ARBITER = "arbiter"


class Adapter(StrEnum):
    FAKE = "fake"
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    ANTHROPIC_SDK = "anthropic-sdk"
    OLLAMA = "ollama"
    GEMINI = "gemini"
    NVIDIA = "nvidia"
    OPENROUTER = "openrouter"


# Which credential each adapter reads by default. The role does not decide this — binding
# `arbiter` to Anthropic once did not make ANTHROPIC_API_KEY the arbiter's key forever, and
# reading the wrong variable surfaces as a missing-credential error for a key that is set.
DEFAULT_KEY_ENV: dict[Adapter, str] = {
    Adapter.OPENAI: "OPENAI_API_KEY",
    Adapter.ANTHROPIC: "ANTHROPIC_API_KEY",
    Adapter.ANTHROPIC_SDK: "ANTHROPIC_SDK_API_KEY",
    Adapter.GEMINI: "GEMINI_API_KEY",
    Adapter.NVIDIA: "NVIDIA_API_KEY",
    Adapter.OPENROUTER: "OPENROUTER_API_KEY",
}


class ProviderConfig(Contract):
    """How one logical role is satisfied at runtime."""

    adapter: Adapter = Adapter.FAKE
    model: str | None = Field(default=None, max_length=120)
    api_key_env: str | None = Field(default=None, max_length=120)
    scenario: str | None = Field(
        default=None,
        max_length=120,
        description="Fake adapter only: which evals/fixtures/<scenario>.json script to replay.",
    )
    max_structured_retries: int = Field(default=1, ge=0, le=3)


class EscalationPolicy(Contract):
    """When the independent arbiter is called (spec section 4).

    Every trigger is individually switchable so an operator can tune cost against risk
    without editing code, and so evaluation can measure escalation precision and recall.
    """

    enabled: bool = True

    # Triggers — any one of these firing is sufficient.
    on_species_resolution: bool = True
    on_high_confidence: bool = True
    on_close_leading_candidates: bool = True
    on_reviewer_disagreement: bool = True
    on_unresolved_contradiction: bool = True
    on_bark_colour_dependence: bool = True
    on_multiple_taxa: bool = True
    on_user_challenge: bool = True
    on_bark_only_input: bool = True
    on_instruction_like_content: bool = True
    forced_by_eval_case: bool = False
    # TODO(arbiter-every-decision): narrow this. Reviewing every decision is a temporary
    # operator choice; replace it with targeted triggers (case-wide abstention, a capped
    # claim, a close second candidate), measured by escalation precision and recall, then
    # remove the switch.
    review_every_decision: bool = Field(
        default=False,
        description=(
            "Call the arbiter on every case that reaches the escalation gate, including when "
            "every subject abstained. The arbiter still only proposes findings; code decides."
        ),
    )

    selective_arbitration: bool = Field(
        default=False,
        description=(
            "Experimental. Call the arbiter only for the triggers in "
            "`escalation_gate.SELECTIVE_TRIGGERS`: a possible overclaim (species, high "
            "confidence, close leaders) or a safety case (several taxa, a user challenge, "
            "instruction-like content, an unresolved contradiction). The other triggers are "
            "recorded and do not call it, and `review_every_decision` is ignored."
        ),
    )

    # Blocking suppressor — wins even over hard triggers when every subject abstains.
    suppress_when_abstaining: bool = True

    # Cost suppressors — only soft triggers may be overridden.
    suppress_when_broad_and_low_risk: bool = True
    suppress_when_clean_and_medium_confidence: bool = True

    suppress_when_insufficient_evidence: bool = Field(
        default=True,
        deprecated="Ignored: insufficient evidence routes to the photo planner before escalation.",
    )


class ReviewAuthority(StrEnum):
    """What a model review may do to the taxonomic level of a verdict."""

    RECOMMENDATION = "recommendation"
    """The level a review recommends caps the claim once any of its findings is accepted,
    and an accepted lower-resolution finding takes one step."""
    EVIDENCE_BOUND = "evidence_bound"
    """A review lowers the level only through a finding code can check against the
    evidence. Experimental; see ``final_decision.validated_ground``."""


class AdaptiveMode(StrEnum):
    """Whether the review plan of ``nodes/adaptive_gate.py`` is derived, and followed."""

    OFF = "off"
    """The gate does not run. Every case gets all three reviewers, as released."""
    SHADOW = "shadow"
    """The plan is derived and recorded in the trace; the full review still runs. No model
    call is added or removed, and no reviewer's context changes."""
    ENABLED = "enabled"
    """The graph follows the plan. Experimental: it changes which reviewer models see a
    case, and so can change the answer."""


class InvestigationMode(StrEnum):
    """Whether hypotheses may send the graph back to the photographs with a question."""

    OFF = "off"
    """Photographs are read once, before any hypothesis exists."""
    SHADOW = "shadow"
    """One round is run and recorded. The evidence and the answer do not change."""
    ENABLED = "enabled"
    """What the looks found is merged into the evidence, and the candidates re-ranked."""


class TargetSelection(StrEnum):
    """What may designate the subject a request is about, among several in the frame."""

    SINGLE_SUBJECT = "single_subject"
    """Only a lone subject is a target. With several, none is designated."""
    EXTRACTOR = "extractor"
    """Experimental. The evidence extractor is also asked which subject the photographs
    are of, and code designates it. One optional field is added to that call's response
    schema, so a provider must be shown to accept it before this is used live."""


class GraphConfig(Contract):
    """Execution limits. The retry budget is what makes the graph provably terminating."""

    retry_budget: int = Field(default=1, ge=0, le=3)
    max_steps: int = Field(default=64, ge=8, le=512)
    deadline_seconds: float | None = Field(
        default=None,
        gt=0,
        description=(
            "Wall-clock limit for one inspection, or None for no limit beyond each provider "
            "call's own timeout. On expiry the run is cancelled and fails with "
            "GraphExecutionError; it never returns a partial answer."
        ),
    )
    max_model_calls: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Model requests one inspection may make, repair attempts included, or None for "
            "no limit. An investigation round, a correction retry and the arbiter start only "
            "while they fit; the first pass always runs. Reaching the limit never fails the "
            "run: it answers from what it has and records which stage was not run."
        ),
    )
    max_tokens: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Tokens one inspection may use, as providers report them (input with cached "
            "input, plus output), or None for no limit. Same rule as max_model_calls, with "
            "a stage's size taken from the run's own last round. A provider that reports "
            "no usage is not bounded by it."
        ),
    )
    min_observations_for_candidates: int = Field(default=2, ge=1)
    require_non_colour_evidence: bool = True
    semantic_retrieval: bool = Field(
        default=False,
        description="Retrieve related cards through declared refinements; admission stays exact.",
    )
    semantic_retrieval_limit: int = Field(default=8, ge=1, le=64)
    vision_shadow: bool = False
    vision_shadow_max_images: int = Field(default=4, ge=1, le=16)
    vision_shadow_max_bytes: int = Field(default=16 * 1024 * 1024, ge=1)
    vision_shadow_timeout_seconds: float = Field(default=60, gt=0, le=300)
    adaptive_routing: AdaptiveMode = Field(
        default=AdaptiveMode.OFF,
        description=(
            "Experimental. `shadow` records, per review round, which reviewer models "
            "deterministic rules would have called; `enabled` calls only those. Reviewers "
            "that are not called still contribute their code-raised findings, and the "
            "arbiter keeps its own policy. Unmeasured: enable only for an evaluation."
        ),
    )
    adaptive_fast_path: bool = Field(
        default=False,
        description=(
            "Experimental, and separate on purpose. With `adaptive_routing=enabled`, call no "
            "reviewer model for a single-subject case in which code alone supports an "
            "uncontested genus at high confidence. Off, such a case still gets the "
            "confidence reviewer. Eligibility is recorded in the trace either way."
        ),
    )
    investigation: InvestigationMode = Field(
        default=InvestigationMode.OFF,
        description=(
            "Experimental. After candidates exist, a model that sees the open differential "
            "chooses what to look at again, and a second call that is not told the "
            "hypotheses reads it. `shadow` records one round and changes nothing, and runs "
            "none under a spend limit or a deadline; `enabled` merges the readings and "
            "re-ranks, and a correction retry then looks again instead of extracting "
            "everything anew. What an answer needs before it may name a taxon is the same in "
            "all three. Unmeasured: enable only for an evaluation."
        ),
    )
    investigation_rounds: int = Field(
        default=2,
        ge=1,
        le=3,
        description=(
            "Rounds one inspection may run while an investigation is enabled. The model may "
            "stop earlier. Each correction retry adds one."
        ),
    )
    investigation_max_checks: int = Field(
        default=4, ge=1, le=8, description="Looks one investigation round may make."
    )
    target_selection: TargetSelection = Field(
        default=TargetSelection.SINGLE_SUBJECT,
        description=(
            "What designates the target subject of an answer. `single_subject` (the "
            "default) calls a lone subject the target and designates none among several. "
            "`extractor` is experimental: the extractor proposes the photographs' main "
            "subject and the other subjects are reported as context. No verdict, level or "
            "confidence depends on it; only which result is presented as the answer."
        ),
    )
    open_world_discovery: bool = Field(
        default=False,
        description=(
            "Let a subject held back only by the knowledge-coverage gate reach the candidate "
            "generator, so the model can propose a taxon no card describes. Off by default: "
            "the coverage gap then exits before any further model call, as it always has. "
            "On, the hypothesis is retained as an open-world candidate — never admitted, "
            "never selected — and a run in which nothing was admitted skips the reviewers."
        ),
    )
    require_discriminating_support: bool = Field(
        default=True,
        description=(
            "Name a taxon only when the leader's admitted support includes a feature its own "
            "card lists as strong-positive, or a card-declared diagnostic exception. On by "
            "default since v0.10: supporting features are compatible with a taxon, not "
            "evidence for it over its look-alikes, and a leader resting on them alone is "
            "kept as a candidate while the subject is reported as insufficient evidence. "
            "False restores the earlier policy (a low-confidence genus from supporting "
            "features) for comparative evaluation only. See "
            "docs/reviews/EVIDENCE-COVERAGE-2026-11-11.md."
        ),
    )
    review_authority: ReviewAuthority = Field(
        default=ReviewAuthority.RECOMMENDATION,
        description=(
            "What a model review may do to the taxonomic level. `recommendation` (the "
            "default) is the released policy: the broadest level any admitted review "
            "recommends caps the claim. `evidence_bound` is experimental and for offline "
            "comparison: a review lowers the level only through an accepted finding whose "
            "cited observations contradict the leader's card, support a named alternative "
            "at least as well, or are the contaminated support the claim rests on. Every "
            "other recommended level is recorded as advisory. Deterministic findings, the "
            "card and tier ceilings, the discriminating-support rule, confidence and "
            "abstention are the same under both."
        ),
    )
    image_max_edge_px: int | None = Field(
        default=1568,
        ge=256,
        description=(
            "Longest edge of the image actually transmitted, or None to send originals. "
            "Every node re-sends the same photograph, so this multiplies by node count. "
            "Also strips embedded metadata (EXIF, XMP, comments). Requires the 'images' "
            "extra; without Pillow the original is sent, metadata included, and a warning "
            "is logged."
        ),
    )


class ObservabilityConfig(Contract):
    log_level: str = Field(default="INFO", max_length=10)
    trace_dir: Path | None = None
    emit_json_logs: bool = True


class ToneProfile(StrEnum):
    """Presentation register. Deployment choice, not a scientific one.

    Standard is the default so contributors, demos and corporate deployments do not inherit
    a register nobody chose. Selecting the direct profile changes only the vocabulary
    and the register note sent to the model — never a taxon, level or confidence.
    """

    STANDARD = "standard"
    DIRECT = "direct"


class DomainSections(StrEnum):
    """How much of the domain prompt each model call is sent."""

    FULL = "full"
    """The whole prompt on every call, as released."""
    PER_NODE = "per_node"
    """Experimental: each node its sections from ``prompts.sections.NODE_SECTIONS``."""


class PromptConfig(Contract):
    domain_prompt_path: Path = DEFAULT_DOMAIN_PROMPT_PATH
    manifest_path: Path = DEFAULT_PROMPT_MANIFEST_PATH
    node_prompt_root: Path = DEFAULT_NODE_PROMPT_ROOT
    personality_root: Path = DEFAULT_PERSONALITY_ROOT
    tone_profile: ToneProfile = ToneProfile.STANDARD
    domain_sections: DomainSections = DomainSections.FULL


class KnowledgeConfig(Contract):
    root: Path = DEFAULT_KNOWLEDGE_ROOT
    region_pack: str | None = "eastern-europe"
    reference_records: Path | None = Field(
        default=None,
        description=(
            "Local YAML of saved reference records checked against open-world candidates. "
            "Operator-supplied: they can dispute a candidate but never verify one. None means "
            "nothing is checked, and candidates report `unavailable`."
        ),
    )


class AppConfig(Contract):
    """The whole runtime configuration, assembled once per process."""

    providers: dict[Role, ProviderConfig] = Field(
        default_factory=lambda: {
            Role.PRIMARY: ProviderConfig(),
            Role.REVIEWER: ProviderConfig(),
            Role.ARBITER: ProviderConfig(),
        }
    )
    escalation: EscalationPolicy = EscalationPolicy()
    graph: GraphConfig = GraphConfig()
    prompts: PromptConfig = PromptConfig()
    knowledge: KnowledgeConfig = KnowledgeConfig()
    observability: ObservabilityConfig = ObservabilityConfig()
    fixtures_root: Path = Path("evals/fixtures")

    def provider_for(self, role: Role) -> ProviderConfig:
        try:
            return self.providers[role]
        except KeyError as exc:  # pragma: no cover - configuration error path
            # Compatibility for callers that construct the released two-role AppConfig
            # directly. Environment-loaded configurations always materialize reviewer.
            # Keep the alias in this one mapping layer so old configs continue to mean
            # "use primary for first-pass review" rather than failing at startup.
            if role is Role.REVIEWER and Role.PRIMARY in self.providers:
                return self.providers[Role.PRIMARY]
            msg = f"no provider configured for role {role.value!r}"
            raise KeyError(msg) from exc


def load_dotenv(path: Path | None = None) -> None:
    """Populate ``os.environ`` from a ``.env`` file, without overriding what is already set.

    `README.md` and `.env.example` have always told the reader to copy the example to
    `.env`; nothing read it back, so the file was decoration. Fifteen lines of parsing beat
    a dependency for that (§14), and the real environment still wins — an exported variable
    is a deliberate act, a file on disk is a default.

    Deliberately not a dotenv implementation: no interpolation, no `export` prefixes, no
    multi-line values. A key, an `=`, and a value.

    Called from the CLI entrypoint rather than from :func:`load_config`, so that importing
    this package never reads a file. A test that builds configuration would otherwise pick
    up whatever provider the developer happens to have in `.env`, and §10's guarantee that
    every gate runs on the fake provider would hold only on machines without one.
    """
    target = path or Path(".env")
    if not target.is_file():
        return
    for line in target.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, _, raw = stripped.partition("=")
        key = name.strip()
        if not key or key in os.environ:
            continue
        value = raw.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        os.environ[key] = value


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def load_config(overrides: AppConfig | None = None) -> AppConfig:
    """Build configuration from the environment.

    ``overrides`` wins outright when supplied — tests and the CLI use it rather than
    mutating process state.
    """
    if overrides is not None:
        return overrides

    scenario = _env("DENDRO_FAKE_SCENARIO", "primary-pass")
    # A hosted frontier model satisfies these contracts first time; a smaller one often needs
    # the validation error handed back to it more than once. That is a property of the model,
    # not of the code, so it belongs in configuration.
    retries = int(_env("DENDRO_STRUCTURED_RETRIES", "1") or "1")
    primary_adapter = Adapter(
        _env("DENDRO_PRIMARY_PROVIDER", Adapter.FAKE.value) or Adapter.FAKE.value
    )
    reviewer_adapter = Adapter(
        _env("DENDRO_REVIEWER_PROVIDER", primary_adapter.value) or primary_adapter.value
    )
    arbiter_adapter = Adapter(
        _env("DENDRO_ARBITER_PROVIDER", Adapter.FAKE.value) or Adapter.FAKE.value
    )
    primary = ProviderConfig(
        adapter=primary_adapter,
        model=_env("DENDRO_PRIMARY_MODEL"),
        api_key_env=DEFAULT_KEY_ENV.get(primary_adapter),
        scenario=scenario,
        max_structured_retries=retries,
    )
    reviewer = ProviderConfig(
        adapter=reviewer_adapter,
        model=_env("DENDRO_REVIEWER_MODEL", primary.model),
        api_key_env=DEFAULT_KEY_ENV.get(reviewer_adapter),
        scenario=scenario,
        max_structured_retries=retries,
    )
    arbiter = ProviderConfig(
        adapter=arbiter_adapter,
        model=_env("DENDRO_ARBITER_MODEL"),
        api_key_env=DEFAULT_KEY_ENV.get(arbiter_adapter),
        scenario=scenario,
        max_structured_retries=retries,
    )
    trace_dir = _env("DENDRO_TRACE_DIR")
    reference_records = _env("DENDRO_REFERENCE_RECORDS")
    open_world = (_env("DENDRO_OPEN_WORLD_DISCOVERY", "false") or "false").strip().lower()
    every = (_env("DENDRO_ARBITER_EVERY_DECISION", "false") or "false").strip().lower()
    selective = (_env("DENDRO_SELECTIVE_ARBITRATION", "false") or "false").strip().lower()
    discriminating = (
        (_env("DENDRO_REQUIRE_DISCRIMINATING_SUPPORT", "true") or "true").strip().lower()
    )
    # Wall-clock limit for one inspection, in seconds. Unset means none: a provider that
    # keeps a call waiting (an agent behind the bridge, for one) then holds the case as long.
    deadline = _env("DENDRO_DEADLINE_SECONDS")
    # Unset keeps the released policy. An unknown value fails here, at load, rather than
    # running a paid inspection under a policy nobody asked for.
    authority = (_env("DENDRO_REVIEW_AUTHORITY") or ReviewAuthority.RECOMMENDATION.value).strip()
    graph = GraphConfig(
        adaptive_routing=AdaptiveMode((_env("DENDRO_ADAPTIVE_ROUTING", "off") or "off").lower()),
        investigation=InvestigationMode(
            (_env("DENDRO_INVESTIGATION") or InvestigationMode.OFF.value).lower()
        ),
        investigation_rounds=int(_env("DENDRO_INVESTIGATION_ROUNDS", "2") or "2"),
        investigation_max_checks=int(_env("DENDRO_INVESTIGATION_MAX_CHECKS", "4") or "4"),
        target_selection=TargetSelection(
            (_env("DENDRO_TARGET_SELECTION") or TargetSelection.SINGLE_SUBJECT.value).lower()
        ),
        adaptive_fast_path=(_env("DENDRO_ADAPTIVE_FAST_PATH", "false") or "false").lower()
        in {"1", "true", "yes", "on"},
        vision_shadow=(_env("DENDRO_VISION_SHADOW", "false") or "false").lower()
        in {"1", "true", "yes", "on"},
        semantic_retrieval=(_env("DENDRO_SEMANTIC_RETRIEVAL", "false") or "false").lower()
        in {"1", "true", "yes", "on"},
        semantic_retrieval_limit=int(_env("DENDRO_SEMANTIC_RETRIEVAL_LIMIT", "8") or "8"),
        open_world_discovery=open_world in {"1", "true", "yes", "on"},
        require_discriminating_support=discriminating in {"1", "true", "yes", "on"},
        review_authority=ReviewAuthority(authority.lower()),
        deadline_seconds=float(deadline) if deadline else None,
        max_model_calls=int(calls) if (calls := _env("DENDRO_MAX_MODEL_CALLS")) else None,
        max_tokens=int(tokens) if (tokens := _env("DENDRO_MAX_TOKENS")) else None,
    )
    # Longest edge of the photograph sent to models: a number of pixels, or "original" to send
    # the file untouched (no upright rotation, metadata kept).
    max_edge = (_env("DENDRO_IMAGE_MAX_EDGE_PX") or "").strip().lower()
    if max_edge:
        # Every other setting is carried over as it is, so a new one cannot be lost here.
        graph = GraphConfig.model_validate(
            {
                **graph.model_dump(),
                "image_max_edge_px": None if max_edge in {"original", "none"} else int(max_edge),
            }
        )

    return AppConfig(
        providers={Role.PRIMARY: primary, Role.REVIEWER: reviewer, Role.ARBITER: arbiter},
        escalation=EscalationPolicy(
            review_every_decision=every in {"1", "true", "yes", "on"},
            selective_arbitration=selective in {"1", "true", "yes", "on"},
        ),
        graph=graph,
        prompts=PromptConfig(
            domain_prompt_path=Path(
                _env("DENDRO_DOMAIN_PROMPT_PATH", str(DEFAULT_DOMAIN_PROMPT_PATH))
                or str(DEFAULT_DOMAIN_PROMPT_PATH)
            ),
            manifest_path=Path(
                _env("DENDRO_PROMPT_MANIFEST_PATH", str(DEFAULT_PROMPT_MANIFEST_PATH))
                or str(DEFAULT_PROMPT_MANIFEST_PATH)
            ),
            tone_profile=ToneProfile(
                _env("DENDRO_TONE_PROFILE", ToneProfile.STANDARD.value)
                or ToneProfile.STANDARD.value
            ),
            # An unknown value fails here, at load, like every other policy setting.
            domain_sections=DomainSections(
                (_env("DENDRO_DOMAIN_PROMPT_SECTIONS") or DomainSections.FULL.value).strip().lower()
            ),
        ),
        knowledge=KnowledgeConfig(
            root=Path(_env("DENDRO_KNOWLEDGE_ROOT", str(DEFAULT_KNOWLEDGE_ROOT)) or "knowledge"),
            region_pack=_env("DENDRO_REGION_PACK", "eastern-europe"),
            reference_records=Path(reference_records) if reference_records else None,
        ),
        observability=ObservabilityConfig(
            log_level=_env("DENDRO_LOG_LEVEL", "INFO") or "INFO",
            trace_dir=Path(trace_dir) if trace_dir else None,
        ),
    )
