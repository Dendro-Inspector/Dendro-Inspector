# Architecture

- **Status:** Current
- **Owner:** Dendro Inspector maintainers
- **Date:** 2026-09-06
- **Last-verified:** 2026-12-24

## The problem this shape solves

A multimodal model asked "what tree is this?" will almost always answer with a species. It
will do so from a bark close-up taken in warm light with no scale reference, which is a
photograph that cannot support a species-level claim from anyone. The model is not lying —
it has no mechanism for distinguishing "I can see this" from "this is the sort of thing that
usually goes with what I can see".

So the architecture supplies that mechanism, in three layers, none of which is a prompt.

## Layering

```text
contracts   (schemas/)      what can be said at all
knowledge   (knowledge/)    what counts as evidence for what
graph       (graph/, nodes/) who says it, in what order, and who checks
```

Dependencies point one way: `schemas` knows nothing; `knowledge` depends on `schemas`;
`nodes` depend on both plus `providers` and the graph's state/context contracts. Node modules
also share deterministic policy helpers, including final-decision composition and review
admission; the registry binds their executable entrypoints.

## Contracts

Every contract inherits `schemas/base.py:Contract` — frozen, `extra="forbid"`. Contract
attributes cannot be reassigned, and invented fields fail validation. Frozen models do not
deep-freeze nested dictionaries: nodes must treat those as read-only. `GraphState.evolve`
reconstructs and revalidates the state returned by a node.

Three constrained string types do most of the work:

| Type | Pattern | Purpose |
| --- | --- | --- |
| `FeaturePath` | `bark.flake_geometry` | namespaced, machine-comparable |
| `ValueToken` | `thin_irregular_edge_lifting` | a token, never a sentence |
| `Identifier` | `foreground_log_1` | a stable id |

`"This is Pinus because the bark is red"` cannot be stored as an observation value. Not
"should not" — the contract rejects it. That single constraint is what forces prose out of
the evidence layer and into the fields where prose belongs (`notes`, `summary`, and the
human-readable response).

### Observation vs inference

The distinction the whole system rests on:

```python
Observation(
    feature="bark.flake_geometry",
    value="thin_irregular_edge_lifting",
    visibility="clear",
    reliability="medium",
)  # something visible

Inference(
    claim="morphology_is_compatible_with_pinus", derived_from=("obs-1", "obs-2"), strength="medium"
)  # a claim about it
```

They are separate types, so an inference cannot occupy an observation's slot.
`derived_from` ids must exist in the same packet — enforced by a model validator, so an
inference with no observable basis cannot be constructed.

Extraction also binds observation, subject and image-limitation references to the IDs of
images passed to that provider call. An unknown or skipped image reference fails structured
validation and uses the existing repair budget; exhaustion raises a provider protocol error.
The input contract rejects duplicate image IDs. Explicit fake-provider replay may reference
declared synthetic fixture images without local photograph bytes, but cannot invent an
undeclared ID. This checks provenance, not whether a model perceived the photograph correctly.

### Not visible is not absent

`Visibility.NOT_VISIBLE` means the structure could not be resolved.
`EvidencePacket.absent_features` means it is judged genuinely absent. Conflating them turns
a photograph of a shaded trunk into a confident negative claim, which is why
`visible_observations_for()` exists and why the confidence reviewer raises
`invalid_negative_evidence` when a feature appears in both.

### The evidence hierarchy

Section 2 of the domain prompt is explicit that evidence is not interchangeable, and gives
the ordering. `knowledge/evidence_hierarchy.py` encodes it:

| Tier | Evidence | Resolution ceiling | Confidence ceiling |
| --- | --- | --- | --- |
| 7 | fruit, seed, cone, acorn | species | high (95–100 band) |
| 6 | clear attached foliage | species group | high |
| 5 | leaf arrangement | genus | medium |
| 4 | cut face, wood anatomy | genus | medium |
| 3 | bark | genus | **low** |
| 2 | silhouette, crown form | family | low |
| 1 | context | family | low |

The raw subject-wide maximum is not enough: an unrelated fruit on another branch must not
raise a bark-supported candidate. `project_evidence()` first assigns every observation or
inference a deterministic trust level. Only same-subject image evidence is positive support;
clear medium/high-reliability evidence carries its normal tier, while partial or
low-reliability evidence is capped to bark-equivalent authority. Obscured, not-visible,
user/metadata/external and unattached evidence is context only. An inference inherits the
weakest trust and tier of every source observation.

The final cap comes from the selected candidate's already-admitted support ids. This makes
"по корі точно яблуня / горіх / дуб / ясен" structurally impossible and prevents unrelated
high-tier evidence elsewhere in the frame from widening the claim. Bark is capped in
*confidence*, not silenced: a bark-supported candidate may remain at genus and low confidence,
and weak/contextual evidence remains available for finding flaws without earning a taxon.

### Wood-surface provenance

Wood observations carry `prepared_end_grain | rough_end_grain | split_face | planed_face |
unknown`. Legacy packets without the field parse as `unknown`, but newly generated extractor
output must answer the surface question explicitly. Pores, rays, vessels and resin canals carry
wood-anatomy authority only on prepared transverse end grain; on any other surface they remain
context. Coarse rings and visible resin may still support a claim at a bark-equivalent cap.
Colour and tone are always capped and can never admit a candidate without exact non-colour
evidence above context.

Declared split firewood is reconciled after model extraction: deterministic planner state forces
`possible_multiple_taxa`, while conclusions remain scoped by subject id. A material-group pile
is not automatically rejected — corroborated pile-level evidence may support a conservative
result, without asserting that every separable piece is the same taxon.

### Identity scopes and anatomical components

`Subject` means one taxonomic identity scope, not every visually distinct surface. An attached
branch, an upper/lower bark zone or a wood face may declare `parent_subject_id` when it is
visibly part of the same organism or material sample. The evidence contract rejects unknown
parents and cycles. Generated packets are then normalized once: component observations are
re-scoped to the independent identity root and component records are removed before evidence
quality, candidate admission or review runs. Each re-scoped observation retains the internal
`source_component_id`; the run trace groups those observation ids into explicit
`source_component_id -> identity_subject_id` projection records. The extractor cannot author
that provenance field itself.

This is a narrow projection, not relaxed evidence sharing. Neighbouring or crossing branches,
separable firewood pieces and objects that merely share a pile never receive a parent. Their
evidence remains isolated by the existing same-subject boundary. Detachable observations still
need `confirmed_attached`; re-scoping an observation with `unknown` or `confirmed_detached`
attachment cannot make it positive evidence.

### Attachment provenance

A leaf at the edge of the frame may belong to the tree next door. `Observation.attachment`
therefore uses `confirmed_attached | confirmed_detached | unknown` on every detachable family
(fruit, seed, cone, leaf, needle, bud, branch) and is forbidden elsewhere — an unanswered
question defaults to a hopeful yes in practice, so the contract will not let it go unanswered.

Only `confirmed_attached` evidence may support identification. The other states remain in the
packet, appear in the report, and can justify a finding or photo request, but project to
context and cannot move the verdict.

`confirmed_attached` is still a perception claim produced by the extractor. The attachment
authority gate tests detachable support before the reviewers run:
it revalidates the proposed candidates with that observation demoted to `unknown` and compares
taxon, status, resolution and confidence. It also records the opposite counterfactual when an
otherwise matching model-proposed observation is currently `unknown`; that alternate outcome
is telemetry only and can never strengthen the returned claim.

The gate demotes support only when sensitivity intersects the observation's attachment risk.
A component-to-root projection is not independent corroboration: its parent relation also
came from the extractor. Demotions travel with both evidence and candidate sets, so reviewers
inspect the same evidence world that the answer uses. The decision and run trace record the
critical observation ids, the alternate outcome,
the attachment state used for it and whether the authority policy changed the result.
Acquisition follows the same priority: proving which tree owns potentially decisive foliage
precedes a leaf-surface macro or another morphological discriminator.

### Candidate admission

`knowledge/candidate_validation.py` is the shared boundary for primary candidates and
reviewer/arbiter recommendations. For each candidate it requires a known taxon card, resolves
cited observations and inferences to exactly the candidate set's subject, and keeps only
trusted ids whose source observations exactly match that card's strong or supporting
feature/value expectations. Contradiction ids survive only when they match the card's declared
contradictions.

Candidates with no surviving positive support are removed. Context-tier evidence never counts
as support, and a candidate whose surviving support is entirely colour/tone is rejected. Exact
feature vocabulary is preserved — `.color` is not silently rewritten to `.colour` or `.tone`.
Survivors preserve order but are renumbered densely; when none survive, the explicit empty
`CandidateSet` drives abstention. This same validated support determines evidence tier,
confidence and resolution, so a model cannot cite unrelated evidence to make a plausible name
look earned.

On a strong-positive feature path, a different reading may veto the card. A value the same
card explicitly accepts as supporting is compatible, but earns no strong hit and cannot
hide a different incompatible reading on that path. Explicit contradictions still apply.
This keeps a generic observation such as "thorns present" from contradicting the more
specific paired-spine reading without weakening the branched-thorn contradiction.

User claims are resolved separately from candidate admission. The name resolver consumes
the longest exact declared multiword name before matching individual words, and negation
applies to the complete name. Thus "black locust" does not also assert "black walnut", and
"not black walnut, rather ash" asserts only ash. A word fragment inside a longer alias is
not enough to name that taxon.

The generator creates an empty set for any usable subject the model omitted. Final decision
covers every detected identity root, including subjects the quality gate found unusable;
each receives either a supported verdict or an explicit insufficient-evidence result and
photo request. A model's omission cannot silently remove a subject from the answer.

### Independent vision assessment (shadow experiment)

`DENDRO_VISION_SHADOW=true` records a card-independent `VisionAssessment` under
`trace.vision_shadow`. It defaults off. The measurement runs after the normal answer is
frozen, using the original case and photographs, with no extracted evidence or retrieved
cards. Its local subject/observation references are validated, including image ownership.
Nothing reads its hypotheses into candidate generation, evidence extraction or the answer.
Failures produce a shadow failure record while preserving the production result.

The default limits are four images, 16 MiB of original image bytes, 60 seconds and one
structured generation attempt with no repair retry. Over-budget cases are recorded as
skipped rather than sampling away context. These are workload limits, not a dollar cap;
SDK transport retries and provider billing require an approved pilot budget before live
activation. Shadow time and usage are recorded separately from production graph totals.
Missing provider token accounting remains unknown. The experiment is temporary measurement
overhead, not a permanent extra graph stage.

### Bounded semantic retrieval (experimental)

`DENDRO_SEMANTIC_RETRIEVAL=true` lets the candidate generator see cards related through
the explicit refinement chains in `knowledge/vocabulary.yaml`. It defaults to false.
`DENDRO_SEMANTIC_RETRIEVAL_LIMIT` bounds additional cards per subject (default 8); exact
matches are never removed by this limit. The evidence-quality gate uses the same retrieval
policy, so it does not stop a subject whose related cards could be inspected.

Retrieval records identify the subject, observation, feature, observed and declared values,
relation (`exact`, `observed_broader`, `observed_narrower`) and evidence revision. These are
stored as `card_retrievals` in trace schema 4 and shown to the generator. A relation explains
why a card is visible; it grants no diagnostic credit. Candidate admission, contradictions,
attachment trust and confidence ceilings retain their exact matching rules. Word overlap,
sibling refinements and another subject's readings do not establish a relation.

One refinement pair was added alongside it, with the owner's approval:
`leaf.shape: cordate_serrate -> cordate`. Linden's serrate heart-shaped leaf is a narrower
reading of a heart-shaped leaf, which the domain prompt also lists among poplar's leaf
forms. With retrieval on, a heart-shaped reading opens the linden card beside poplar. It
cannot support linden, whose card asks for the serrate reading. Like every pair in that
file it applies with retrieval off as well: a heart-shaped reading no longer counts as
disagreement with linden's own strong feature, where before it removed the card from play.

Older trace readers must negotiate schema support before accepting schema 4 records.

### Open-world candidates

All of this is behind `GraphConfig.open_world_discovery`, off by default. Off, the
candidate generator keeps no open-world candidates, nothing is verified and no rule below
runs; `tests/integration/test_open_world_flag_isolation.py` holds that over every public case.

A proposed id with no card is rejected by admission exactly as before, but it is no longer
discarded. `open_world_candidate` in the same module retains it as an `OpenWorldCandidate`
when at least one cited id survives the same trust projection admission uses — same subject,
readable, attachment-trusted, not colour alone. Two kinds are kept apart: an *uncovered*
taxon, shaped like a scientific name and declared by no card in any form, which is missing
taxonomy; and a *covered* name that a card declares only as a broader identity or alias
(`covered_by`), which is not. Admission is not widened to resolve covered names. Retained
candidates sit beside the admitted world (`GraphState.open_world_candidates`), never inside
it: reviewers do not rank them and no verdict selects them.

What they carry is bounded by evidence only. Resolution is capped by the support's tier
ceiling, the score below `strong` and the image-confidence ceiling below `high`, because no
card means no high-confidence requirement can be checked. Reference status is a separate
dimension (`schemas/reference.py`). `knowledge/references.py` sets it for uncovered taxa
from any configured source, and it never moves those bounds. Only a source that retrieves
from an authoritative service itself can verify. Saved records can dispute but not verify.

Two decision rules read uncovered candidates. A subject with no admitted leader is a
`knowledge_coverage_gap` when its evidence fell outside every card, or when an uncovered
hypothesis rests on evidence the coverage measurement could not place; naming an off-card
taxon on representable evidence leaves it `insufficient_evidence`. And an uncovered
hypothesis the model ranked above the admitted leader caps the verdict at genus
(`open_world_outranked`) only when it is congeneric, cites the observation the leader's
claim rests on at its strongest tier — the case where that evidence cannot discriminate and
only one of the two has a card — and is `externally_verified`, because a shared observation
proves both hypotheses cited it, not that both fit it. Neither the model's rank nor an
unchecked name ever moves a verdict: every other outranking hypothesis is reported as
competing and flagged (`open_world_conflict`).

A subject held back only by the coverage gate reaches the generator, and a run that admits
nothing routes from the generator to the final decision without review. The generator's
prompt carries a rule for naming a taxon no card describes, keyed on an
`Open-world discovery` section the code adds to the case context only when the flag is on.
Nothing raises an open-world candidate above a reported hypothesis except an authoritative
source; that is also the only path by which one can affect a verdict. Drafts made from
reference records go to `knowledge/review-queue/`, which the loader never reads
(`knowledge/drafts.py`).

### A hypothesis beside the verdict

`FinalDecision.visual_hypothesis` holds a name the leader's card diagnosed and an
uncheckable review kept out of the verdict. Like an open-world candidate it sits beside the
verdict and never inside it: it is never `selected_taxon`, carries no confidence, reaches
no model, and is not scored. `StructuredFinalResult` gives a consumer two separate objects,
`validated_identity` for the confirmed name and `visual_hypothesis` for this one, each with
its own status and explanation. When one is recorded, and what ends it, is in
[the review pipeline](review-pipeline.md#the-name-a-review-held-back).

### Whose answer a result is

Every subject gets its own verdict, and a photograph of one tree often shows another behind
it. The composed answer therefore says which result the request is about:

- each `StructuredFinalResult` has a `subject_role`: `target`, `context` or `unspecified`;
- `CaseResponse.target_subject_ids` lists the target subjects, and `target_source` says what
  designated them.

The rule is code, in `response_composer.designate_targets`. A lone subject is the target
(`single_subject`). Among several, nothing code can check says which one was meant, so none
is designated: every result is `unspecified`, `target_subject_ids` is empty, and the text
opens by saying so. A consumer must not then present the first result as the answer.

`GraphConfig.target_selection = extractor` (env `DENDRO_TARGET_SELECTION`) is an experiment,
off by default. The evidence extractor is also asked which subject the photographs are of.
Its proposal designates that subject `target` (`extractor_proposal`) and the others
`context`, and the text leads with the target. A proposal that names a component stands for
its tree; one that names nothing here is dropped. The proposal is a reading of how the
photographs are framed and is used for nothing else: no verdict, level or confidence depends
on it. It adds one optional field to that one call's response schema, which stays the
released schema while the setting is off, so one real inspection against the live provider
is owed before it is used there.

The proposal is kept in the composed answer, not in the trace's evidence history, so a
replay of a stored trace designates no target among several subjects.

A role never changes a decision, and `results` and `decisions` keep the extractor's order.
The batch summary (`scripts/batch/summarize_run.py`) reports the designated target in its
per-case verdict columns, and the first subject only where none is designated.

`CaseResponse.schema_version` is `2` since these fields were added. Version 2 removed and
renamed nothing; an answer stored before the field existed has no version and is version 1.

### Ordinal scores, not percentages

`SupportStrength` is `weak | moderate | strong`. `Confidence` is `low | medium | high`.
A model emitting `0.873` for a bark photograph is reporting a number it cannot justify, and
a number invites arithmetic that the underlying evidence does not support.

The strength a candidate carries out of admission is **adjudicated**, not accepted. The
model proposes a label; the deterministic boundary derives one from the candidate's
*validated* support against its own card, and the effective score is the lower of the two:

| Derived | Condition on the candidate's surviving support ids |
| --- | --- |
| `strong` | a full-trust hit on a `strong_positive_features` entry, **and** the card's `required_for_high_confidence` is satisfied |
| `moderate` | a hit at any positive trust on a `strong_positive_features` entry, or two hits on `supporting_features` |
| `weak` | otherwise |

Lower, never higher. A model that has looked at the photograph may have seen a reason to
doubt its own support that no card can express, and that doubt is kept; the reverse — a
card-thin candidate labelled `strong` — is a self-assessment seeding the verdict, which is
exactly what the determinism boundary exists to prevent. `resolve_confidence` needs no
special case: it reads `leader.score`, which is now a statement about evidence, and
`leaders_are_close()` becomes one too. Every demotion is reported on the validation result
rather than applied silently.

## Knowledge is data, not agents

Each taxon is a YAML card, not a class, a function or a sub-agent:

```yaml
taxon_id: pinus
native_resolution: genus
supported_resolution: [genus]
strong_positive_features:
  - feature: needles.fascicles
    values: [two, three, five]
contradictions:
  - feature: needles.attachment
    values: [single_on_woody_peg]
required_for_high_confidence: [needles_or_cones]
```

`required_for_high_confidence` is the one place a card carries an expression rather than a
plain token. Entries are canonical feature paths or feature families joined by `_and_` and
`_or_`, where `_and_` binds tighter: `leaf.underside_and_leaf.arrangement_or_fruit.type`
means "both leaf characters, or the fruit". A selector matches a feature exactly or as a
namespace prefix, and nothing rewrites underscores into dots — `bark_pattern` is not a
spelling of `bark.pattern`, it is a feature that does not exist. Requirements are checked
against full-trust positive observations only, so detached foliage never satisfies one.
`knowledge.taxon_cards.requirement_selectors` is the grammar's only implementation, and a
contract test fails on any selector no declared feature could ever match.

Why data:

* **it is inspectable.** A dendrologist can review `pinus.yaml` without reading Python.
* **it is checkable.** `match_card()` answers "does the evidence contradict this taxon?"
  deterministically. A per-taxon agent would answer it differently every run.
* **it caps and names the claim.** `supported_resolution` limits authority, while
  `native_resolution` plus `broader_identities` declare the canonical id/display name to use
  at each broader level. Final decision composes the candidate, card, trusted-support and
  review bounds first, then selects an identity at or broader than that bound. If none exists,
  it returns `unknown`; a species name can never survive under a genus or family resolution.
* **it selects candidate context.** `candidate_validation.cards_in_play` scans the catalogue
  for exact, trusted, non-colour support on usable subjects before candidate generation.
  Only those cards and comparisons among them enter that prompt. There is no top-k cutoff:
  every candidate that admission could keep must remain available. Catalogue scanning and
  the extractor's combined feature vocabulary still grow with the knowledge base.

Adding a genus is a YAML file plus an entry in a comparison card. It is not a code change.

## Model providers

Nodes depend on the `ModelProvider` Protocol and on the logical roles `primary`, `reviewer`
and `arbiter`. No node imports a vendor SDK or names a commercial model. `providers/registry.py`
is the only module that knows those exist, and vendor SDKs are imported lazily inside the
branch that selects them — so the package installs, imports and tests cleanly without them.

Two failure classes are kept strictly apart:

* `ProviderError` — the model or transport failed. **Not evidence about a tree.**
* a valid response saying "insufficient evidence" — a scientific result. **Not a failure.**

Conflating them is how an outage becomes a confident answer, or how genuine uncertainty gets
reported as a bug. `request_structured()` repairs malformed output once and then *raises*,
rather than degrading to a low-confidence guess.

## Domain prompt handling

The dendrology prompt is an **opaque, user-managed artifact**, but it is not admitted alone.
`prompts/versions.yaml` is a frozen compatibility manifest that binds schema `1`, deterministic
policy revision `1.0.0a1`, the canonical domain path/hash, node-prompt root/revision, and the
exact node-prompt file set and hashes.

`runner.build_context()` validates the complete bundle before constructing
`ProviderRegistry`. A missing file, unexpected manifest field, incompatible revision, path
mismatch, file-set mismatch, hash mismatch or non-UTF-8 prompt raises `PromptPolicyError`
before any provider can be called. `PromptLibrary.compose()` uses the cached admitted bytes,
so a file modified after validation cannot enter the request.

The default domain prompt is still passed byte-for-byte — no normalisation, line-ending
rewriting or templating. A custom `DENDRO_DOMAIN_PROMPT_PATH` requires a non-default
`DENDRO_PROMPT_MANIFEST_PATH` whose path and hash match. That manifest is an explicit
operator attestation of compatibility, not a proof of natural-language semantic equivalence.

Prompt trace metadata and `dendro prompt-info` record the domain and manifest hashes,
manifest schema, policy revision, node revision and compatibility status. Composition order is
fixed: domain prompt, optional response-register note, node prompt, then case context fenced as
untrusted data.

The input guard records warning signals; it does not certify or sanitise input. Its limited
English and Ukrainian patterns run independently of the output locale, and matching one can
request arbitration under the escalation policy. Context fencing and deterministic claim
caps apply even when no pattern matches. A challenge to a previous result is explicit
`CaseInput.user_challenges_previous_result` input (`--challenge` in the CLI), not inferred
conversation history. It requests reconsideration and restrained tone, not an admission that
an earlier answer was wrong. See [escalation policy](model-roles.md#escalation-policy) for
precedence and the insufficient-evidence short circuit.

### Per-node sections (experimental)

`PromptConfig.domain_sections` (`DENDRO_DOMAIN_PROMPT_SECTIONS`) is `full` by default:
every model call carries the whole domain prompt, as above. `per_node` sends each model
node only the sections `prompts/sections.py` lists for it (`NODE_SECTIONS`). The prompt is
cut at its own fenced headings and never rewritten; a node receives the chosen sections as
the exact bytes on disk, in their order. The seal still hashes the whole file, and a prompt
whose headings do not read as sections 1 to 18 in order raises `PromptPolicyError` before
any call, rather than being sent whole or in part by guesswork. Both locales have the same
structure.

Every node keeps the preamble, the core algorithm, the evidence hierarchy (§2), the
confidence scale (§6), the key failure cases (§13) and the final rule (§18). No node is
sent tone and jokes (§4, §5), the response formats (§7-§11) or admitting a mistake (§12):
deterministic code implements those, and no model writes the answer. The other cuts
follow what a node does:

| Node | Also sent | Share of the English prompt |
|---|---|---|
| `planner` | §15 cross-sections and firewood, §16 when to ask for photographs | 33% |
| `evidence_extractor` | §14 base species, §15, §17 special examples | 75% |
| `candidate_generator`, `botanical_reviewer`, `confusion_reviewer`, `arbiter` | §3 checking the user's version, §14, §15, §17 | 79% |
| `confidence_reviewer` | §3, §16 | 32% |

A node not in the table, and any node under `full`, gets the whole prompt. The trace's
`domain_prompt.domain_sections` records which mode ran.

Shorter is not assumed to be better. Two costs pull the other way: the sections every node
shares are only the first three (about 2,400 characters), so the prompt-cache boundary moves
from the whole domain prompt to that prefix, and a node loses rules it may have been using
indirectly. Whether it is worth turning on is a measurement on live runs: correctness,
candidate recall, tokens and latency against `full`.

### Re-sealing

Fail-closed hashing needs a supported way to attest new bytes, or replacing the user-managed
prompt — the one workflow the project exists to carry — becomes unrecoverable without
hand-edited YAML and an out-of-band SHA-256. `dendro prompt-seal` recomputes the domain and
node hashes for the configured paths and regenerates the configured manifest from one
template; `prompts/seal.py` holds the logic and the CLI only renders it. The node-prompt file
set is read from the configured root, so an added or deleted prompt is sealed like an edited
one. The default is a dry run printing `old -> new` per changed hash and exiting `0`: a stale
manifest is the expected state after an edit, and only an unreadable or policy-incompatible
manifest is an error.

The command attests bytes and stops there. `schema_version` and `policy_revision` are copied
from the validated manifest, never recomputed, so a manifest bound to an unsupported revision
is refused instead of upgraded — a hashing command must not be able to imply that a rewritten
prompt still satisfies the deterministic policy. That question is answered by the derivation
table in `AGENTS.md` and by the evaluation suite.

## Determinism boundary

Which nodes call a model, and which do not, is a deliberate line:

| Model-backed | Deterministic |
| --- | --- |
| planner | input guard |
| evidence extractor | evidence quality gate |
| candidate generator | review synthesis (admissibility) |
| investigator, evidence probe (experimental, off by default) | which looks are made, and what they do to the evidence |
| botanical / confusion / confidence reviewers | provisional decision and escalation gate |
| arbiter | correction worker, abstain |
| | final decision engine |
| | response composer, tone layer |

The rule: **a model proposes, code adjudicates.** Every decision that could inflate a claim
— whether evidence suffices, whether a finding is admissible, whether to escalate, what the
final resolution and confidence are, and what the user is told — is deterministic, testable
without a provider, and identical across runs.

The reviewers are hybrid on purpose. The model brings judgement; a deterministic layer in
each reviewer adds the findings that are cheap to check and expensive to miss (card
contradictions, colour dependence, unsupported resolution, invalid negative evidence).
`FindingOrigin` makes the source explicit, and synthesis always adjudicates deterministic
findings first. Material duplicate detection includes subject, action, impact, evidence ids and
proposed taxon, so a model restatement cannot preempt a deterministic finding by sharing only
its category.

Reviewer model calls do not receive `GraphState`. Orchestration constructs a typed
`ReviewProjection` containing the case, evidence, admitted candidates, knowledge-selection
flags and (for arbitration) the stored deterministic provisional verdict. The escalation
gate computes that verdict once before deciding whether to call the arbiter, so the gate and
arbiter see the same taxon, status, resolution and confidence. The initial boundary is
intentionally pass-through for case photographs and evidence: candidate output is under
review and therefore cannot decide which subjects or photographs the reviewers may inspect.
Each returned `ReviewResult` is code-bound to the projection's evidence ids before synthesis.
The projection reports the photographs that actually reach the provider, not the ones the case
declares, so an unreadable file cannot appear in the trace as evidence a reviewer saw.

Candidate changes cross an additional boundary: the exact `rerank_candidates` finding and its
same-result recommendation are validated and stored together as `AdmittedRerank`. Final
decision never scans raw recommendations. An absent, rejected, unsupported or conflicting
ranking cannot move the answer.

Confidence and resolution recommendations retain their subject and, when present, the exact
accepted model finding that supplied them as `AdmittedRecommendation`. Their bounds affect
only that subject. A recommendation can prevent double-counting its own finding, but cannot
waive another review's downgrade or a deterministic finding. Bare recommendations only cap;
recommendations supported entirely by rejected model findings are discarded. Aggregate
synthesis deltas remain summaries, not case-wide decision bounds.

## State and execution

`GraphState` is frozen and serializable. Nodes are `async (state, ctx) -> state`; they never
mutate what they are given. "No hidden global state" is checkable rather than aspirational:
if a node wants to change something, the change is in its return value or it did not happen.

`provisional_decisions` holds the deterministic per-subject verdicts computed at the
escalation gate before any arbiter result exists. Final decision may later incorporate an
admitted arbiter finding, while the run trace retains both sides and records which verdict
fields changed. Only a subject with a verdict on both sides is compared: a subject that had
no candidates has no provisional verdict, and its absence there is not a change. The trace's
`arbiter_comparison` lists the compared, changed and one-sided subjects.

If one concurrent reviewer fails, the executor cancels unfinished siblings and awaits their
termination before propagating the original exception. It records every member in declaration
order, retaining the calls each one made and its projection metadata. Cancelled members carry
a failed event with `detail="cancelled"`; no partial reviews are merged into a scientific
verdict.

Since trace schema 8 a provider call is recorded however it ended. `failure` holds the class
of the error that ended it and leaves its text out, which can quote the provider.
`incomplete_usage` names the counters that at least one attempt of the call did not report:
such a number is the sum of the other attempts, so the call used that much or more. In an
older trace a call that raised an error is missing, and the counters of a call with several
attempts may be too low.

### Evidence revisions

Trace schema 3 keeps the full extraction history in `evidence_history`. Each revision holds
the provider's validated `GeneratedEvidencePacket`, the effective `EvidencePacket` after
component collapse and field attestation, the outcome of each uploader statement
(`attestations`: the tree it named, the readings it credited and from which subject, the
ones it left alone and why), and the original `CandidateProposal`. Raw notes,
regions, subject descriptions, parent relationships, image limitations and inferences remain
available even when a later extraction reuses their local IDs. A controlled empty extraction
has an effective packet and no invented raw model response.

Trace schema 6 adds `photo_coverage` to each revision: one entry per photograph the case
submitted, in submission order. `referenced` means an observation, a subject or an image
limitation in the raw packet names it. `explained` means only an image outcome does: the
extractor's stated reason (`unreadable`, `redundant_view`, `no_diagnostic_feature_visible`)
that the photograph yielded nothing. `missing` means it was sent and nothing came back about
it. `unavailable` means it was outside the call's image scope and never sent. Code computes
coverage from the raw packet, where component subjects still name their photographs, and the
scope the response was validated against; the validator checks that every cited photograph
was sent, and coverage checks that every photograph sent was answered. Coverage is
telemetry. Image outcomes stay with the raw packet and are left out of the effective one, so
no node, review or decision rule reads them, and a missing photograph is reported, never
repaired. An empty `image_outcomes` is left out of a packet's digest, so a packet stored
before the field existed keeps its hash. A revision without `photo_coverage` was written
before schema 6, and its coverage is unknown rather than complete. The batch summary reports
coverage for every case that has a trace, failed cases included.

Trace schema 7 adds `investigations`, one record per round of an
[investigation](model-roles.md#adaptive-investigation-experimental), and `origin` on each
revision. `extraction` is a packet a model returned. `investigation` is the revision before
it with one round's looks merged in by code; it has no raw packet, and its looks are in the
round whose `evidence_revision` it follows. Older traces have neither field and read as
extractions without an investigation.

Each raw/effective packet has a canonical JSON SHA-256. The
[`EvidenceRevision`](../src/dendro_inspector/observability/evidence_history.py) contract checks
those hashes when reading an artifact. They detect content changes; they are not signatures
or proof of botanical correctness. Revisions are ordered and numbered from one. A reference
such as `evidence:2/obs-1` selects a different reading from `evidence:1/obs-1`. Existing
review rounds and candidate validations already carry the corresponding revision number.

`candidate_validation_history` retains every recorded subject validation. The compact
`candidate_validations` field describes only the current extraction; a retry clears that
view without deleting its history. The original proposal also preserves candidates for
unusable subjects and rejected taxa instead of reconstructing their score, rank or evidence
references from the admitted result.

`observation_uses` has one entry per effective observation per revision. It lists admitted
supporting and contradicting taxa, rejected support with its reason, whether validation ran
for that subject, and whether the original proposal cited the observation. Inference
references resolve to their originating observations. Evidence may be admitted for one taxon
and rejected for another; the record preserves both. An uncited observation remains visible.

The compact `evidence_observations` and `evidence_context` fields still describe the final
packet. Their historical size limits do not truncate the complete artifacts. Older traces
have empty history fields and use the existing reconstruction path. The graph's retry budget
bounds the number of extraction revisions.

Recorded-review replay consumes this history from the first extraction. Fake-provider
`response_sequences` bind each response to a graph retry index supplied at the common
provider boundary. Sequences are finite and independent per role/node, including reviewers
that run concurrently. Exhaustion and mismatched retry indices fail explicitly; a replay
that finishes with unused responses is also unavailable. Static fake fixtures and neutral
final-packet replay retain their existing behavior. See [evaluation](evaluation.md#replay-with-the-recorded-reviews)
for the remaining input and legacy-trace limitations.

These artifacts contain model-authored notes about the photographs, so exported traces must
be handled as inspection records. The recorder does not copy image bytes, local file paths,
case metadata, provider credentials or hidden reasoning. Recording history changes no
admission, attestation, review or decision policy.

### The composition record

Every verdict in a run trace carries exactly one `DecisionDerivation`, so a disputed answer
can be audited without re-running the engine:

| Field | Records |
| --- | --- |
| `resolution_bounds` | every upper bound considered — proposed, card cap, tier ceiling, reviewer recommendation, abstention — each with its value |
| `resolution_binding_source` | which of those bounds produced the composed value |
| `resolution_action_applied` | whether a `lower_resolution` action was applied or skipped as already honoured |
| `review_authority` | the review policy the verdict was composed under; under `evidence_bound`, `advisory_recommendations` and `advisory_action_findings` list what a review asked of the level and was not applied ([review pipeline](review-pipeline.md#what-a-review-may-do-to-the-level)) |
| `confidence_steps` | the ordered ledger: seed, tier cap, requirement cap, reviewer recommendation, each model finding, each deterministic finding, abstention |
| `rerank_source` | `arbiter`, `internal` or `none`, with the admitted finding id that supplied the ranking |

Where a review stood behind a value, the record names it. A `reviewer_recommendation` bound
or step lists every admitted recommendation that named a level in `sources`, each with its
reviewer, its pass and whether it set the pooled level; a source with no `finding_id` is a
bare recommendation. A finding's confidence step, the findings whose lowering was still owed
(`resolution_action_findings`) and the rerank's finding (`rerank_finding`) carry the reviewer
and a `finding_ref`. The reference is needed because `finding_id` is each reviewer's own
numbering: three reviewers each start from one. `internal-1/2-confusion/1` is the first
finding of the second review in the first internal round, and it resolves to one entry in
the trace's `review_rounds` ([review pipeline](review-pipeline.md#what-the-trace-keeps-of-a-review)).

A step's `applied` flag says whether the operation ran, not whether the value moved. A
verdict that arrives at `low` because one guardrail fired is indistinguishable in the result
from one that arrived there because four reviewers each charged a step; the ledger is what
tells them apart. Verdicts that never reached composition — no candidate survived, or the
photo planner answered first — carry the terminal record rather than no record, so a missing
derivation never has to be read as either "not composed" or "not recorded".

It is telemetry, not a field of `FinalDecision`: the verdict stays the consumer-facing
answer. The attachment counterfactual does not record one, because the arithmetic it runs
belongs to a different evidence world than the one this answer was composed in.

The executor (`graph/executor.py`) walks a pure routing function, runs the three reviewers
concurrently, records an event per node, and refuses to exceed `max_steps`. It is about a
hundred lines and knows nothing about dendrology.

### What a run depended on

An answer depends on its input and on four things the run brings: the code
(`code_commit_sha`, or the commit an image was built from), the prompts (`domain_prompt`),
the knowledge, and the settings. Trace schema 5 records the last two in `runtime_identity`
([`observability/identity.py`](../src/dendro_inspector/observability/identity.py)):

| Field | Records |
| --- | --- |
| `knowledge_sha256`, `knowledge_files` | One digest over every file the loader reads (taxon, comparison and region cards, vocabulary, value sets), by path, with line endings normalised; `review-queue/` is not read and not counted |
| `reference_records_sha256` | The operator's reference records, when configured |
| `config`, `config_sha256` | Escalation and graph settings, tone and domain sections, the region pack, and each role's adapter, model and retry setting, with a digest of that canonical form. Paths, credential names and logging settings are left out: they differ between machines without changing an answer |
| `package_version` | The installed release |

Two answers from one image can therefore still be told apart when the deployment's
settings changed between them, and an answer can be matched to a release.
`dendro release-manifest` prints the same identities for an installation or an image;
`--compare ANSWER` reports, for a stored answer, case record or trace, which of them it
shares (`same`, `differs`, or `not recorded` for an older trace), lists each setting that
differs, and exits 1 when one does. A digest detects a difference; it is not a signature.

## Termination

Provable from `graph/routing.py` alone:

1. the backward edges are the two out of `correction_worker` (to `evidence_extractor`, or to
   `investigator` with an investigation enabled) and `evidence_probe -> evidence_quality`
   (the list is asserted in `tests/contract/test_graph_contract.py`);
2. `correction_worker` runs only while `state.retries < config.retry_budget` and increments
   `retries` on every pass, so it runs at most `retry_budget` times;
3. `evidence_probe` runs only after `investigator`, which appends one record to
   `state.investigations` on every pass and is reached either from `correction_worker` or
   while `len(investigations) < investigation_rounds + retries`, so it runs at most
   `investigation_rounds + retry_budget` times.

Therefore both loops are bounded by configuration and the graph terminates. With an
investigation off, the default, the second loop does not exist.
When the budget is spent, routing degrades to abstention rather than looping. `max_steps` is
a backstop against a routing bug, not the primary guarantee.

Termination bounds the number of model calls, not the time they take. Each adapter carries
its own per-call timeout; `GraphConfig.deadline_seconds`, off by default, bounds the whole
inspection, cancelling the node in flight and failing with `GraphExecutionError` rather than
returning a partial answer. Input size is bounded by the case contract
(`schemas/input.py`): image count, every free-text field, and the metadata mapping's entry
count, key shape and value length — the whole mapping is rendered into every model call, so
an unbounded one multiplies by the call count.

## Implementation references

- [`src/dendro_inspector/schemas/`](../src/dendro_inspector/schemas) — contracts
- [`src/dendro_inspector/graph/definition.py`](../src/dendro_inspector/graph/definition.py) — graph declaration
- [`src/dendro_inspector/graph/routing.py`](../src/dendro_inspector/graph/routing.py) — termination argument
- [`src/dendro_inspector/knowledge/candidate_validation.py`](../src/dendro_inspector/knowledge/candidate_validation.py) — candidate admission
- [`src/dendro_inspector/nodes/final_decision.py`](../src/dendro_inspector/nodes/final_decision.py) — resolution, identity and confidence bounds
- [`src/dendro_inspector/nodes/review_synthesizer.py`](../src/dendro_inspector/nodes/review_synthesizer.py) — finding and rerank admission
- [`src/dendro_inspector/prompts/library.py`](../src/dendro_inspector/prompts/library.py) — prompt-policy compatibility
- [`docs/agent-graph.md`](agent-graph.md), [`docs/review-pipeline.md`](review-pipeline.md), [`docs/model-roles.md`](model-roles.md)
