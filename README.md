# Dendro Inspector

<p align="center">
  <img
    src="https://raw.githubusercontent.com/Dendro-Inspector/Dendro-Inspector/main/docs/assets/dendro-inspector-banner.png"
    alt="Dendro Inspector logo: a magnifying glass framing tree rings and a leafy tree"
    width="900"
  />
</p>

[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.12%2B-blue.svg)](pyproject.toml)
[![CI](https://github.com/Dendro-Inspector/Dendro-Inspector/actions/workflows/ci.yml/badge.svg)](https://github.com/Dendro-Inspector/Dendro-Inspector/actions/workflows/ci.yml)

An eval-driven, evidence-based, multimodal agent for identifying trees, logs, bark, leaves,
fruit, cones and wood from photographs.

The core idea is an executable graph, not a single prompt:

**photographs &rarr; typed observations &rarr; card-validated candidates &rarr; adversarial
review &rarr; bounded decision**

Models may propose each artifact. Deterministic code decides what is admissible, when a run
must retry or escalate, and how specific and confident the final answer may be.

**What it is:** a tree and wood identification system in research preview. It names a taxon,
usually a genus, only when observations read from the photographs support it against that
taxon's reference card. A name it suspects but cannot confirm is reported separately, as an
unconfirmed hypothesis. When the photographs support no name it says so and asks for the
photograph that would help. It is also a reference implementation of evidence handling,
adversarial review, calibrated uncertainty, evaluation and CI in a multimodal agent.

**What it is not:** a chat assistant, a validated identification service, a dataset, or a
source of botanical truth. No model writes the verdict or the answer text: seven nodes ask a
model for a plan, observations, candidates and review findings, and code decides and composes
everything else. How often the answer is right has been measured only on a small development
set ([Status](#status)). The 28 taxon cards in `knowledge/taxa/` carry an AI-assisted
botanical review; no independent dendrologist has reviewed them.

**It is not a replacement for professional identification.** Do not use it to decide
whether a tree is safe, whether timber is what a seller claims, or whether a plant is
edible.

## The graph is the central idea

Dendro Inspector is a typed state machine. Model nodes propose bounded artifacts;
deterministic nodes validate provenance, enforce evidence ceilings, route retries and own
the final decision. Insufficient evidence exits with a next-photo plan; correctable review
loops back; disputed or high-risk cases reach an independently bound arbiter.

```mermaid
flowchart TD
    INPUT[Input: images plus optional context]
    INPUT_GUARD[Input guard]
    PLANNER[Planner]
    EVIDENCE_EXTRACTOR[Evidence extractor]
    EVIDENCE_QUALITY{Evidence quality gate}
    PHOTO_PLANNER[Additional photo planner]
    CANDIDATE_GENERATOR[Candidate generator]
    INVESTIGATOR[Investigator: what would tell them apart?]
    EVIDENCE_PROBE[Evidence probe: looks without the hypotheses]
    ATTACHMENT_AUTHORITY_GATE[Attachment authority gate]
    ADAPTIVE_GATE{Which reviewers are needed?}
    BOTANICAL_REVIEWER[Botanical reviewer]
    CONFUSION_REVIEWER[Confusion reviewer]
    CONFIDENCE_REVIEWER[Confidence reviewer]
    REVIEW_SYNTHESIZER[Review synthesizer]
    INTERNAL_GATE{Internal review passes?}
    CORRECTION_WORKER[Correction worker]
    ABSTAIN[Lower resolution or abstain]
    ESCALATION_GATE{Arbiter required?}
    ARBITER[Independent arbiter review]
    ARBITER_SYNTHESIZER[Arbiter synthesis]
    FINAL_DECISION[Final decision engine]
    RESPONSE_COMPOSER[Response composer]
    TONE_LAYER[Presentation layer]
    OUTPUT[Final structured and human-readable output]

    INPUT --> INPUT_GUARD
    INPUT_GUARD --> PLANNER
    PLANNER --> EVIDENCE_EXTRACTOR
    EVIDENCE_EXTRACTOR --> EVIDENCE_QUALITY
    EVIDENCE_QUALITY -->|insufficient| PHOTO_PLANNER
    PHOTO_PLANNER --> RESPONSE_COMPOSER
    EVIDENCE_QUALITY -->|usable| CANDIDATE_GENERATOR
    CANDIDATE_GENERATOR --> ATTACHMENT_AUTHORITY_GATE
    CANDIDATE_GENERATOR -->|open world: nothing admitted| FINAL_DECISION
    CANDIDATE_GENERATOR -->|investigation on| INVESTIGATOR
    INVESTIGATOR -->|checks to make| EVIDENCE_PROBE
    INVESTIGATOR -->|nothing to check| ATTACHMENT_AUTHORITY_GATE
    INVESTIGATOR -->|open world: nothing admitted| FINAL_DECISION
    EVIDENCE_PROBE -->|evidence changed| EVIDENCE_QUALITY
    EVIDENCE_PROBE -->|nothing new| ATTACHMENT_AUTHORITY_GATE
    EVIDENCE_PROBE -->|open world: nothing admitted| FINAL_DECISION
    ATTACHMENT_AUTHORITY_GATE --> BOTANICAL_REVIEWER
    ATTACHMENT_AUTHORITY_GATE --> CONFUSION_REVIEWER
    ATTACHMENT_AUTHORITY_GATE --> CONFIDENCE_REVIEWER
    ATTACHMENT_AUTHORITY_GATE -->|adaptive routing on| ADAPTIVE_GATE
    ADAPTIVE_GATE -->|if planned| BOTANICAL_REVIEWER
    ADAPTIVE_GATE -->|if planned| CONFUSION_REVIEWER
    ADAPTIVE_GATE -->|if planned| CONFIDENCE_REVIEWER
    ADAPTIVE_GATE -->|no reviewer model planned| REVIEW_SYNTHESIZER
    BOTANICAL_REVIEWER --> REVIEW_SYNTHESIZER
    CONFUSION_REVIEWER --> REVIEW_SYNTHESIZER
    CONFIDENCE_REVIEWER --> REVIEW_SYNTHESIZER
    REVIEW_SYNTHESIZER --> INTERNAL_GATE
    INTERNAL_GATE -->|correctable failure| CORRECTION_WORKER
    CORRECTION_WORKER --> EVIDENCE_EXTRACTOR
    CORRECTION_WORKER -->|investigation on| INVESTIGATOR
    INTERNAL_GATE -->|unresolvable| ABSTAIN
    INTERNAL_GATE -->|pass| ESCALATION_GATE
    ESCALATION_GATE -->|no| FINAL_DECISION
    ESCALATION_GATE -->|yes| ARBITER
    ARBITER --> ARBITER_SYNTHESIZER
    ARBITER_SYNTHESIZER --> FINAL_DECISION
    ABSTAIN --> ESCALATION_GATE
    FINAL_DECISION --> RESPONSE_COMPOSER
    RESPONSE_COMPOSER --> TONE_LAYER
    TONE_LAYER --> OUTPUT
```

`dendro graph` renders this from the same declaration the executor walks, so the picture
cannot drift from the code. Details in [docs/agent-graph.md](docs/agent-graph.md).

The presentation layer runs only after the factual result is fixed. It may change wording;
it cannot change the taxon, resolution, confidence or requested follow-up photograph.

## What the graph may return

A run returns one of six statuses for each subject in the frame:

| Outcome | Meaning |
| --- | --- |
| `identified` | The evidence supports the claim at the stated level, with high confidence |
| `probable` | Best supported hypothesis, honestly hedged |
| `insufficient_evidence` | Nothing defensible, plus the photograph that would fix it |
| `conflicting_evidence` | Visible evidence contradicts the leading candidate's own card |
| `unsupported_user_claim` | What you said it is does not match what the image shows |
| `knowledge_coverage_gap` | The photographs show diagnostic features the reference cards cannot represent: the gap is in the knowledge base, not in the photograph |

Resolution is one of `family`, `genus`, `species_group`, `species`, `unknown`. **It is never
forced to species.** For bark, genus is the ceiling and low confidence is the cap. The selected
taxon id and display name always identify a taxon at that final resolution; when a card has no
declared identity broad enough for the bound, the result is `unknown`.

If you supplied your own version, it gets its own ruling: `accepted`, `possible`, `doubtful`
or `rejected`. Rejection is deliberately hard to reach — it needs contrary evidence above
bark level and no field context from you.

A confirmed name and a suspected one are never the same field. When the leading candidate has
a reading its own card treats as diagnostic, and only review that code cannot check held the
name back, the verdict stays as it is and the name is reported beside it. The structured
result carries `validated_identity` (the confirmed name, or null) and `visual_hypothesis`
(the unconfirmed one), and the text adds "Unconfirmed hypothesis. Most likely ... — not
confirmed." A hypothesis carries no confidence and is not counted as an answer by
`dendro eval` or `coverage-audit`.

Each result also says which subject it is about (`subject_role`: `target`, `context` or
`unspecified`). A lone subject is the target. When the photographs show several and none is
designated, the answer opens by saying so instead of presenting one of them as the answer.

## Why the boundaries matter

Most photo-identification agents fail the same way: they return a confident species name
from a photograph that could not possibly support one. The graph encodes five
non-negotiable boundaries against that failure.

1. **Observations and inferences are different types.** "Bark flakes lift at thin irregular
   edges" and "this is compatible with Pinus" cannot be stored in the same field. An
   inference must name the observation ids it rests on, and those ids must exist.
2. **Evidence authority is projected before it is used.** Only same-subject image evidence
   can positively support identification. Fruit beats foliage beats bark, but partial or
   low-reliability evidence is capped, and contextual, obscured or unattached evidence cannot
   raise a claim. Inferences inherit the weakest trust of every source observation.
3. **Candidates must earn admission against their own card.** Unknown taxa, cross-subject
   citations and evidence that does not exactly match the proposed taxon's declared features
   are removed. If every candidate fails, the result is an explicit abstention rather than a
   best-effort guess.
4. **Resolution and identity move together.** A species proposal broadened to genus or family
   returns that declared broader id and display name, never the original species name under a
   broader resolution label. Missing broader identity means `unknown`.
5. **The personality layer cannot touch the verdict.** The factual answer is composed first;
   the presentation register is applied afterwards, and a contract check fails the run if the
   taxon, resolution, confidence — or the tone layer's own permission to be sharp — moved.

The last one has teeth: sharpness is a conjunction of conditions computed from the evidence
(a rejected user version, high confidence, foliage-or-better, no restraint findings, no close
alternatives, no field context from the user). Being corrected outranks all of them. Angry,
but not stupid.

Review follows the same boundary. Deterministic findings are adjudicated before model findings,
so a model cannot preempt a check by restating its category. A rerank changes the answer only
when its exact `rerank_candidates` finding is accepted together with a validated same-subject
ranking; recommendations floating elsewhere in a review are inert.

## Quickstart — no API key required

```bash
git clone https://github.com/Dendro-Inspector/Dendro-Inspector.git && cd Dendro-Inspector
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev,images]"                    # 'images' bounds the bytes each call sends

dendro graph                                       # print the executable agent graph
dendro inspect --fake primary-pass --image examples/log.jpg --location "Kyiv Oblast, Ukraine"
dendro eval --suite public                         # run the public conformance suite
pytest                                             # full test suite, offline
```

The `inspect` line replays a recorded scenario, so its evidence comes from a fixture and not
from a model looking at `examples/log.jpg`. After two log lines it prints an answer in the
shape every answer has: a verdict, the evidence it rests on, what stays uncertain, and the
photograph that would settle more.

```text
Assessment. Let us go through it feature by feature.

### Subject: foreground_log_1

**Verdict.** Probable: Pinus (pine) (genus), confidence 70–84/100.

**Evidence:**
- needles.fascicles = two (medium reliability)

**What remains uncertain:**
- season unknown
- No scale reference in frame; needle length cannot be measured.
- img-1: no scale reference in the frame

**Confidence:** 70–84/100

**For a firmer conclusion, photograph:** `cone_photo` — Would add missing organ-level evidence for the leading candidate.

_The verdict stands on the evidence listed, and falls without it._
```

Answers are in English by default, as the domain prompt specifies. Add `--lang uk` for
Ukrainian. You can state your own version and it will be ruled on rather than ignored:

```bash
dendro inspect --image examples/trunk.jpg --claim "дуб" --field-context
```

`--field-context` says you know things the photograph cannot show — foliage out of frame,
the fruit, where the tree was felled. It blocks the system from contradicting you sharply,
because in that situation you have evidence it does not.

A fruit on the lawn or a leaf in your hand is not credited to a tree by default: a
photograph cannot show where it fell from, and several photographs sent together are not
proof that they show one tree. If you picked it up under the tree, say so:

```bash
dendro inspect --image trunk.jpg --image crown.jpg --image nuts.jpg --attest-part 3=1,2
```

`--attest-part PARTS=TREE` states that the loose parts in photographs `PARTS` came from the
tree in photographs `TREE`, by their position among the `--image` options. Such evidence
counts as capped support: it can back an identification, it cannot settle one, and the
answer says which observations were counted on your word.

To challenge a previous result, resubmit the photograph and relevant context with
`--challenge`. API callers set `CaseInput.user_challenges_previous_result=True`. This
requests independent review when there is a claim to review and restrains the tone; it
does not retrieve earlier conversation or assume the earlier answer was wrong. Challenge
intent is no longer guessed from `--text`, in any language.

### Register

The presentation register is a deployment choice, kept separate from the dendrology policy:

```bash
DENDRO_TONE_PROFILE=standard   # default — dry, direct, workplace-safe
DENDRO_TONE_PROFILE=direct     # the author's original register
```

Profiles live in `prompts/personality/` and carry vocabulary only. Switching profile changes
how an answer sounds and can never change what it says — a contract test proves the
decisions are byte-identical across both.

`--fake <scenario>` replays a recorded scenario from `evals/fixtures/` instead of calling a
model. Every test, every evaluation case and the whole CI pipeline run this way: no
credentials, no network, no cost, no flake. The image path does not need to exist in fake
mode — the fixture supplies the evidence, and the missing file is recorded as a limitation.

To use real models, copy `.env.example` to `.env` and set the provider and key:

```bash
DENDRO_PRIMARY_PROVIDER=anthropic   # plan, extract, generate candidates
DENDRO_REVIEWER_PROVIDER=openrouter # three concurrent first-pass reviews
DENDRO_ARBITER_PROVIDER=openai      # independently challenge escalated results
```

`.env` is read at startup; anything already exported in the environment wins over it.

Any role can use `openai`, `anthropic`, `anthropic-sdk`, `gemini`, `nvidia`, `openrouter` or
`ollama`. `anthropic-sdk` calls the Claude API directly (default model `claude-opus-5-5`)
with native structured output, an explicit effort level (`ANTHROPIC_EFFORT`, default `high`)
and server-side refusal fallback (`ANTHROPIC_FALLBACKS=off` to disable). Its key is
`ANTHROPIC_SDK_API_KEY`, or `ANTHROPIC_API_KEY` when no bridge is configured. `anthropic` sends
only what the agent-provider bridge understands, and is what bridge routes keep using.
Every selected model must accept images. Hosted adapters read their own credential variable;
OpenAI and Anthropic use optional SDK extras, Gemini and the OpenAI-compatible
NVIDIA/OpenRouter adapters use direct HTTPS, and Ollama needs no key. Provider-specific
schema translation never relaxes the Pydantic contract used to validate the response. See
[docs/model-roles.md](docs/model-roles.md).

OpenAI, `anthropic-sdk` and the `anthropic` bridge adapter default to Files API uploads:
prepared image bytes are uploaded once per provider/credential scope in a run, including across concurrent reviewers
and different models. Calls reuse file IDs. Run teardown attempts deletion after success,
failure or cancellation; each upload also expires after one hour if cleanup cannot complete.
Standalone adapter users must call `await provider.aclose()` when finished. File IDs are
kept only in memory and never reused across runs. Install or upgrade the optional SDK extras
with `pip install -U '.[openai,anthropic,images]'` (OpenAI 3.51.0+ and Anthropic 2.8.0+).
The `images` extra provides the existing resize/rotation/metadata stripping;
without Pillow, originals may include embedded metadata, as the warning reports.

OpenAI uses Responses with `store=False` and keeps shared policy and labelled images in a
leading message before changing node instructions. Anthropic keeps native Messages and marks
the shared image/policy prefix for caching; changing a native output schema can invalidate it.
File references reduce repeated upload bytes; image tokens still depend on visual processing
and caching. To use inline base64 instead, set `OPENAI_IMAGE_TRANSPORT=inline` or
`ANTHROPIC_IMAGE_TRANSPORT=inline`. OpenAI inline mode uses Chat Completions for compatible
endpoints. Older bridge servers also need inline mode, and so do Azure AI Foundry endpoints,
which refuse an upload that expires after one hour. The bridge accepts Responses,
native Anthropic schemas and prompt schemas, and retains its local request evidence files
after upload references expire or are deleted. See
[the bridge guide](docs/agent-as-provider.md).

Trace `input_tokens` includes cache reads and writes, with `cached_input_tokens` and
`cache_write_input_tokens` recording those subsets where reported. A missing counter is `null`,
not a measured zero, and one named in `incomplete_usage` leaves out an attempt that did not
report it. A call that failed is recorded too, with the kind of error in `failure`. Older
Anthropic traces omitted cache-write tokens from the input total; do not compare their totals
directly with new runs.

## The domain prompt

The dendrology system prompt at `prompts/domain/system-prompt.md` is an **opaque,
user-managed artifact**. This project loads it, hashes it, and passes it to models unchanged
— it never translates, shortens, reformats or "improves" it. A contract test asserts the
bytes reaching the composed prompt equal the bytes on disk, whitespace and line endings
included.

It is also the **primary knowledge source** for everything else here. The evidence hierarchy,
taxon cards, tone gating and public conformance cases are derived from it. When it changes,
those derivations should be revisited — but the file itself is edited only by its owner.

```bash
dendro prompt-info      # prompt/manifest hashes, policy revision and compatibility status
```

The runtime validates `prompts/versions.yaml` before constructing any provider. That manifest
pins policy revision `1.0.0a1`, the canonical domain prompt path and hash, the node-prompt root
and revision, and the exact node-prompt file set and hashes. Composition uses the cached
validated bytes, so a prompt changed after validation cannot silently enter a request.

Replacing the prompt therefore changes its hash, and the manifest has to be re-sealed before
the next run — including when you replace it at its own default path:

```bash
dendro prompt-seal            # dry run: every hash it would change, old -> new
dendro prompt-seal --write    # rewrite the configured manifest, then revalidate
```

Re-sealing attests bytes, not semantic compatibility: it records what is on disk and never
rewrites `schema_version` or `policy_revision`. Whether a changed prompt still means what the
deterministic policy expects is a review, not a hash. The same command re-seals node prompts
under `prompts/nodes/`, whose hashes are pinned by the same manifest.

Point somewhere else only with a matching deployment manifest:

```bash
export DENDRO_DOMAIN_PROMPT_PATH=/path/to/your/prompt.md
export DENDRO_PROMPT_MANIFEST_PATH=/path/to/your/versions.yaml
```

The external manifest is an explicit compatibility attestation, not a mechanical proof that
two natural-language prompts mean the same thing.

The default domain prompt is `prompts/domain/system-prompt.en.md`, an English translation of
the Ukrainian original that keeps it line for line, with every evidence token byte-identical.
The original stays in the repository as the authoritative specification; to run with it:

```bash
export DENDRO_DOMAIN_PROMPT_PATH=prompts/domain/system-prompt.md
export DENDRO_PROMPT_MANIFEST_PATH=prompts/versions.uk.yaml
```

A missing file, path mismatch, hash mismatch or incompatible policy revision is a loud
`PromptPolicyError`, never a silent default. Prompt and manifest hashes appear in every
execution trace, tying an answer to the exact admitted bundle.

## Documentation

| Document | Covers |
| --- | --- |
| [docs/architecture.md](docs/architecture.md) | Contracts, layering, why taxon cards are data |
| [docs/agent-graph.md](docs/agent-graph.md) | Node responsibilities, routing, retry and stop conditions |
| [docs/model-roles.md](docs/model-roles.md) | Primary vs arbiter, escalation policy |
| [docs/agent-as-provider.md](docs/agent-as-provider.md) | Live multimodal adapter testing through the local bridge |
| [docs/evaluation.md](docs/evaluation.md) | Public conformance cases, metrics, how to add one |
| [docs/review-pipeline.md](docs/review-pipeline.md) | Finding admissibility and reason codes |
| [docs/regional-packs.md](docs/regional-packs.md) | Regional priors and how they are constrained |
| [docs/human-review.md](docs/human-review.md) | Exporting a case for a specialist and recording their answers |
| [docs/dataset-policy.md](docs/dataset-policy.md) | Placeholder content, images, licensing, PII |
| [SECURITY.md](SECURITY.md) | Vulnerability reporting and prompt-injection handling |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Setup, gates, PR expectations |
| [AGENTS.md](AGENTS.md) | Rules for humans and coding agents working in this repo |

## How it is evaluated

Changes are decided by measurement, at levels that answer different questions:

| Level | Runs on | Question it answers | Where it runs |
| --- | --- | --- | --- |
| Conformance suite, `dendro eval --suite public` | Hand-built cases replayed from recorded provider responses | Does the machinery follow its contracts, and does any claim outrun its evidence tier? | CI, on every pull request and every push to `main` |
| Offline replay, `dendro coverage-audit --replay` | Traces of earlier live runs | What would another policy have answered on the same evidence, with no model call? | Locally, on your own traces |
| Loss audit, `dendro loss-audit` | The same traces, without labels | Where did a hypothesis or a piece of evidence drop out? | Locally, on your own traces |
| [Paired comparison](docs/evaluation.md#compare-two-stored-graph-runs), `dendro compare-runs` | Two saved graph runs and shared labels | Which cases gained or lost a correct name, and how did errors and costs change? | Locally, offline |
| Labelled live runs, `dendro coverage-audit --labels` | Real photographs with a reference genus | How often is the name right, wrong, broader than the label, or missing? | Locally; the maintainers' photographs are not redistributable |

The first is a conformance and regression suite, not an accuracy benchmark: its cases are
synthetic by design, and a green run says nothing about real photographs. The loss audit says
where to look, not whether an answer was right. Offline replay and labelled runs are how a
change in behaviour is judged. Experimental policies ship off by default, so they can
be compared with the released behaviour on recorded runs first.

One level is missing. No independent held-out set exists yet. `dendro heldout-check`
validates one (no photograph shared with development, no tree labelled with two genera, the
state of specialist review), but the set has not been assembled. Until it is, every figure
from real photographs is in-sample. Details in [docs/evaluation.md](docs/evaluation.md).

## Status

Research preview, not a production system. This is pre-release 1.0.0-alpha.1 (package
version `1.0.0a1`): an engineering baseline, not a release candidate. What it adds since
0.9.0 is in [CHANGELOG.md](CHANGELOG.md): unconfirmed hypotheses, subject roles, specialist
review packages, evidence history with replay, a spend limit for one inspection, and
several experiments that are off by default. What has to be shown before 1.0.0 is fixed in
advance in [docs/specs/v1-heldout-protocol.md](docs/specs/v1-heldout-protocol.md). The
graph runs end to end through OpenAI, Anthropic, Gemini, NVIDIA, OpenRouter and Ollama
adapters; live calls can be exercised without an SDK client through the agent-as-provider
bridge. Provider adapters are integration boundaries rather than hardened clients.

What is established and what is not:

| Claim | Supported? |
| --- | --- |
| Specification conformance against the domain prompt | yes |
| Architectural behaviour under the declared contracts | yes |
| Regression protection against silent drift | yes |
| Calibration policy — no claim outruns its evidence tier | yes |
| **Identification accuracy on real photographs** | **no — measured only in-sample, below** |

### What has been measured on real photographs

The set is the maintainers' own photographs: 41 inspection units (250 photographs) of seven
common genera, 16 of the units pine, each labelled with the genus its owner recorded. The
reference cards were developed with these photographs at hand, so every figure below is
in-sample. They describe these units and are not an accuracy estimate.

On 2026-11-14 one model (`gpt-5-mini`) was run on all 41 units twice: alone, and in every
role of the graph under the released review policy.

| Arm | Correct genus | Wrong genus | Family only | No name | Run failed |
| --- | --- | --- | --- | --- | --- |
| Model alone, one structured call | 38 | 2 | 0 | 0 | 1 |
| Graph | 18 | 1 | 7 | 14 | 1 |

On these units the graph named the right genus 20 times fewer than the model it is built on.
The two units the model alone got wrong, an alder and a pile of beech firewood, are units the
graph gave no name; the graph's one wrong name was a tree in the background. The graph also
cost more: 7.9 model calls, 196,000 input tokens and 141 seconds per unit, against one call,
13,000 input tokens and 43 seconds.

Part of that gap is names that review withdraws on a reviewer's recommendation alone. The
experimental `DENDRO_REVIEW_AUTHORITY=evidence_bound` policy targets them: under it a
recommended level lowers a claim only through a finding code can check. It was measured on
2026-11-16 in two ways, both on units from the same set:

- Replaying the recorded reviews, for the 25 units whose records can be replayed and that
  have one gradable subject: 19 correct genus names against 13 under the released policy,
  and no wrong name under either.
- A fresh run of 8 units that had no genus name under the released policy: 6 named correctly,
  2 still unnamed, none named wrongly.

It is off by default.

What these runs do not show: anything about photographs outside this set, anything about a
taxon that has no card (every unit here is a genus the cards cover), or how much one run
differs from the next (each figure is a single run). A held-out set is the next measurement
([docs/evaluation.md](docs/evaluation.md#the-held-out-set)), compared with the model alone
under rules fixed before any result is read
([docs/specs/v1-heldout-protocol.md](docs/specs/v1-heldout-protocol.md)).

Intentionally deferred items are listed in [CHANGELOG.md](CHANGELOG.md).

## License

[Apache-2.0](LICENSE). See [NOTICE](NOTICE) for attribution and for the status of the
domain prompt and knowledge cards.
