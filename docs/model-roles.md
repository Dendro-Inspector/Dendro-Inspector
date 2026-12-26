# Model roles and escalation

- **Status:** Current
- **Owner:** Dendro Inspector maintainers
- **Date:** 2026-09-06
- **Last-verified:** 2026-12-26

Three logical roles. Business logic names only these; which vendor and model satisfies each is
configuration.

## `primary`

Plans, inspects the image, extracts evidence, and generates candidates. Needs strong
multimodal grounding and reliable structured output.

```bash
DENDRO_PRIMARY_PROVIDER=anthropic
DENDRO_PRIMARY_MODEL=claude-opus-5
```

## `reviewer`

Runs the botanical, confusion and confidence reviews concurrently. The three nodes are
independent tasks over the same evidence, but a gateway may satisfy them from a pool of
equivalent transports. Needs vision and reliable `ReviewResult` output.

```bash
DENDRO_REVIEWER_PROVIDER=openrouter
DENDRO_REVIEWER_MODEL=stealth/ox-alpha
```

For compatibility, an `AppConfig` constructed with only the released `primary` and
`arbiter` entries uses `primary` for review. `load_config()` always materializes all three
roles; when reviewer environment variables are omitted, it inherits the primary adapter and
model. The fallback lives only in `AppConfig.provider_for()`.

## `arbiter`

Independently challenges a disputed or high-risk result: identifies unsupported claims,
finds overlooked alternatives, assesses overconfidence, and recommends the highest
defensible taxonomic level.

```bash
DENDRO_ARBITER_PROVIDER=openai
DENDRO_ARBITER_MODEL=gpt-5.6-sol
```

**Bind the arbiter to a different model family than the primary.** Two instances of the same
model share failure modes, and a model that agrees with itself is not a second opinion — it
is the same opinion, billed twice.

## Ox factory profile

The local agent-provider bridge exposes `claude-main` for the primary role, backed by the
authenticated Claude Code `opus` alias. It exposes `ox-factory` for the reviewer role,
backed by OpenCode Zen, direct OpenRouter and the authenticated Cline gateway. The three
reviewer nodes arrive concurrently; each call is claimed by the first available Ox worker.
Those workers are transport alternatives for one Ox model family, not three independent
votes. Provider diversity improves availability; it does not create epistemic diversity.

Escalation uses the separate `sol-judge` route backed by Codex `gpt-5.6-sol`. The graph sees
the canonical `primary`, `reviewer` and `arbiter` roles, while deterministic synthesis and
final decision still own every admissibility and claim-inflation decision. Setup and verified
route details live in
[agent-as-provider.md](agent-as-provider.md), the canonical bridge workflow.

## Adapter matrix

| Adapter | Credential | Transport and structured-output dialect |
| --- | --- | --- |
| `openai` | `OPENAI_API_KEY` | Optional OpenAI SDK; native `json_schema` response format |
| `anthropic` | `ANTHROPIC_API_KEY` | Optional Anthropic SDK; Messages API with schema in the prompt and Pydantic validation |
| `gemini` | `GEMINI_API_KEY`, or `GOOGLE_ACCESS_TOKEN` on a Vertex `GEMINI_ENDPOINT` | Direct HTTPS; native `responseSchema` after compatibility translation |
| `nvidia` | `NVIDIA_API_KEY` | Direct HTTPS; OpenAI-compatible chat-completions dialect |
| `openrouter` | `OPENROUTER_API_KEY` | Direct HTTPS; OpenAI-compatible chat-completions dialect |
| `ollama` | none | Local HTTP; Ollama schema format after compatibility translation |

All three logical roles accept any adapter in this table. The selected model must support image
input; a text-only model cannot serve even a reviewer because every model call receives the
case photographs. The `fake` adapter is reserved for deterministic tests and evaluations.

## Gemini

```bash
DENDRO_PRIMARY_PROVIDER=gemini
DENDRO_PRIMARY_MODEL=gemini-3.6-flash   # the adapter's default
```

Reads `GEMINI_API_KEY`, over plain HTTPS with no SDK. Structured output uses the API's
native `responseSchema`.

The same models are served through Vertex as well, and that host authenticates with a bearer
token rather than an API key. Point `GEMINI_ENDPOINT` at the Vertex publisher path and set
`GOOGLE_ACCESS_TOKEN`; a token wins over the API key when both are present, and a Vertex
endpoint with no token fails before the request instead of after it with a `401` that reads
like a bad key. `GEMINI_THINKING_LEVEL` passes a thinking budget through unvalidated — the API
rejects an unknown level by name. Reported usage counts hidden reasoning tokens as output,
with `reasoning_output_tokens` carrying the split. `.env.example` documents each setting.

**Pro models are not on the free tier.** Verified 2026-07-27 against a free-tier key:
`gemini-3.1-pro-preview`, `gemini-3-pro-preview`, `gemini-2.5-pro` and `gemini-pro-latest`
all return `429` with `limit: 0` — a billing state, not a rate limit, so retrying never
clears it. `gemini-3.6-flash`, `gemini-3.5-flash` and `gemini-2.5-flash` serve requests.
Because a quota `429` is not a bad credential, the adapter reports it as a plain
`ProviderError`; only `401`/`403` accuse the key.

## NVIDIA NIM

```bash
DENDRO_PRIMARY_PROVIDER=nvidia
DENDRO_PRIMARY_MODEL=nvidia/nemotron-3-nano-omni-30b-a3b-reasoning   # the adapter's default
```

Reads `NVIDIA_API_KEY`. NIM speaks the OpenAI chat-completions dialect, so the adapter is
written against that dialect rather than the vendor: `NVIDIA_BASE_URL` repoints it at any
OpenAI-compatible server — a self-hosted NIM, vLLM — with no code change.

**The model must accept images.** Measured 2026-07-27 against `integrate.api.nvidia.com`
on a single photograph:

| Model | Image | `json_schema` |
|---|---|---|
| `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` | yes | clean |
| `google/gemma-4-31b-it` | yes | clean |
| `meta/llama-3.2-90b-vision-instruct` | yes | clean |
| `nvidia/nemotron-nano-12b-v2-vl` | yes | valid, padded with trailing newlines |
| `meta/llama-3.2-11b-vision-instruct` | yes | ignored — returns prose |
| `nvidia/nemotron-3-super-120b-a12b` | **no** — `500 multimodal processing is not enabled` | reasoning prose |

A text-only model cannot serve any role here, because every node call carries the
photograph. The adapter turns that `500` into a named error rather than a generic failure.
Transient `500`/`503` from the shared endpoint are retried twice — an `EngineCore` 500 was
observed on a request that succeeded unchanged moments later.

The `omni` member of the `nemotron-3` family is the default because latency separated the
clean ones: on one photograph it answered in 3.9 s where `google/gemma-4-31b-it` and
`meta/llama-3.2-90b-vision-instruct` both exceeded 300 s on the shared endpoint. Its
text-only siblings — `nemotron-3-super-120b-a12b`, `nemotron-3-nano-30b-a3b` — cannot serve
any role here.

## Schema dialects

Neither Gemini nor Ollama accepts the JSON Schema Pydantic emits. `providers/schema_compat.py`
translates it per target, and the translation is never a relaxation — the response is always
validated by the original model, so a constraint dropped from the request is still enforced
on the answer.

| Target | Changed in the request | Why |
|---|---|---|
| Gemini | `$ref`/`$defs` inlined; `additionalProperties` and length bounds dropped; patterns normalized | `responseSchema` is an OpenAPI 3.0 subset |
| NVIDIA / OpenAI-compatible | patterns normalized | the server constrains decoding with its own grammar engine |
| Ollama | `pattern` dropped | llama.cpp's GBNF converter rejects an escaped hyphen in a character class — see below |

To check a translation against a host that refuses the untranslated form, without a vendor
account, see [agent-as-provider.md](agent-as-provider.md).

**Pattern normalization exists because of a silent failure, not a loud one.** Pydantic emits
`[a-z0-9_\-]`. Asked for a token matching it, Gemini returns `F1` — the schema is accepted
and the constraint ignored. Written `[a-z0-9_-]` the same request returns `f1`. Ollama
rejects the first form outright. `normalize_pattern` moves the hyphen to the end of the
class rather than merely unescaping it, because `[a\-z]` unescaped in place becomes the
range `a-z`; a test asserts the rewritten pattern matches exactly the same strings.

## Local models via Ollama

For offline or credential-free runs, any role can be bound to a locally hosted model
through the `ollama` adapter. It needs no API key and no SDK — it talks to a running
`ollama serve` over plain HTTP — but it is only as reliable as the local model's
structured-output following, which is generally weaker than the hosted frontier models
above. The adapter requests every call at `temperature: 0`.

The model **must be vision-capable**: every node call carries images, and a text-only
model ignores them silently rather than failing, which surfaces as a confidently wrong
identification rather than an error. The default is `gemma4:e4b` — multimodal, edge-sized,
128K context.

```bash
ollama pull gemma4:e4b
DENDRO_PRIMARY_PROVIDER=ollama
DENDRO_PRIMARY_MODEL=gemma4:e4b
```

Other multimodal options in the same range: `gemma4:e2b` (smaller), `gemma4:12b` (larger,
256K context), or the `qwen3-vl` line. Pick the `-instruct` variant over `-thinking` where
both exist — reasoning tokens fight the schema constraint.

`OLLAMA_HOST` overrides the default `http://localhost:11434` if the server listens
elsewhere.

### The grammar constraint

Ollama compiles the requested schema into a GBNF grammar before sampling, and its converter
accepts less than JSON Schema allows. Measured on Ollama 0.32.4 with `gemma4:e4b` and
`gemma3:4b`: a character class holding an escaped hyphen — `[a-z0-9_\-]`, exactly what
Pydantic emits for `Identifier` and `ValueToken` — is answered with
`400 failed to parse grammar`, while `[a-z0-9_-]` compiles. Small output caps hide it,
because the failure needs a generation budget above roughly 256 tokens to surface, so a
short smoke test passes and the real call does not.

`to_ollama_schema` therefore drops `pattern` outright rather than tracking which escapes
today's converter tolerates — upstream has a family of these, including PCRE shorthands and
large `maxLength` bounds. Structure, types, enums and required fields still constrain the
grammar; the regex is enforced where it always was, in validation.

The practical consequence is that a local model is free to answer `feature: "Log Data
Presence"` where the contract wants `bark.peeling`, and it will — that exact response came
back from `gemma4:e4b`. Validation rejects it and the repair retry returns the error to the
model. Budget for that: local runs spend more attempts per node than hosted ones.

## What the arbiter receives

Original images, original user context, the evidence packet, the candidate set, the stored
deterministic provisional verdict, and the relevant taxon and comparison cards. The
escalation gate computes that verdict before deciding to call the arbiter; the projection
fails closed if it is absent.

**It never receives the primary model's private reasoning.** This is structural, not a
policy: the system stores no hidden chain-of-thought anywhere, so there is nothing to pass
on. What it cannot see, it cannot be anchored by.

## What the arbiter can and cannot do

It returns **structured findings only**. It cannot write the answer.

To change the ranking it must supply `recommended_candidates` **in the same `ReviewResult`**
as a finding with `required_action: rerank_candidates`, for the same unambiguous subject. The
ranking passes the shared candidate validator, and `proposed_taxon`, when present, must survive.
A recommendation without that exact admitted finding changes nothing; a finding without a
validated recommendation changes nothing.

Synthesis stores the accepted finding and validated ranking together as `AdmittedRerank`.
Final decision consumes only that artifact, never raw recommendations. One unambiguous arbiter
rerank takes precedence over internal reranks; conflicting arbiter rankings preserve the
current order rather than choosing arbitrarily.

Its findings then go through `adjudicate()` — the *same* function the internal reviewers
face, with deterministic findings adjudicated first. A second model does not get a lower bar
because it is expensive or because it disagreed confidently. See
[`docs/review-pipeline.md`](review-pipeline.md).

## Escalation policy

Fully configurable via `EscalationPolicy`. Every trigger is individually switchable, so an
operator can tune cost against risk without editing code, and so evaluation can measure
escalation precision and recall.

### Triggers

| Trigger | Hard? | Why |
| --- | --- | --- |
| `species_level_proposed` | yes | The claim most likely to be wrong and most likely to be believed |
| `possible_multiple_taxa` | yes | Averaging two subjects into one answer is a silent, plausible error |
| `user_challenged_result` | yes | The caller explicitly requests reconsideration of a previous result |
| `instruction_like_content_detected` | yes | A warning signal requests a second look, without asserting an attack occurred |
| `unresolved_contradiction` | yes | A critical finding survived adjudication |
| `high_confidence_proposed` | no | A reviewer recommends high or the deterministic provisional verdict is high |
| `leading_candidates_close` | no | The ranking is doing work the evidence may not support |
| `reviewer_disagreement` | no | Reviewer recommendations or admitted reranks conflict |
| `critical_finding` | no | An accepted reviewer finding has critical severity |
| `escalation_provenance_unknown` | no | Compatibility fallback for an external/legacy synthesis that set only the combined flag |
| `bark_colour_dependence` | no | The single most common overweighted feature |
| `bark_only_input` | no | Structurally the weakest input class |
| `forced_by_configuration` | yes | Explicit operator override |
| `review_every_decision` | yes | Operator switch `review_every_decision` (env `DENDRO_ARBITER_EVERY_DECISION`): the arbiter reviews every provisional verdict that reaches this gate, and the `already_abstaining` suppressor no longer applies. The arbiter still only proposes findings; admissibility and the final decision stay in code. Off by default, so evaluation keeps measuring escalation precision. Temporary: to be narrowed to targeted triggers. |

### Selective arbitration (experimental)

`EscalationPolicy.selective_arbitration` (env `DENDRO_SELECTIVE_ARBITRATION`), off by
default. When on, only `escalation_gate.SELECTIVE_TRIGGERS` can call the arbiter: every hard
trigger above except `review_every_decision`, plus `high_confidence_proposed` and
`leading_candidates_close`. The other triggers are still recorded in the trace's
`escalation_reasons`; when they are all that fired, `escalation_suppressed_by` is
`selective_arbitration`. `review_every_decision` is ignored, so `already_abstaining` applies
again. Precedence among the selected triggers is as below.

Why these: over 1,450 arbitrated live cases (2026-11-12 to 16) the arbiter changed the
provisional taxon, level or confidence 20 times. No trigger predicted a change much better
than another (1-3% each). `reviewer_disagreement` fired in 72% of the cases, and
`bark_only_input` and `bark_colour_dependence` describe input the evidence hierarchy already
caps. The selected set would have arbitrated 61% of those cases, used 64% of the arbiter's
tokens, and seen 17 of the 20 changes; the 3 it misses were low-confidence answers the
arbiter re-named, none an overclaim. Whether those changes were right needs labelled
photographs; this is a cost measurement, not an accuracy one.

Offline replay cannot evaluate it: a recorded arbiter response that the policy no longer
requests makes recorded-review replay unavailable. Compare it on live runs.

### Suppressors

**Blocking** — overrides hard triggers when enabled:

* `already_abstaining` — every subject is abstained (not applied while
  `review_every_decision` is on). Partial abstention leaves unaffected
  subjects eligible for arbitration. Only a grounded finding abstains before this gate; an
  uncited model `critical` + `abstain` leaves its subjects eligible, so this suppressor cannot
  be reached on a model's word alone. See
  [`docs/review-pipeline.md`](review-pipeline.md#an-abstention-needs-a-basis-or-a-second-opinion).

* `spend_limit_reached` — the inspection's spend limit leaves no room for the call
  (`DENDRO_MAX_MODEL_CALLS`, `DENDRO_MAX_TOKENS`; unset by default). Applied after the
  decision above, so the reasons that asked for the arbiter stay recorded. The answer is
  the provisional verdict and says the review was not run. See
  [`docs/agent-graph.md`](agent-graph.md#spend-limit).

Insufficient evidence never reaches this gate: the quality branch routes directly to the
photo planner. The old `suppress_when_insufficient_evidence` field is deprecated and ignored,
retained only so existing configurations still load. The routing contract and end-to-end
tests, not a second policy knob, own that short circuit.

**Cost** — these trade risk for money and are overridden by any hard trigger:

* `broad_and_low_risk` — a clean genus-or-broader result across all subjects, with no
  high-confidence provisional verdict.
* `clean_review_and_modest_confidence` — no accepted findings and no high-confidence
  provisional verdict.

### Precedence

```text
policy disabled        -> no
blocking suppressor    -> no
hard trigger           -> YES        (cost suppressors cannot override this)
cost suppressor        -> no
any remaining trigger  -> yes
```

The hard-trigger tier exists because of a specific failure: a two-log photograph produced a
clean, broad, cheap-looking result, and `broad_and_low_risk` suppressed the escalation that
the mixed-taxa flag had correctly requested. A cost suppressor must never talk the gate out
of a safety trigger. Regression-tested in
`tests/unit/test_escalation_gate.py::TestPrecedence`.

## Adaptive routing (experimental)

`GraphConfig.adaptive_routing` (env `DENDRO_ADAPTIVE_ROUTING`) decides which of the three
internal reviewer models a case needs. It is `off` by default. The arbiter is not part of
it: whether the arbiter runs stays with the escalation policy above.

| Mode | What happens |
| --- | --- |
| `off` | The gate does not run. All three reviewer models see every case. |
| `shadow` | The gate derives a review plan and records it in the trace's `routing_history`. The full review runs and each reviewer gets the context it would have had. No model call is added or removed. |
| `enabled` | The graph follows the plan: only the reviewer models it names are called. |

The gate (`nodes/adaptive_gate.py`) calls no model. It computes every reviewer's
code-raised findings, adjudicates them, composes the verdict they leave standing, and
chooses a route:

| Route | When | Reviewer models called |
| --- | --- | --- |
| `full_review` | A case rule fails, or every reviewer has an open question | all three |
| `request_photos` | The case rules hold and nothing was admitted for the subject | none |
| `fast_path` | The case rules and the fast-path rules all hold, and `adaptive_fast_path` is on | none |
| `targeted_review` | Otherwise | those with an open question |

**Case rules.** One failure keeps the full review:

- the evidence packet, the quality report and the guard report exist;
- it is the first review round (a correction round is always reviewed in full);
- there is no user claim and no challenge to an earlier result;
- no instruction-like content was detected;
- the packet has exactly one subject;
- neither the planner nor the extractor expects several taxa;
- no evidence is unattached and no verdict is attachment-sensitive;
- there is no open-world candidate;
- no candidate is proposed at species level.

**Fast-path rules.** All of these must hold as well:

- code alone names a genus, `identified` or `probable`, at high confidence;
- the leader has discriminating support;
- no evidence is recorded against the leader, by the proposal or by its card;
- the two leaders are at least one strength step apart;
- no accepted code-raised finding asks for anything;
- no trusted observation falls outside the card vocabulary;
- the result does not depend on colour.

`GraphConfig.adaptive_fast_path` (env `DENDRO_ADAPTIVE_FAST_PATH`) is a separate switch, off
by default. With it off, a case that meets every rule goes to the confidence reviewer alone.
`fast_path_eligible` is recorded either way, so eligibility can be counted before the switch
is used. A photograph that could not be read is not a rule: no reviewer sees it either.

**Questions.** A targeted plan calls a reviewer for a stated reason and tells it so, in a
"Review questions" section of its context:

| Reviewer | Code | Asked when |
| --- | --- | --- |
| botanical | `contradiction_against_leader` | Evidence is recorded against the leader |
| confusion | `leaders_not_separated` | The two leaders are less than one strength step apart |
| confusion | `declared_look_alike_open` | Code found a card-declared look-alike that trusted evidence has not ruled out |
| confusion | `leader_not_established` | Code could not name the leader |
| confidence | `claim_strength` | Code named a taxon |

The rest of the reviewer's context is unchanged: the whole evidence packet, every candidate
and every photograph. Narrowing what a reviewer sees would be a separate change.

**What a skipped call cannot skip.** Each reviewer node raises findings in code as well as
asking a model (see [review pipeline](review-pipeline.md#reviewers)). For every reviewer a
plan does not call, the gate files those findings as a review with no recommended level,
recorded with `model_called: false`. Adjudication, abstention, the escalation gate and the
final decision therefore apply the same code-raised findings on every route. Such a review
is not a reviewer's judgement, and it takes no part in the reviewer-disagreement signal.

**What it can change.** In `enabled` mode a reviewer model that is not called cannot raise a
finding, recommend a lower level or propose a rerank. A recommendation with nothing behind
it can no longer lower a supported name, and a contradiction only that reviewer would have
noticed is missed. `request_photos` gives up the chance that a reviewer proposes a
candidate the generator did not. `shadow` changes no answer.

**Measured so far: nothing.** The rules are a first, deliberately narrow reading of when a
reviewer model is unlikely to change the answer. How often each route occurs, how many
calls it saves and whether answers get better or worse are all unknown. Measure in this
order, and do not enable it on a deployment before the last step:

1. Offline, on stored records that carry recorded reviews, replay the same records with and
   without the plan and score both against the same labels. See
   [evaluation](evaluation.md#replay-under-a-review-plan).
2. `shadow` on live runs, to count routes and failed rules at no extra model cost.
3. A held-out set ([evaluation](evaluation.md#the-held-out-set)), with the wrong-name rate
   compared between the full review and the plan.

## Adaptive investigation (experimental)

The released graph reads the photographs once, before any hypothesis exists. Everything after
that argues about the same list of readings. `GraphConfig.investigation` (env
`DENDRO_INVESTIGATION`) lets hypotheses send the graph back to the photographs with a
question. It is `off` by default.

| Mode | What happens |
| --- | --- |
| `off` | Neither node runs. Every prompt and call is as released. |
| `shadow` | One round is run and recorded in the trace's `investigations`. Evidence, reviews and answer are as released, also when one of its calls fails. Costs up to two model calls. Not run under a spend limit or a deadline, where those calls could displace a later stage or take the time the answer needs. |
| `enabled` | What the looks found is merged into the evidence, and quality, candidates and reviews are derived from it. A correction retry looks again instead of extracting everything anew. |

`DENDRO_INVESTIGATION_ROUNDS` (default 2, at most 3) bounds the rounds and
`DENDRO_INVESTIGATION_MAX_CHECKS` (default 4, at most 8) the looks in one.

**One round.**

1. Code states the open differential from the evidence and the cards
   (`knowledge/differential.py`): every hypothesis with the readings that distinguish it, fit
   it or contradict it, cards the evidence opens and nobody proposed included; features that
   would separate them and are unread; how many photographs stand behind each reading that
   matters; readings that cannot describe one tree; photographs nothing was read from.
   Questions about organs seen in a photograph come first. A leaf whose shape is unresolved
   can prompt a closer look. A leaf mentioned only by the uploader or reported out of frame
   cannot give that photograph priority. Agreement counts each photograph once and requires
   a trusted reading on it.
2. The **investigator** sees that board and the photographs, and decides. It may take up an
   open question, ask something the board does not list, test the leader's own evidence,
   raise an alternative, or stop. There is no order or quota to satisfy.
3. Code refuses a check that names an unknown subject or photograph, repeats a question that
   was answered, asks again what was already read without saying it is a second look, or names
   a taxon.
4. The **probe** gets the photograph, a close-up when available and the full vocabulary
   for the feature. It sees no earlier readings, hypotheses, caption or user text.
   Code checks feature paths, regions and subject descriptions for singular and plural
   names from the cards and all investigation rounds. For a comparison view, a photograph
   of loose parts the uploader attributed to a tree needs independent visible evidence of
   that tree. Without a suitable reference, the probe gets only the view under review.
5. Code merges the results (`knowledge/evidence_ledger.py`) and records one entry per look.

| What the look found | What happens to the evidence |
| --- | --- |
| A feature nobody had read there | One new observation, under the same trust rules as any other |
| The same value again | Nothing. One photograph agreeing with itself is not a second witness |
| A declared narrower value | Code keeps the detail only if it stays within the original trust level and agrees with every other reading of that feature in the photograph, including those of the same round and of loose parts covered by the same statement; otherwise nothing |
| A different value | Both stay in the packet and neither supports anything; the answer says so |
| The part is not attached, or it is another tree | The reading no longer supports anything, or counts on the uploader's word if they vouched for the part |
| Either of these two, of a reading that ruled a tree out | That tree stays ruled out, whatever else is disputed |
| It cannot tell, or cannot tell whose it is | Nothing, unless the uploader has said whose part it is |

**What stays the same.** The board, the plan and a raised alternative are not evidence. A
name still needs a trusted, distinguishing reading on its card; confidence caps, reviewer
findings, escalation and abstention apply unchanged, because new evidence re-enters the graph
at the quality gate. A look can lower trust in an earlier reading and never raise it. It takes
away support, not an objection: the caller that chooses the looks knows the hypotheses, and
must not be able to clear one by having the evidence against it read again. What
the uploader vouched for is not taken away by a close view that cannot show the tree. Their
word covers the parts in that photograph and not a trunk behind them, whether or not the
extraction could read them: what a look makes out there counts for the tree they named, with
the same cap. The tree and its loose part are one witness, so two looks that disagree about
it support nothing, whichever of the two was asked about. Code settles rechecks of the
tree's own reading first. If both looks give compatible first readings of a part, it keeps
the clearer reading and any compatible detail once. The ledger and observation IDs still
follow the order of the accepted checks.

A detail read more closely counts once per region: that of the reading the look was pointed
at, however the check words it. A check that names the region of another reading has looked
there too. Within a round the lower level of trust is kept, whichever check came first. What
the extraction or an earlier round read there stands, so another look cannot raise it. A part
nobody could place on the tree does not displace the same detail seen on it. Different
regions, such as the base and the top of a trunk, can still support separate readings.

A part that a look sees on the tree itself counts as it would without their word. Where
somebody else's part is in the photograph too, their word does not say whose part a look
saw that could not tell.

**What it can change for the worse.** Every look is another chance of a misreading, and a
misread distinguishing feature can earn a wrong name that the released graph would have
withheld. A false disagreement can withdraw a right one. The investigator chooses where to
look knowing the hypotheses, so a one-sided choice of looks is possible even though each look
is blind.

**Measured so far: nothing about accuracy.** No live run has been made. What was measured,
what it does not show and how to compare the arms on held-out photographs are in
[`docs/specs/adaptive-investigation.md`](specs/adaptive-investigation.md). Do not enable it on
a deployment before that comparison.

## Cost

The arbiter roughly doubles model cost on escalated cases. The public conformance suite is
deliberately weighted toward hard cases, so its escalation rate is not a production cost
forecast. Current cases and coverage are documented in [evaluation](evaluation.md). Tune
with:

```python
EscalationPolicy(
    on_close_leading_candidates=False,  # the most frequent soft trigger
    on_bark_colour_dependence=False,  # if your inputs are mostly bark
)
```

Measure the effect with `dendro eval --suite public`: `escalation_precision`,
`escalation_recall` and `unnecessary_arbiter_call_rate` are all reported.

Do not disable the hard triggers to save money. They exist for the cases where a wrong
answer is both most likely and most costly.

## Adding a provider

1. implement the `ModelProvider` Protocol in `providers/` (lazy-import the SDK);
2. add a value to the `Adapter` enum;
3. add a branch to `providers/registry.py:build_provider`.

Nodes need no change. `assert_never` in the registry's match statement makes a forgotten
branch a type error rather than a runtime surprise.

## Implementation references

- [`src/dendro_inspector/config.py`](../src/dendro_inspector/config.py) — `Role`, `EscalationPolicy`
- [`src/dendro_inspector/nodes/escalation_gate.py`](../src/dendro_inspector/nodes/escalation_gate.py)
- [`src/dendro_inspector/nodes/adaptive_gate.py`](../src/dendro_inspector/nodes/adaptive_gate.py),
  [`src/dendro_inspector/schemas/routing.py`](../src/dendro_inspector/schemas/routing.py) —
  the review plan and its record
- [`src/dendro_inspector/providers/`](../src/dendro_inspector/providers)
- [`prompts/nodes/arbiter.md`](../prompts/nodes/arbiter.md)
