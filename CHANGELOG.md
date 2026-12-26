# Changelog

All notable changes to this project are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this
project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Entries record what a **user** observes. Internal refactors that change no behaviour do not
get entries.

## [Unreleased]

### Added

- **Adaptive investigation (experimental, off by default).** With
  `DENDRO_INVESTIGATION=enabled`, a model that sees the open hypotheses decides which looks at
  the photographs would tell them apart, or that none would. A second call that is not told
  the hypotheses makes those looks, with close-ups cut from the original file, and code merges
  the readings: a repeated reading adds nothing, and two looks that disagree both stop
  counting for any tree, which the answer states. A look cannot clear a tree that a trusted
  reading had ruled out. A look at a part you vouched for with `--attest-part` counts for the
  tree you named, with the same cap, also where the extraction could read nothing there. What a
  name needs is unchanged. A correction retry then
  looks again where the review asked instead of extracting everything anew. `shadow` runs and
  records one round without changing the answer; with a spend limit or a deadline set it leaves
  the round out. `DENDRO_INVESTIGATION_ROUNDS` and
  `DENDRO_INVESTIGATION_MAX_CHECKS` bound it. Its effect on accuracy has not been measured;
  the comparison it needs is in `docs/specs/adaptive-investigation.md`. With it off, prompts,
  calls and answers are unchanged. Traces move to schema 7 (`investigations`, and `origin` on
  each evidence revision); older traces still load. The bundle has two new node prompts, so a
  manifest of your own has to be re-sealed once with `dendro prompt-seal --write`.

- **`dendro compare-runs`.** Compare two saved graph runs against the same labels offline.
  See which cases gained or lost a correct genus, which gained or lost a wrong one, and
  how costs changed. The report lists exclusions and cases paired by ID alone. A cost counts
  only where every call and attempt of both runs reported it.

- **`dendro loss-audit`.** Counts, over stored runs and without labels or model calls, where a
  hypothesis or a piece of evidence was lost: unread photographs, readings a correction
  dropped, cards nobody weighed, telling features left unread, names resting on one
  photograph, and readings that cannot describe one tree.

- **Daily hybrid cascade on AKS.** `scripts/batch/run_daily_hybrid.py` runs the evaluation
  cascade (Pl@ntNet, then the card check, then the graph) over a labelled dataset on the
  results share, one Job per Deep arm. It grades each run against the labels and appends a
  line to `_daily/hybrid-history.jsonl`. Pl@ntNet replies are cached on the share by
  photograph hash, so a photograph is sent once; the service's daily quota is the hard stop.
  The batch image now ships `scripts/eval/`. `scripts/eval/hybrid.py` records the image's
  commit when it has no git checkout, and adds new Pl@ntNet replies to the shared cache.

- **Hybrid cascade, evaluation only.** `scripts/eval/hybrid.py` runs a unit through
  Pl@ntNet first, then a card check of Pl@ntNet's candidate genera on the graph's own
  evidence (no model names the tree), then the full graph, stopping at the first stage that
  names it. Every stage's decision, tokens and wall time are recorded. Pl@ntNet's replies are
  kept per photograph hash and can be reused, and `--replay` re-decides the first two stages
  offline. Inspections are unchanged (`docs/evaluation.md`, "Hybrid cascade").

- **Daily sample on the OpenAI allowance.** `scripts/batch/run_daily_sample.py`, started once
  a day on AKS by the control function, runs labelled units from `_datasets/known-units/` on
  the results share in a random order seeded by the day: one `gpt-5.4` unit, then as many
  `gpt-5.4-mini` units as the day's allowance can finish (keeping 500,000 tokens), each only
  when the token ledger's remaining allowance covers its estimated cost. Each unit is an
  ordinary upload record (`od<yyyymmdd>-<f|m>-<unit>`); one line per unit goes to
  `_daily/history.jsonl` with a rough genus outcome. `daily_budget.remaining()` reports a
  model's tokens left for the UTC day.

- **Daily token caps for OpenAI platform calls on AKS.** When `DENDRO_OPENAI_BUDGET_DB`
  names a ledger file, the `openai` adapter calls only `gpt-5.4` (250,000 tokens a UTC day)
  and `gpt-5.4-mini` (2,500,000), with file transport. Before each call it counts the input,
  reserves it plus 16,384 output tokens, and refuses the call when the day's cap would be
  passed; the reservation is then replaced by the reported usage. A call that never reports
  usage keeps its full reservation through the next day. The deploy workflow publishes the
  `OPENAI_SHARED_APIKEY` repository secret to the cluster through the control function
  (`PUT /api/secrets/openai`), whose `openai` route sets the ledger up. Without the variable
  the adapter behaves as before.

- **Arm V, the model checked against its card.** `scripts/eval/validated.py` asks the model
  alone for a genus while the graph's first stages (input guard, planner, evidence extractor,
  evidence quality) extract evidence; code names a subject only where `match_card` finds a
  strong feature of the model's genus with nothing contradicting it, cites those
  observations, and otherwise abstains with a reason and keeps the genus as an unconfirmed
  hypothesis with the next photograph to take (`dendro_inspector.evaluation.validated`). An
  answer binds only when it names one genus and the evidence shows one organism (a root
  subject and its attached components); otherwise nothing is named. `--answers` takes the names from an earlier
  arm M run given to the same photographs, statement and prompts, so one model can name and
  another check; `--replay` re-decides stored records offline and fails when it finds none.
  `run_graph` gains `stop_before`, used only by this arm. Evaluation only: no inspection
  default changes.

- **Explicit subject binding for arm V (experimental, opt-in).**
  `scripts/eval/bind_subjects.py` takes a finished arm V run and, only where one answer met
  several organisms (`unbound_subjects`), asks the primary model once which listed root
  subject the answer is about. The reply carries a subject ID and supporting photograph and
  observation IDs, never a genus or a confidence. Code accepts it only when every reference
  exists in the evidence, the answer cites no photograph showing only another organism, and
  a photograph the answer cites shows the chosen organism alone. It then checks that
  organism alone with arm V's own card rules; every other organism stays abstained. A
  deterministic preflight skips the call where no reply could change the decision
  (`binding_impossible`; `--call-impossible` asks anyway, for research). Without `--live`
  the script makes no call and reports eligibility, the preflight and upper bounds;
  `--replay` re-decides bound records from their recorded replies with no provider
  (`dendro_inspector.evaluation.subject_binding`). Arm V and inspection defaults are
  unchanged.

- **Arm M of the held-out protocol, the model alone.** `scripts/eval/model_alone.py` asks the
  configured primary model once per unit, through the graph's own provider layer and image
  preparation, for a genus or an explicit "cannot be determined", a family and a confidence
  (`dendro_inspector.evaluation.model_alone`: request text, answer schema, their hashes in
  every record). Records have the stored-case layout; `sync_results_sql.py` grades them
  with the same scorer as graph runs.

- **Results database.** `scripts/batch/results_rows.py` and `results-schema.sql` define
  an Azure SQL schema for every stored case (whole record kept as JSON), its decisions,
  labels, units and grades; `scripts/batch/sync_results_sql.py` loads local run folders
  and grades labelled cases, and the control function archives cluster cases with the
  same rows. See `docs/results-database.md`. New extra `results-sql`.

- Held-out evaluations accept a specialist's explicit `genus: null` and count how often
  the system names a genus when the reference evidence cannot establish one.
  `heldout-check` warns when one tree has both indeterminate and named units.

- **The Vibe worker can be made fast.** `worker.py` gains `--vibe-thinking` (`fastest` is the
  lowest level the model has: `low` for Mistral Large 4, `off` for Medium 3.5),
  `--vibe-max-edge` (Vibe opens copies downscaled to that edge) and `--parallel N` (N worker
  loops in one process, so a round's three reviews are answered at once).
  `Start-VibeFactory.ps1` uses `fastest` and 1600 px by default. With Vibe's defaults a
  Large 4 call took a median of 183 s; a probe at `low` with 1600 px took 11 s. Answer
  quality at the lower level is not measured yet.

- **Mistral Vibe can answer bridge routes.** `scripts/agent-provider/worker.py --backend vibe`
  runs Vibe's headless mode as a read-only vision worker: the request's photographs are
  copied into an empty folder Vibe is confined to, Vibe opens each with `read_file` (the only
  way its headless mode shows a model an image), and an answer given without opening every
  photograph is refused. Every Vibe tool but `read_file` is refused by permission, telemetry
  and update checks are off, and Vibe's usage and estimated cost are recorded beside each
  answer. `Start-VibeFactory.ps1` starts the bridge with Vibe workers on `vibe-main`. The
  agents image (`deploy/k8s/agents.Dockerfile`) carries `mistral-vibe` 3.1.3 in its own
  venv. See [docs/agent-as-provider.md](docs/agent-as-provider.md).

- **A trace says which photographs an extraction accounted for.** An inspection of eleven
  photographs could complete on evidence that named three of them, and nothing recorded
  that the other eight were never examined: the image-reference validator only checks that
  every cited photograph was supplied. Trace schema 6 adds `photo_coverage` to each evidence
  revision: one entry per submitted photograph, `referenced` (named by an observation,
  subject or image limitation), `explained` (only an image outcome names it), `missing`
  (sent, and nothing came back about it) or `unavailable` (never sent). The extractor logs
  `photos_unaccounted` when any is missing. Coverage is telemetry and changes no verdict.
- **The extractor may give a reason a photograph yielded nothing.** Its response gains an
  optional `image_outcomes` list, one entry per photograph with a `reason` of `unreadable`,
  `redundant_view` or `no_diagnostic_feature_visible`. A reason accounts for the photograph
  and is not evidence: it is kept with the raw response, left out of the packet every later
  node receives, and cannot support a taxon or raise a confidence. A reason for a
  photograph that was never sent is refused like any other invented image reference. The
  extractor node prompt documents the field, so its hash changed: a deployment pinning its
  own prompt manifest must re-seal it (`dendro prompt-seal --write`). An empty
  `image_outcomes` is left out of evidence digests, so stored traces still verify.
- **The batch summary reports photo coverage whatever the exit code.**
  `scripts/batch/summarize_run.py` adds `photos_submitted`, `photos_accounted`,
  `photos_unavailable` and `missing_photo_ids` per case, read from the last extraction in
  the trace of a successful or a failed case, and a `photo_coverage` block with totals and
  the missing photographs per case. A case without a trace, without an extraction, or with
  a trace written before schema 6 is counted as unknown, never as complete.
- **A replay holds every photograph the run was given.** Replaying a schema-6 trace builds
  its case from the recorded coverage, so an explained or missing photograph is in the
  replay too and the replay accounts for the same photographs. An older trace still
  replays only the photographs its evidence names.

### Fixed

- Investigation questions and the loss audit now give priority to organs seen in a photo.
  An out-of-frame leaf or an uploader's note alone can no longer push visible bark down
  the list. The count of agreeing photographs requires a trusted reading on each one.

- Reversing checks of a tree and a loose part attributed to it no longer changes which
  readings support the name. Repeating the same detail under both subjects counts once.
  A detail read again at the same spot keeps the lower trust level, whether the extraction or
  an earlier look read it first.

- Offline replay flags a review tied to stale or future evidence, a dispute that lost its
  round, original reading or accepted check, and a round that would add other readings today
  than the recorded answer was based on. A retry can still review unchanged evidence.

- `coverage-audit` and `loss-audit` continue past a stored run with a damaged row and report
  it as unavailable or skipped. One such file used to end the whole audit.

- The trace also records model calls that failed, with the kind of error, and names the token
  and cost counters that an attempt left out. A run that went on without an answer used to
  look cheaper than it was. Traces move to schema 8; older ones still load.

- When two trees look alike, the next-photo request now says which feature to show.
  For example, with pine and larch still in contention, it asks for the needle attachment.
  A general view is a fallback once the comparison has no specific view left to request.

## [1.0.0-alpha.1] — 2026-11-16

The first pre-release of 1.0.0. It is an engineering baseline, not a release candidate:
it makes no claim about identification accuracy, every experimental policy listed below
stays off by default, and nothing in it has been run on an independent set of photographs.
What has been measured so far is in the README's Status section, and what the held-out run
has to show before 1.0.0 is fixed in `docs/specs/v1-heldout-protocol.md`.

The package, graph, deterministic policy and public baseline move together to `1.0.0a1`,
the Python spelling of this version. The public suite's result is frozen in
`evals/baselines/public-v1.0.0a1.json`: twenty-four passing cases, zero failures and zero
overconfidence, with every decision and metric identical to the v0.11.0 baseline. A
deployment that carries its own prompt manifest must re-pin its `policy_revision` to
`1.0.0a1` after reviewing compatibility; a manifest bound to `0.9.0` is refused rather
than upgraded.

### Added

- **A spend limit for one inspection that degrades the answer instead of failing it.**
  `DENDRO_MAX_MODEL_CALLS` (`GraphConfig.max_model_calls`) and `DENDRO_MAX_TOKENS`
  (`GraphConfig.max_tokens`) are unset by default. They bound the stages a run may add: a
  correction retry and the arbiter. The first pass always runs. A stage starts only while
  it fits, decided before it starts: requests are counted from the graph (five for a retry,
  one for the arbiter, repair attempts included in what is spent), tokens from the same
  run's last round. A retry that does not fit abstains, with the recorded cause
  `spend_limit_reached`; an arbiter call that does not fit is recorded with its reasons and
  `suppressed_by: [spend_limit_reached]`, and the answer is the provisional verdict. The
  answer's limitations say which stage was not run. A trace can therefore carry a new
  abstention cause. Until now the only ceiling was the wall-clock deadline, which fails the
  run with no answer. See `docs/agent-graph.md`.
- **`coverage-audit --settings recorded` replays a stored run under the settings it ran
  with, and an unavailable replay says why.** A replay ran only under the settings of the
  environment it was started in. Records from a deployment configured differently then
  took another route, most often because the arbiter had been called on every decision and
  the replay never called it, and were reported `replay_unavailable` with no reason. With
  `--settings recorded` each record replays under the escalation and graph settings in its
  own trace (`runtime_identity`), with the command's policy options applied on top, so the
  recorded route is followed and only the policy under test differs. Every unavailable
  record now carries `replay_unavailable_reason`, the text report prints it, the summary
  counts the reasons, and where the settings differ the reason names them. On 36 stored
  runs of one deployment, 8 were unavailable under default settings and all 36 replayed to
  their stored answers under their own. The default, `--settings configured`, is unchanged.
- **A trace names the knowledge and settings it ran with, and `dendro release-manifest`
  states them for an installation.** Trace schema 5 adds `runtime_identity`: one digest over
  every knowledge file the loader reads (line endings normalised, `review-queue/` excluded),
  the reference records' digest when configured, and the escalation, graph, prompt-shaping,
  region and provider settings with a digest of their canonical form. Paths, credential
  names and logging settings are left out. `dendro release-manifest` prints the package,
  graph, trace and response versions, the commit, the domain prompt identity and the same
  runtime identity; `--compare ANSWER` reports for a stored answer, case record or trace
  which identities it shares, lists each setting that differs, and exits 1 when one does.
  The container smoke test prints the image's manifest. No answer changes.
- **`dendro review-export` and `dendro review-import`: a case reviewed by a specialist.**
  Export writes a folder with the photographs byte for byte, their SHA-256, the answer per
  subject, the engine commit, prompt version and knowledge and settings digests it came
  from, and questions code derives
  from the answer (which subject is the target, whether the named taxon is right, what an
  unnamed subject is, whether a held-back hypothesis or the strongest contradiction is
  right), with a template to fill in. Photographs whose metadata carries GPS coordinates or
  cannot be read are refused unless `--allow-location` is given. Import treats the filled-in
  answers as untrusted: size-limited, schema-checked, bound to the package by its
  content-derived id, refused for a changed package. An accepted response is appended to the
  package's `revisions.jsonl` as the case's next revision, with per-subject outcomes
  (`confirmed`, `refined`, `corrected`, `rejected`, `named`, `undecided`). Nothing outside the
  package is written: no card, prompt or policy changes. See `docs/human-review.md`.
- **An answer says which subject it is about.** Each result has a `subject_role`
  (`target`, `context` or `unspecified`), and the response lists `target_subject_ids` with a
  `target_source`. A lone subject is the target. When the photographs show several, none is
  designated: the results are `unspecified`, the text opens by saying so, and no result
  should be presented as "the" answer. `scripts/batch/summarize_run.py` now reports the
  designated target in its per-case verdict columns (new `target_subject` column, and a
  `role` on every subject row) and falls back to the first subject only where none is
  designated. The response carries `schema_version: 2`; nothing was renamed or removed, so
  a reader of the earlier shape that ignores unknown fields is unaffected.
- **Experimental: the extractor can name the photographs' main subject**, off by default.
  With `DENDRO_TARGET_SELECTION=extractor` the evidence extractor is also asked which
  subject the photographs are of; that subject becomes the `target`, the others `context`,
  and the text leads with it. No verdict, level or confidence depends on it. It adds one
  optional field to that call's response schema, which is unchanged while the setting is
  off. Not yet run against a live provider.
- **Experimental adaptive routing of the reviewers**, off by default. With
  `DENDRO_ADAPTIVE_ROUTING=shadow` a run's trace records, for each review round, which
  reviewer models deterministic rules would have called and why (`routing_history`); no
  model call and no answer changes. With `enabled` only those reviewers are called: any
  ambiguity keeps all three, a specific open question calls the reviewer that owns it and
  tells it the question, and a subject with nothing admitted calls none.
  `DENDRO_ADAPTIVE_FAST_PATH=true` also calls none for a single subject that code alone
  names at genus level with high confidence and nothing recorded against it. A reviewer
  that is not called still contributes the findings its code raises (its review is recorded
  with `model_called: false`), and the arbiter keeps its own policy. `dendro coverage-audit
  --replay --reviews recorded --adaptive-routing enabled` compares a plan with the recorded
  reviews offline. No route has been measured yet; see `docs/model-roles.md`.
- **Optional card-independent vision assessment in shadow mode.** The extra assessment
  is stored separately after the production answer is frozen, with scoped evidence and
  image references, workload limits and its own usage record. It never changes the answer
  and is disabled unless `DENDRO_VISION_SHADOW=true`.
- **Experimental bounded semantic retrieval**, disabled by default. Declared vocabulary
  refinements can open related cards without turning those relations into supporting
  evidence. Additional cards are capped per subject, and trace schema 4 records retrieval
  reasons and their evidence revision. Enable with `DENDRO_SEMANTIC_RETRIEVAL=true`.
- **`dendro heldout-check` validates a held-out evaluation set.** A YAML manifest kept
  beside the photographs lists each unit with its physical tree or wood lot, categories, the
  owner's preliminary label and specialist reviews. The check fails on a photograph shared
  between units or found in a named development directory, a tree labelled with two genera,
  and missing or repeated entries; it reports size against the 100-200 target, category
  coverage (a genus no card covers counts as an unknown taxon), review status derived from
  the reviews, and GPS metadata. `--labels-out` writes the release-ready units' labels in the
  `coverage-audit --labels` format. No model is called.
- **An experimental selective arbitration policy, off by default.** Setting
  `DENDRO_SELECTIVE_ARBITRATION=true` (`EscalationPolicy.selective_arbitration`) calls the
  arbiter only for a possible overclaim (species proposed, high confidence, close leading
  candidates) or a safety case (several taxa, a user challenge, instruction-like content, an
  unresolved contradiction). Reviewer disagreement, critical severity on its own, bark-only
  input and bark colour dependence are recorded and no longer call it, and the every-decision
  switch is ignored. A case it does not send records `selective_arbitration` in
  `escalation_suppressed_by`. On recorded live cases it would have kept 61% of arbiter calls
  and 17 of the 20 changes the arbiter made. The default is unchanged.
- **A name that review held back is kept as an unconfirmed hypothesis.** When the leading
  candidate has a reading its own reference card treats as diagnostic, and the verdict was
  lowered only by review that code cannot check (a recommended level, an unverified request
  to lower the level, or an abstention), the answer used to lose the name: it said
  "insufficient evidence" or named only the family. The verdict's taxon, level, confidence
  and status are unchanged; the name now appears beside it. A decision carries it as
  `visual_hypothesis`, and each structured result has two separate objects:
  `validated_identity` (the confirmed name with its status, or null) and
  `visual_hypothesis` (the unconfirmed name, its status `evidence_supported`, what held it
  back, and an explanation). The text answer adds one line after the verdict, "Unconfirmed
  hypothesis. Most likely ... — not confirmed.", and a verdict that names nothing then reads
  "no taxon is confirmed from this photograph". No hypothesis is recorded when a trusted
  reading contradicts the card, when a code-raised or code-verified finding lowered the
  level, or when the leader has no diagnostic reading; such a leader stays listed under
  "still consistent with this evidence". A hypothesis is never the selected taxon, carries
  no confidence, is not shown to reviewers or the arbiter, and is not counted as an answer
  by `dendro eval` or `coverage-audit`. Three consistency codes report a result that
  disagrees with its decision: `validated_identity_mismatch`, `hypothesis_mismatch` and
  `text_omits_hypothesis`.
- **An experimental per-node domain prompt, off by default.** With
  `DENDRO_DOMAIN_PROMPT_SECTIONS=per_node` (`PromptConfig.domain_sections`) each model node
  is sent only the domain prompt sections listed for it in `prompts/sections.py`, cut at the
  prompt's own headings and never rewritten: none receives tone, jokes, the response formats
  or admitting a mistake, which code implements, and the planner and confidence reviewer
  receive about a third of the prompt. The seal still covers the whole file, a prompt whose
  sections cannot be read fails closed, and the trace records the mode in
  `domain_prompt.domain_sections`. The prompt-cache boundary under it is the three sections
  every node shares. The default sends the whole prompt to every node as before.
- **An experimental review policy, off by default, for offline comparison.** Under the
  released policy the broadest level any admitted review recommends caps the claim, so a
  reviewer's stated doubt can withdraw a name the evidence supports. Setting
  `DENDRO_REVIEW_AUTHORITY=evidence_bound` (`GraphConfig.review_authority`) lets a model
  review lower the taxonomic level only through an accepted finding that code can check: a
  cited, trusted observation the leader's own card lists as a contradiction or that
  disagrees with the card on a decisive path; a named alternative that the cited
  observations support at least as well; or contamination of the evidence the claim rests
  on. Every other recommended level, and every unverified request to lower the level, is
  recorded in the decision derivation as advisory with its reason and is not applied.
  Code-raised findings, the card and tier ceilings, the discriminating-support rule,
  confidence and abstention are composed as before. `coverage-audit --replay --reviews
  recorded --review-authority evidence_bound` replays stored runs under it without a model
  call. The default is unchanged, and so is every answer produced under it.
- **Replay every recorded correction attempt.** With evidence history, `coverage-audit
  --replay --reviews recorded` now starts at the first extraction and uses each retry's
  original evidence, candidate proposal and reviews. Missing artifacts and changed routes
  report replay as unavailable instead of substituting an answer or skipping a round.
  Neutral replay still uses the final packet; older traces retain their limited replay.
- **Evidence survives correction retries.** Trace schema 3 retains each extraction's raw
  and effective evidence packets, including notes, regions, component attribution and
  inferences, with SHA-256 hashes. Revision-qualified references distinguish reused
  observation IDs. Original candidate proposals and validation history remain available,
  and every effective observation has a record of accepted, rejected or absent candidate
  use. Offline replay reads the last recorded raw packet and original proposal when
  available; the compact final ledger remains available and older trace files stay readable.
- **Offline reference scoring respects the target subject.** `coverage-audit --labels`
  accepts target subject IDs, an optional family and visible-label annotations. It reports
  background names separately and distinguishes missing targets, ambiguous answers,
  broader names and no answer. Reports include genus coverage, conditional accuracy,
  separate summaries for explicitly label-free photographs, and paired stored/replayed
  outcomes. Wrong-genus Wilson intervals are withheld for repeated case IDs. Unknown label
  visibility remains unknown, malformed reference metadata fails explicitly, and the old
  coarse counters remain available alongside detailed outcomes.
- **A trace says which review moved a verdict.** Run traces now keep every review pass in
  `review_rounds`: each reviewer's findings with their accepted or rejected status and
  reason, its recommended levels and its proposed ranking. That includes a pass a correction
  retry replaced, and the arbiter's. In a decision derivation, each `reviewer_recommendation`
  bound and each confidence step names the reviewer and finding behind it, and a
  recommendation with no accepted finding behind it is marked as such. Traces also record why
  a claim was withdrawn (`abstentions`), what suppressed arbitration, the plan, and the
  packet's subject kinds, inferences and flags. `trace_schema_version` is 2; a trace without
  the field is version 1. No verdict changes.
- **Replay a saved run with the reviews it recorded.** With `--replay`, the new
  `coverage-audit` option `--reviews recorded` gives each reviewer the review its trace
  recorded, so a change to how review binds a verdict can be measured offline. The default
  stays `neutral`. A record written before reviews were recorded is reported as not
  replayable that way; it is never replayed with neutral reviewers instead. The report lists
  what each replay had to reconstruct or go without (`replay_gaps`).
- **Bridge answers can survive a pause.** `bridge.py --cache-dir` stores completed answers
  and provenance in a separate persistent directory. Pod-local requests, leases and errors
  start fresh; matching completed calls replay after the inspection restarts.
- **Strict OpenAI and Foundry output schemas.** Both Responses and Chat Completions now
  request strict closed-object schemas with required fields and enums. Unsupported bounds
  are restated in descriptions and still enforced by the original Pydantic contracts.
  HTTP-success refusals and filtered output also use the content-policy exit code.

- **An inspection can have a time limit.** `DENDRO_DEADLINE_SECONDS` sets the wall-clock
  limit for one inspection; past it the run fails with its partial trace and no answer.
  Unset, there is still none, and a provider that never answers holds the case as long as
  each call's own timeout allows.
- **A content-filter refusal is told apart from a failure.** When an OpenAI-compatible
  endpoint refuses the photographs themselves (HTTP 400 from its content filter, as Azure
  OpenAI / Microsoft Foundry return), `dendro inspect` now exits with code 4 and says so,
  instead of code 1 with a traceback. The same photographs are refused on every attempt, so
  a batch runner can stop retrying. With `--json` the partial trace is still printed.
- **Current SDKs and bridge image uploads.** Optional extras now require OpenAI 3.51.0+
  and Anthropic 2.8.0+. The local bridge accepts temporary multipart image uploads,
  credential-scoped file references, expiry and deletion, OpenAI Responses and native
  Anthropic output schemas. The `anthropic` adapter reuses uploads across a run too;
  set `ANTHROPIC_IMAGE_TRANSPORT=inline` when using an older bridge. OpenAI bridge runs
  are available through the launcher, with `OPENAI_TIMEOUT_SECONDS` for long worker calls.
  Bridge parsing preserves changing instructions in later messages, and its usage
  envelopes carry cache writes without double-counting cached input. Existing local
  request evidence remains on disk after a temporary upload is deleted.
- **Upload SDK images once per run.** OpenAI and the direct Anthropic SDK adapter now
  upload prepared images through their Files APIs and reuse file IDs across calls and
  concurrent reviewers sharing credentials. OpenAI uses Responses with `store=False`;
  native structured output and Pydantic validation remain. Normal teardown deletes uploads
  on success, failure or cancellation, and each upload requests a one-hour expiry as a
  fallback. Near-expiry references are refreshed. Current SDKs with expiry support are
  required; `OPENAI_IMAGE_TRANSPORT=inline` and `ANTHROPIC_IMAGE_TRANSPORT=inline` retain
  inline image transport, including OpenAI-compatible Chat Completions endpoints.
- **Batch runs can read photographs from the results volume.** The batch worker accepts
  `DATASET_DIR`, a directory under `_datasets/` on the results volume holding
  `metadata.jsonl` and the images, pinned by the SHA-256 of that index, so a private photo
  set can be run without publishing it as a Hugging Face dataset. Every batch case now
  also keeps the engine's log beside its record, in `<run>/logs/<case>.log`.
- **Compare identification policy offline.** `coverage-audit --replay` now accepts
  `--no-require-discriminating-support` as well as `--require-discriminating-support`.
  Either explicitly overrides the configured setting for that replay; omitting both
  preserves it. Saved evidence can be compared without changing a live deployment or
  calling a model.
- **Wood evidence can be replayed.** Traces now retain the observed wood surface, which
  determines whether anatomy readings may support identification. Offline replay accepts
  older traces with no surface as unknown and flags changed evidence trust, instead of
  failing extractor validation on wood observations.
- **Closed bark and trunk vocabulary.** The extractor now chooses bark texture, pattern,
  surface marks, peeling, trunk form, burls and trunk age from fixed lists with plain
  descriptions (`knowledge/value_sets.yaml`), so the same bark is described with the same
  word that the cards match. Cards may only use listed values on those paths.
- **Age-specific card rules.** A rule can say it describes young, mature or old bark. Such a
  rule only counts against a taxon when the trunk was read at that age, so old furrowed bark
  no longer argues against a card whose diagnostic bark is young and smooth.
- **Eight sourced bark and trunk rules:** larch flaking bark with reddish inner bark, the
  dark rugged base of old birch, red oak's shiny-striped ridges, young walnut's smooth
  olive-brown bark, the orange tint in Robinia's furrows, lime's basal burls and sprouts,
  Norway maple's criss-crossing grooves and silver maple's shaggy strips. Each cites a quote
  checked against its page. They support a taxon; none names one on its own.
- **A pine log can be named.** A log has no needles and no cones, the only readings the
  Pinus card calls diagnostic, so every pine log ended as "insufficient evidence". The
  domain prompt says otherwise (section 14: "On a pile of logs you may go high if reddish
  bark, coniferous structure and typical log ends are all visible at once"). This is a
  specification-conformance fix and the implementation is the side that moved. A card can
  now declare a *diagnostic combination*: readings shared with other trees one by one that
  name the taxon when all are read together across at least two organs. Pinus declares two:
  pine bark with the pine cut end (a reddish core inside a wide pale sapwood band), and the
  prompt's own trio of pine bark, visible resin and light honey-coloured wood. Either
  permits the genus and raises no confidence: bark with a rough log end still answers at
  50–69/100. The answer says it was named on combined features, and for the weaker trio that
  spruce and larch are not excluded and what would settle it. `log-pile-pinus-001` expects
  genus again.
- **A pine or birch log is named from less.** A maintainer decision, not a literature
  rule, prompted by live photographs: a weathered pine stump on which three models read
  pine bark and abstained, and a felled birch stem named by two models and missed by one.
  Pinus gains a third, weakest combination: pine bark on a piece whose cut end shows clear
  annual rings, with no heartwood boundary or resin required. The bark does the separating
  and the answer says larch and spruce are not excluded by the wood. Betula gains two for a
  stem whose white pattern was not read: thin papery peeling with horizontal lenticels, or
  with a uniformly pale cut end. All permit the genus and raise no confidence. A log already
  named on a strong feature is no longer asked for a photograph that would only complete a
  combination.
- **Horse chestnut has a card.** *Aesculus* was the commonest street tree the pack could
  not represent: three models read its palmately compound leaf, proposed the genus and had
  it rejected as outside the knowledge base, and one then answered poplar. The new genus
  card names it from the leaf (five to seven leaflets from one point) or the spiny husk
  with its conker; sticky winter buds and plated old bark support. Sources are quoted on
  the card: Woodland Trust and Trees and Shrubs Online. The domain prompt does not name the
  genus, which is recorded as a documented exception.
- **Black locust is named from bark and leaf together.** Rope-like bark under pinnate
  leaves of rounded, untoothed leaflets now permits the genus as a diagnostic combination
  (Virginia Tech Dendrology, quoted on the card). Before, only a pod or paired spines could
  name it, so a tree in leaf ended as "insufficient evidence".
- **A genus name is understood when only one card answers to it.** A model that proposed
  "Robinia" for a black locust was turned away because the only card is the species
  *Robinia pseudoacacia*, and the tree ended as "insufficient evidence" with the right card
  never consulted. A broader name that exactly one card declares is now read as that card,
  with the claim capped at the level named. A name two cards share ("Juglans") is still
  reported and not resolved.
- **One solid reading can carry a doubtful one.** A diagnostic combination used to need
  every reading above low reliability. A weathered pine stump read its bark clearly and its
  rings only loosely, and stayed unnamed. A combination now needs at least one solid
  reading; readings that are all doubtful still name nothing.
- **A standing pine is named from its bark, at middle confidence.** Five of five standing
  pine trunks were read as pine by the model and left as "insufficient evidence", because
  only needles or cones could name the genus. A new bark reading, thick layered plates with
  an orange-brown to reddish face (`bark.plate_build = layered_orange_brown`), now names
  Pinus and answers at 50–69/100, never higher. Plain plated bark still names nothing.
  A maintainer decision; the bark description cites Woodland Trust.
- **Log look-alikes are checked the way a forester checks them.** Resin blisters in smooth
  bark (fir) and a dark core reaching almost to the bark (larch's very narrow sapwood) count
  against pine and block a pine log answer; a wide pale sapwood band counts against larch.
  New readings: thin orange flaking bark (the upper stem of Scots pine, supporting only,
  since young spruce bark is similar) and the two cut-end patterns. Sources are quoted on the
  cards: Gymnosperm Database, Wood Database and the CZU timber atlas.
- **Oak, spruce, fir, larch and Robinia logs can be named.** Each card declares the signs a
  forester reads from a log, as a diagnostic combination that permits the genus and raises
  no confidence: ring-porous wood with rays visible to the naked eye (oak); finely scaled
  bark with resin canals and no coloured core (spruce); resin blisters in the bark with no
  resin canals in the wood (fir); deeply fissured bark with a dark core in very narrow
  sapwood (larch); rope-like bark with a greenish-gold core in very narrow sapwood
  (Robinia). Pores, rays and resin canals count only from a prepared end grain. Rays visible
  on the cut end now count against ash, and an end grain without resin canals against
  spruce. Ash, the walnuts, the fruit trees, maples, poplars, lime, alder and mulberry gain
  no log rule: no source consulted supports naming them without leaves or fruit. Sources
  are quoted on the cards and were checked against their pages on 2026-11-12.
- **A leafless cherry or poplar can be named to genus from its bark.** Reddish banded bark
  with prominent horizontal lenticels names Prunus, and the answer says young birch is not
  excluded; white papery or tissue-thin peeling bark now counts against wild cherry. Pale
  bark with diamond-shaped lenticels names Populus; which poplar needs a leaf. Sources:
  Woodland Trust, checked 2026-11-12. The walnuts, lime, mulberry, apple, pear, apricot,
  cherry plum and the maples still need leaves or fruit: no source consulted gives a leafless
  sign for them that a look-alike does not share.
- **A log is asked for its cut end.** The next-photograph request for a log or pile used the
  standing-tree lists and asked for a needle or leaf macro. When the leading card declares
  log signs that are not all read yet, the request is now the photograph that would finish
  them — a clean, perpendicular cut end of the same piece, or its bark — and names the
  readings still owed. Standing trees are unchanged.
- **A dark base beside white papery bark agrees with birch.** The Betula card now lists the
  pale-above, dark-and-rough-below trunk as a supporting reading (Woodland Trust: the white
  bark "becomes black and rugged at the base"). White poplar shares it, so it names nothing
  alone.
- `dendro coverage-audit`: an offline report for stored run records. It gives each
  observation's coverage status, each proposal's admission outcome with its exact reason,
  and, with `--replay`, today's deterministic verdict for the recorded evidence. No provider
  is called.
- Pine knowledge from cited sources: the two-zone Scots pine trunk (supporting), plus
  contradictions separating pine, spruce and fir from each other's diagnostic needles and
  cones. See `docs/reviews/EVIDENCE-COVERAGE-2026-11-11.md`.
- A Juglans nigra (black walnut) card. A live upload of a planted walnut was answered
  Fraxinus from its diamond-fissured bark, while the nuts and pinnate leaves had no card to
  match. Black walnut and ash now name each other as confusions; opposite leaves
  contradict walnut. Placeholder content, unreviewed, built from standard descriptions.
- "All photos are of this one tree": an upload with field context and exactly one
  standing tree credits fruit and leaves photographed off the tree (picked up beneath it)
  to that tree as `user_attested`. Such evidence counts as capped support: it can back
  an identification but cannot settle one or reach high confidence, and the answer says
  which observations were counted on the uploader's word. Models cannot set this status.
  With two trees in frame nothing is moved. The upload runner passes `field_context` from
  the manifest as `--field-context`.
- Open-world hypotheses are now told to the reader. With `DENDRO_OPEN_WORLD_DISCOVERY`
  on, a taxon the model proposes with trusted support but no knowledge card was kept only
  on the structured decision. The answer now adds "Outside this knowledge base: <taxon>
  (<level>) is also consistent with N trusted observation(s) ..." (Ukrainian: "Поза цим
  довідником ..."), says it was not checked by any feature rule and did not shape the
  verdict, notes when the model ranked it above the verdict's taxon or an external
  reference recognises the name, and points at `dendro draft-card`. `StructuredFinalResult`
  gains `open_world_candidates` (taxon ids). Verdicts are unchanged.
- `CaseResponse.consistency_issues`: machine-readable codes for every way the rendered
  answer disagrees with its own decisions (mismatched resolution, confidence or band, a
  verdict missing its band, a restraint voice framing a 95-100 claim). Empty on a consistent
  answer; checked on every run by the tone layer.
- Evidence provenance in the run trace: `evidence_observations` (subject, reading, trust and
  tier per observation; tokens only) and `candidate_validations` (support admitted per
  candidate, and refused support with its machine-readable reason, previously only a log
  line). Provider call records keep `validation_errors` (field path and error type per
  failed attempt).
- A failed run in `dendro inspect --json` prints `{"error", "trace"}` with the partial trace,
  and batch case records keep it as `failure`; a failed case used to keep a stderr tail only.
- `scripts/eval/audit_archive.py`: offline audit of archived run results (completion and
  failure classes, answer/decision contradictions, high-confidence policy flags,
  resolution/abstention distributions, latency, tokens, estimated cost). No model calls.
- A direct Claude API adapter, `anthropic-sdk` (`DENDRO_<ROLE>_PROVIDER=anthropic-sdk`),
  alongside the existing `anthropic` adapter, which is unchanged and still serves the
  agent-provider bridge. It uses native structured output, an explicit effort level
  (`ANTHROPIC_EFFORT`, default `high`) and server-side refusal fallback
  (`ANTHROPIC_FALLBACKS=off` disables it), and defaults to `claude-opus-5-5`. Its key is
  `ANTHROPIC_SDK_API_KEY`, falling back to `ANTHROPIC_API_KEY` outside agent-provider bridge
  pods (whose `ANTHROPIC_API_KEY` is a placeholder). On AKS the deploy workflow publishes the
  `ANTHROPIC_API_KEY` repository secret to the cluster. Refusals and truncated output fail
  the call as structured-output errors that name the cause.
- The `candidate_validation_filtered` warning and `CandidateValidationResult` now carry
  `dropped_support_details`: for each supporting evidence id a known taxon's card does not
  admit, the taxon, the id, and why — an unresolved or foreign reference, untrusted evidence, a feature path the
  card does not declare, or a value the card does not declare for that feature. A value
  mismatch reports the model's original feature and value beside the card's expected values,
  so a vocabulary near-miss is visible instead of only the bare id in `dropped_evidence_ids`.
  Diagnostics only: admission, ranks, scores and every decision are unchanged, and no value
  is mapped onto a card's vocabulary.
- `DENDRO_IMAGE_MAX_EDGE_PX` sets `GraphConfig.image_max_edge_px` from the environment: a
  pixel bound, or `original` to send files untouched. Unset keeps the 1568 px default.
- The agent worker logs the pixel size and byte count of every image it hands to an agent,
  and `--codex-enable FEATURE` passes `--enable FEATURE` to Codex (for example
  `image_detail_original`, which skips Codex's own downscaling on models that support it).
- `EscalationPolicy.review_every_decision` (environment `DENDRO_ARBITER_EVERY_DECISION`)
  calls the arbiter on every case that reaches the escalation gate, including when every
  subject abstained. The arbiter still only proposes findings that must pass admissibility;
  the final decision remains deterministic code. Off by default, so the public evaluation
  suite's escalation metrics are unchanged; it costs one arbiter call per inspection.
- `deploy/k8s/` holds container images for running inspections as Kubernetes batch Jobs:
  a batch image (the CLI plus `scripts/batch/`, which runs one dataset photograph or one
  uploaded case per pod) and an agents image on top of it. Pull requests into `main` build and
  smoke-test both. A deploy workflow builds them in Azure Container Registry, starts a smoke
  run on the cluster through its control function, and reports the result and pod logs. A pull
  request into `main` from a maintainer deploys at once; anyone else's waits for a maintainer's
  approval. Only pushes to `main` and manual runs make the images the cluster's default. See
  `deploy/k8s/README.md`.
- **Open-world discovery** ([#10](https://github.com/Dendro-Inspector/Dendro-Inspector/issues/10)),
  behind `GraphConfig.open_world_discovery` (`DENDRO_OPEN_WORLD_DISCOVERY`), **off by
  default**. Off, nothing below takes effect: every public evaluation case produces the same
  verdicts, composition records, node path and reader text as before, and an integration
  test injects an uncovered leader into every case's proposal to hold that.
  On:
  - A proposed taxon with no card is retained as an `OpenWorldCandidate` instead of being
    discarded, when at least one cited observation survives as trusted, same-subject,
    readable, non-colour evidence. It is reported on the verdict
    (`FinalDecision.open_world_candidates`) and in the reader's limitations, and is never
    admitted or selected. Resolution is capped by the support's evidence tier, score below
    `strong`, image confidence below `high`.
  - A name a card declares only as a broader identity or alias (`juglans`, `walnut`) is
    retained as *covered* (`covered_by`, with the declaring cards' local reference status)
    rather than dropped or reported as missing. Admission still matches card ids only.
  - A subject held back only by the knowledge-coverage gate reaches the candidate
    generator, and a run that admits nothing goes from the generator to the final decision
    without reviewer or arbiter calls. The generator is told which subjects have no card in
    play and how to name a taxon no card describes (a rule in
    `prompts/nodes/candidate-generator.md`, active only when the case context carries the
    open-world section the code adds with the flag on). The node prompt's hash changed: a
    deployment pinning its own prompt manifest must re-seal it (`dendro prompt-seal --write`).
  - A subject with no admitted candidate reports `knowledge_coverage_gap` when its evidence
    fell outside every card or an uncovered hypothesis rests on such evidence. Naming an
    off-card taxon on evidence the cards can represent stays `insufficient_evidence`.
  - An uncovered taxon the model ranked above the admitted leader caps the verdict at genus
    (`open_world_outranked`) only when it is congeneric with the leader, cites the
    observation the leader's claim rests on at its strongest tier, **and** is
    `externally_verified`. A shared observation proves both hypotheses cited it, not that
    both fit it, so an unchecked name — `juglans_fictitia` — never moves the verdict. Any
    outranking hypothesis that does not cap is reported as competing and flagged with
    `FinalDecision.open_world_conflict`. No authoritative source ships, so in this release
    the cap cannot fire and every such case is flagged instead.
- **Reference status**, a separate dimension from image-identification confidence:
  `local_reviewed`, `local_unreviewed`, `externally_verified`, `provisional`, `disputed`,
  `unavailable`. A selected taxon always reports its card's status in
  `FinalDecision.reference_status`; every shipped card is `local_unreviewed`. No status ever
  moves a confidence band.
- Reference verification for open-world candidates through a `ReferenceSource` protocol.
  Each citation records source, trust, HTTPS URL, retrieval time and the matched and
  conflicting features. `externally_verified` requires a record this system retrieved from
  an authoritative service itself (`SourceTrust.AUTHORITATIVE_RETRIEVAL`). The one source
  that ships, `DENDRO_REFERENCE_RECORDS`, reads saved records and is `operator_supplied`: it
  can dispute a hypothesis but a match from it stays `provisional`. Only a documented feature
  the photograph contradicts disputes a hypothesis, and any one source disputing outweighs
  the others. A synonym is the same taxon under an older name: it is followed to its
  accepted name in the same source, and both records are cited. An unresolved name stays
  `provisional`. A feature path a record documents twice is merged, not overwritten.
  Records carry no free text, are discarded whole when invalid and never reach a model
  prompt. No live online client ships.
- `dendro draft-card TAXON --references FILE` drafts a card from a saved reference record
  into `knowledge/review-queue/`, which the loader never reads. Drafts are always
  `unreviewed` and `placeholder_content: true`, and every documented feature becomes a
  supporting rule citing its source, never a strong one.
- `GraphConfig.deadline_seconds` bounds the wall-clock time of one inspection. Off by
  default, since each adapter already has a per-call timeout and local models can be slow.
  On expiry the node in flight is cancelled, recorded in the trace as failed with detail
  `cancelled`, and the run fails with `GraphExecutionError`; no partial answer is returned.
  A node's own `TimeoutError` is not reported as the run deadline.
- An image file larger than `MAX_IMAGE_FILE_BYTES` (32 MiB) is refused with
  `ImageTooLargeError` before it is read, with or without the `images` extra. At most the
  ceiling plus one byte is ever read.

### Changed

- **A subject the extraction named and never saw no longer gets a verdict.** An
  extraction sometimes lists a subject that has no observation and appears on no
  photograph, beside the one tree the photographs show. Each got its own "insufficient
  evidence" section, and its presence made a single-subject case read as one with several
  subjects and no designated target. Such a subject is now left out of the evidence
  packet when another subject has evidence; the trace's raw packet still lists it. A
  subject that names a photograph is kept even with nothing read on it, and a packet in
  which every subject is unseen is unchanged. No verdict about an observed subject moves:
  on 36 stored runs, four such sections disappear in three and every other answer is the
  same.
- **A heart-shaped leaf no longer counts against linden.** `knowledge/vocabulary.yaml` now
  declares linden's serrate heart-shaped leaf (`cordate_serrate`) a narrower reading of a
  heart-shaped leaf (`cordate`), as the domain prompt describes both. A leaf read as
  heart-shaped, with its margin unread, used to disagree with the linden card's own strong
  feature and remove the card from play; now it is compatible with it. It still does not
  support linden, which needs the serrate reading. With
  `DENDRO_SEMANTIC_RETRIEVAL=true` the same reading shows the linden card to the candidate
  generator.
- **A loose part is credited to a tree only on an explicit statement.** `--field-context`
  no longer credits fruit, leaves or twigs photographed off the tree to the single tree in
  the upload, and submitting several photographs together never did mean they show one
  tree. To have a fallen fruit or a picked leaf counted, say which photographs show the part
  and which show its tree: `--attest-part 3,4=1` on the command line,
  `CaseInput.part_attestations` for API callers, `part_attestations` in an upload manifest.
  The statement names its tree through photographs, so it works with several trees in one
  upload, and with none or two trees in the named photographs it credits nothing. A reading
  the extractor could not place (frame edge, background, a neighbouring branch), could not
  see or did not trust stays where it was filed, as does anything filed under another tree,
  a log or a wood sample. Credited evidence is still capped support, and the answer still
  says which observations were counted on the uploader's word. The trace keeps the outcome
  of every statement beside the evidence it shaped: the tree it named, each reading it
  credited and from which subject, and each one it left alone with the reason.
  `--field-context` keeps its other effect: it restrains contradiction of your own version.
  A stored run that was credited under the earlier rule replays without that credit, and
  the replay report says so.

- **Pine bark is read by its build, not its colour.** The layered-plate reading
  (`bark.plate_build = layered_orange_brown`) was described as orange-brown to reddish, so
  a pine trunk photographed in forest shade, where the same plates look grey-brown, was
  left without it and stayed unnamed. The description now leads with the structure — thick
  plates of many thin layers with stepped, flaking edges and deep dark fissures — and says
  the face is grey-brown in shade or on a mature lower stem (Gymnosperm Database: "Bark on
  lower stem thick, scaly-plated, grey-brown"). The extractor is also told that the bark
  paths describe different aspects of one trunk and are each to be considered, and that a
  structural value is not withheld because shade muted the colour. The token keeps its
  name. Larch remains the look-alike on bark alone.
- **A card's confidence exception is no longer cancelled by its own high-confidence
  requirement.** The pine card answers layered orange-brown bark at middle confidence, yet
  every reviewed run reported it at 50–69: the exception lifted the bark ceiling to medium,
  and the code-raised "needles or cones are required before high confidence" finding then
  charged a step and returned it to low. That requirement gates high confidence, which a
  separate cap already enforces. When a card-declared exception applies, the finding is
  still recorded and shown but no longer lowers the confidence; the trace lists its step as
  not applied. Claims without an exception are charged as before, and no exception reaches
  high while its card's requirement is unmet. The implementation moved; the pine card and
  the domain prompt did not.
- **A reviewer's rerank cannot bury a diagnosed tree.** A reviewer moved poplar, matched on
  coarse bark and a massive trunk, above a birch with white papery bark, and the interim
  verdict became "insufficient evidence". A rerank is now withheld when it would put a
  candidate with no diagnostic evidence above an uncontradicted one that has it. The
  reviewer's finding and any confidence it lowers still apply; the trace records the rerank
  as `withheld`. Off under the legacy `require_discriminating_support: false` policy.
- **Reviewers are told when a card-declared diagnostic reading was earned.** They were shown
  that the Betula card has a bark exception but not that the evidence had earned it, and
  recommended medium or low for "bark alone" in three recorded runs. Their context now lists
  each earned exception or combination with its evidence ids and limits. Where nothing is
  earned no section is added; the card data every reviewer receives does gain the new
  `diagnostic_combinations` field, empty on the cards that declare none.
- **Free-text limits are stated to the model in words.** Short text fields such as a
  finding summary now carry their 400-character limit in the schema description on every
  provider. An OpenAI arbiter overran the limit on its first attempt in three live cases
  out of three, costing a repair call each time.
- **Moss, lichen and trunk age are not knowledge gaps.** `bark.epiphytes` and
  `trunk.life_stage` are reported as context instead of inflating the coverage-gap count.

- **Every taxon card is reviewed.** The remaining 24 cards record an AI-assisted botanical
  review dated 2026-11-11 and are no longer placeholders. New diagnostic readings name a
  taxon: beechnuts in a spiny husk and long pointed buds (Fagus), the three-lobed nutlet
  bract (Carpinus), the bracted nutlet (Tilia), hanging thin-scaled cones (Picea),
  long-stalked cherries (Prunus avium), the splitting husk and thin wrinkled nut (Juglans
  regia), the round coarsely toothed leaf (Populus tremula) and the flattened petiole
  (Populus). Traits shared with other trees now only support: horizontal lenticels for
  wild cherry, a generic nut for common walnut, rounded or heart-shaped leaves for poplar,
  the flattened petiole for aspen. Cards that had no contradictions gain them, for example
  pear fruit against apple, palmate leaves against oak, and black walnut's ridged nut
  against common walnut. No public evaluation decision changed.
- **Robinia and Fraxinus are reviewed local knowledge.** Both cards, their feature rules
  and broader identities record an AI-assisted botanical and implementation review dated
  2026-11-11, using general botanical knowledge and source descriptions already recorded
  in the files. Their provenance confidence is medium and `placeholder_content` is false.
  Answers using these cards no longer carry the placeholder warning solely on their
  account. Review metadata does not increase identification confidence.
- **Maple covers box elder and rules out plane tree.** Acer is reviewed: a palmate leaf or
  paired samara still names it, and box elder's few coarse or lobed leaflets now do too.
  Alternate leaves and bristly fruit balls (London plane) mark a maple answer as conflicting,
  as do ash's single-winged samara and finely serrate or entire pinnate leaflets. Rules cite
  Virginia Tech Dendrology and USU TreeBrowser.
- **Ash needs discriminating evidence.** The single-winged paddle samara and seven or more
  finely serrate leaflets are the Fraxinus card's strong features, so a male tree (no
  samaras) is still named from an attached leaf. Opposite pinnate leaves alone also fit
  Acer negundo, whose few coarse or lobed leaflets now rule ash out; black buds describe
  F. excelsior rather than every ash. Both remain supporting.
  Brown buds no longer veto otherwise supported ash. Rules retain the recorded Virginia
  Tech Dendrology and USU TreeBrowser provenance.
- **Robinia pod detail is explicit.** A flat, oblong, smooth pod read as 3-8 cm has its own
  diagnostic token; generic flat pods remain supporting. Paired stipular spines remain
  strong matches but keep the existing silhouette ceiling when used alone. Generic thorns
  no longer veto the card, while incompatible branched-thorn readings still do. Flowers
  are deferred until an evidence tier and attachment contract are defined. The card retains
  its recorded flora provenance.
- **Common names are matched as whole phrases first.** "Black locust" names Robinia,
  "black walnut" names Juglans nigra, and negation applies to the whole name. Fragments such
  as "black" no longer match unrelated longer aliases; "locust" alone remains unrecognised.
- **Tree names are English and Latin only.** Answers name a taxon as "Robinia pseudoacacia
  (black locust)" or "Pinaceae (pine family)" instead of the Ukrainian common name. A user's
  own version is recognised by its English common name or Latin name ("oak", "Quercus");
  Ukrainian names such as "дуб" are no longer matched and are ruled `possible`, the same as
  any name without a card. No decision changed; `public-v0.10.0` display names refreshed.
- **A taxon is named only on evidence its card calls diagnostic.** A candidate supported
  only by features its card lists as *supporting* (for example plated bark, which pine shares
  with spruce, fir and sycamore) is still kept and reported, but the answer is "insufficient
  evidence". The answer says why, which genera remain consistent, and which photograph would
  separate them. On replayed runs this removed every wrong genus (7 to 0 over 13 labelled
  photographs) at the cost of one correct answer that had rested on shared bark.
  `DENDRO_REQUIRE_DISCRIMINATING_SUPPORT=false` restores the old policy for comparison.
  Eight public cases changed expected resolution deliberately; new baseline
  `public-v0.10.0`.
- Several readings of one organ (three descriptions of one bark) now count as one piece of
  evidence, not several.
- The colour warning names the organ that was read for colour instead of always saying
  "bark or wood".
- Firewood material groups with visible, subject-scoped `context.material = split_firewood`
  now request end grain and bark from one labelled piece instead of foliage. The photo
  planner follows the existing wood-photo policy; taxonomic thresholds are unchanged.
- Batch summaries expose all successful subject outcomes in `subject_summary` and preserve
  per-subject decisions in CSV rows. Legacy first-subject fields remain available. Upload
  reports no longer require dataset metadata, and projected API exports retain their
  decisions while unreported usage stays unknown.

- Answers are now in English by default. The `inspect` CLI's `--lang` defaults to `en`, a case
  without a locale is composed in English, and the English domain prompt now states English as
  the default answer language (re-sealed in `prompts/versions.yaml`). Pass `--lang uk` (or
  `lang=uk` on an upload) for Ukrainian answers.

- The active domain prompt is now English: `prompts/domain/system-prompt.en.md`, a line-for-line
  translation of the Ukrainian original, sealed by `prompts/versions.yaml`. Every evidence token
  is byte-identical to the original. The Ukrainian original `prompts/domain/system-prompt.md` is kept unchanged as the
  authoritative specification and can be selected with
  `DENDRO_DOMAIN_PROMPT_PATH=prompts/domain/system-prompt.md` and
  `DENDRO_PROMPT_MANIFEST_PATH=prompts/versions.uk.yaml`. The domain prompt hash in execution
  traces changes accordingly.
- Batch reports distinguish unreported token usage from a measured zero, include measured
  usage from failed cases, expose per-counter case coverage, and correctly average the two
  middle durations for an even-sized batch.

- A model reviewer's `critical` + `abstain` finding that cites no evidence no longer
  withdraws a claim on its own. It is still accepted and still critical, but it no longer
  routes straight to abstention — which, once every subject had abstained, also skipped the
  arbiter. The run proceeds to the escalation gate instead, where the
  `unresolved_contradiction` hard trigger calls the arbiter, and the subject abstains only
  if the arbiter's own accepted findings independently request it. If arbitration does not
  run (disabled or switched off), the subject abstains as before. A finding that cites
  admitted evidence, or one raised by code, abstains directly exactly as before.
  `ReviewSynthesis` gains `unverified_abstention` to record the held finding;
  `unresolvable` now means the grounded case only. No public evaluation case moves: the one
  abstention case cites its evidence.
- The input guard now scans metadata **keys** as well as values, and image media types.
  Both are rendered into every model prompt beside the text it already scanned. Token-shaped
  fields are scanned with `_`, `-`, `.`, `:`, `/` and `+` read as spaces, so a sentence packed
  into one key (`ignore_all_previous_instructions`) is recognised; filenames get the same
  treatment.
- **Input contract:** a `CaseInput.metadata` key must now be a bounded ASCII field name
  (`^[A-Za-z0-9][A-Za-z0-9 _.:-]{0,63}$`; spaces stay legal for EXIF-reader keys such as
  `Image Make`), and `ImageRef.media_type` must be an `image/*` MIME type. Inputs outside
  these shapes are rejected at validation instead of reaching a prompt or a provider request.
- **Input contract:** `CaseInput.metadata` now holds at most 64 entries of at most 400
  characters each. The mapping is rendered into every model call of a run, so its size
  multiplies by the call count; a curated EXIF subset fits, a raw dump should be filtered by
  the caller.

### Fixed

- **A photograph edge above 8,000 px no longer fails an inspection on the Claude API.**
  The API answers 400 to the whole call for one image with an edge above 8,000 px, and
  `DENDRO_IMAGE_MAX_EDGE_PX` accepts more, because other providers take it: a deployment
  set to 8192 lost every `anthropic-sdk` inspection that held one such photograph. That
  adapter now sends a configured edge above the limit as 8,000 px. Other adapters are
  unchanged, and so is `original`, which is still sent untouched and still refused there
  when the file is larger.
- **Inspections on OpenAI and Foundry no longer fail at candidate generation.** A
  description added to the candidate score made its schema a `$ref` beside `description`,
  which strict structured output refuses: Foundry answered 400 `$ref cannot have keywords
  {'description'}` and every inspection on that route ended as a provider failure after
  evidence extraction. The strict OpenAI translation, which the Codex bridge shares, now
  replaces such a reference with its definition, keeps the description, and drops a
  definition nothing points at any more. No contract and no verdict rule changed.
- **`arbiter_changed_*` no longer reports a change the arbiter did not make.** The flags
  compared every subject found on either side. A subject with no candidates has a final
  verdict and no provisional one, so its presence alone counted as a change of status,
  taxon, resolution and confidence. The flags now compare only subjects with a verdict on
  both sides, and `arbiter_comparison` lists the compared, changed and one-sided subjects.
  `correction_changed_*` had the same defect and gains `correction_comparison`. When no
  subject has a verdict on both sides the flags are unset.
- **A Claude Code usage limit stops the request instead of being retried for hours.** The
  bridge worker treated "You've hit your 5-hour limit · resets …" as a short rate limit:
  it asked again every 90 seconds until the limit reset, the bridge kept the call waiting,
  and the case ended with `image file is unavailable` once its uploads expired. Any "hit
  your … limit" message, and the `usage_limit_reached` error field, are now the terminal
  quota failure the monthly-spend and session limits already were: the bridge answers
  `424` at once, and the failure names the limit and when it resets.
- **An uploaded photograph that expired is uploaded again.** The `anthropic` and
  `anthropic-sdk` adapters repeat a call once with fresh uploads when the provider answers
  that an image file no longer exists, which happens when a call waits for its answer
  longer than the one-hour file lifetime. A file that is still missing afterwards is
  reported as that, no longer as an unknown model.
- **Two reviewer fields state their rule in words.** A recommended candidate's `score`
  (`weak`, `moderate` or `strong`) and a finding's `finding_id` format are now also given as
  schema descriptions. On an endpoint that treats the schema as advice, 23 of 320 calls in
  one set of runs needed a repair call, 16 of them over one of these two fields.
  Validation is unchanged: other values are still rejected.
- **Batch records for uploads and failures are complete.** An uploaded photo set now keeps
  the engine's log in `<run>/logs/<case>.log`, as a dataset case already did. The run
  summary counts the model calls and tokens of a failed case from its failure report;
  they were left out, so a run with failures under-reported what it had spent.
- **SDK image transport and accounting.** OpenAI places shared policy and labelled images
  before changing node instructions so the image prefix can be reused when the model and
  output format permit caching. OpenAI and the direct Anthropic SDK adapter detect the
  actual JPEG, PNG, GIF or WebP MIME type from image bytes before preparing and sending
  them; a PNG with a JPEG filename or MIME hint is no longer sent as mislabeled JPEG or
  needlessly converted to it. The CLI infers MIME hints from filename extensions.
  Anthropic input-token totals now include cache reads and writes, with writes preserved
  separately as `cache_write_input_tokens`, including across repair attempts. Older
  Anthropic trace totals omit these categories and are not directly comparable.

- `unresolved`, `not_resolved`, `unreadable`, `not_seen` and `none_seen` are now treated as
  failed readings, not as readings that disagree with a card.

- A value that says a feature could not be read (`numerous_not_countable`,
  `not_determinable`, any `..._not_<x>able`) no longer counts as a reading that
  disagrees with a card. On the live walnut upload it vetoed Juglans nigra, although the
  nuts, husk and leaflets matched the card, and the answer fell back to Fraxinus.
- With field context, the answer no longer says that fruit or leaves "could not be traced
  to this trunk" about evidence it counted on the uploader's word, nor "nothing above bark
  level is resolvable"; it says that evidence weighs no more than bark.
- An open-world hypothesis whose name a card already declares (a genus of a carded species)
  is no longer called "Outside this knowledge base" with a pointer to draft a card that
  exists. It now reads "Also proposed: <taxon> ... The knowledge base knows it only as a
  broader name on <card>". Found on the first live open-world run: golden-020 retained
  `robinia`, which `robinia_pseudoacacia` declares, beside a genuinely uncovered `salix`.
- High confidence can no longer rest on a single supporting feature. A new deterministic
  `corroboration_cap` confidence step caps a claim at medium unless its admitted support spans
  at least two independent, reliably read features (domain prompt section 6: 85-94 is
  "leaves and bark visible"). The same feature read twice, or an inference restating its
  observations, counts once. Fruit, seed, cone or acorn evidence and card-declared diagnostic
  readings keep their reach. In the post-deploy batch, golden-060's sapling reached `high`
  on one `leaf.shape` reading and was held back only by a reviewer's recommendation.
- Constraints the Anthropic structured-output dialect drops (`maxLength`, `maxItems`, numeric
  bounds) are restated in the field description. The Sonnet regression gate retried a
  reviewer in all nine cases on finding summaries over the 400-character limit the model
  was never shown.
- Traces from container images record the commit they were built from
  (`DENDRO_CODE_COMMIT_SHA`, stamped by the AKS deploy) instead of `code_commit_sha: null`.
- `AuthorityCheckTrace.outcome_stage` (`pre_review`) states that `actual_outcome` and
  `counterfactual_outcome` are computed at the attachment gate, before review and
  arbitration, so they are not read as the final decision.
- The needle-ownership photo request says what it asks: whether the needle-bearing shoot in
  frame connects to this subject (it is raised for trunks beside a separate conifer branch).
- A card-declared 95-100 confidence exception now uses the 85-94 band while an admitted
  look-alike from that card's `common_confusions` remains unresolved, even below the nearest
  alternative. Trusted, subject-scoped evidence must rule the look-alike out before the top
  band returns; weak readings and uncertain attachment cannot do so. This implements the
  domain prompt's section 6 requirement for no serious alternatives and its white-poplar
  check for birch-like bark. The selected taxon and confidence category stay the same.

- A white-papery-bark birch identified at 95-100/100 through the card-declared confidence
  exception is no longer delivered with two sentences denying it. The cautious voice ("I would
  not claim 95+ here") was chosen for every bark-tier answer, and the bark-only finding said
  bark "supports a candidate but cannot confirm one" even when the exception had lifted the
  ceiling. All eight high-confidence decisions in the Golden-100 Sonnet 5.5 run carried both.
  The voice now follows the band, and the finding states the exception and its resolution
  limit instead. Bark-only answers without the exception are unchanged.
- Structured-output failures where a model wrote prose into token fields (`lighting`,
  `white_balance`, `context_limitations`, `missing_decisive_features`; golden-003, 046, 048).
  The token rule now travels as a schema description, which survives structured-output
  dialects that drop `pattern`; those fields document example tokens; the extractor and
  candidate prompts say where prose belongs; and the repair retry names each failing field,
  the value it got, the rule in words and whether the error is formatting or semantic. The
  token pattern itself is unchanged: the archived prose is still rejected.
- A structured-output call whose remaining errors are all formatting errors gets one extra
  targeted repair attempt (three instead of two by default). Exhausting the call fails the
  whole case, and the job then re-runs all of it: golden-003 spent three full case attempts
  dying on the same token. Semantic errors, refusals and truncation keep the configured budget.
- The agent bridge (`scripts/agent-provider/bridge.py`) accepts the Anthropic key as an
  `Authorization: Bearer` header as well as `x-api-key`, as the real API does. Anthropic SDK
  releases on API version 2026-10-21 send only the bearer form, so the bridge rejected every
  request from the Anthropic adapter with `401 invalid x-api-key`. A Codex failure now also
  reports the reason Codex printed on stdout (with `--json`, stderr holds only progress).
- The OpenAI adapter works against Azure OpenAI and Microsoft Foundry endpoints. It sent
  the chat-completions `metadata` field (node and role tags) to every endpoint, and those
  services reject it with HTTP 400 unless `store` is enabled. It is now sent only to
  `api.openai.com`.

- With the `images` extra, a transmitted image no longer carries embedded metadata. A
  photograph already within `image_max_edge_px` was sent as the original file, EXIF (GPS
  position, device identity) included; it is now sent untouched only when it carries
  nothing but pixels, and re-encoded like a larger one otherwise. A re-encoded JPEG also
  kept its free-text comment, because Pillow writes it back by default; that is dropped too.
  Without the extra, originals are still sent as they are, and the warning now says so.

## 0.9.0 — 2026-10-07

The package, graph, deterministic policy and public baseline move together to `0.9.0`
because less of what a model says about itself can now reach the verdict: a candidate's
support strength is adjudicated against its own card rather than taken from the model's
label, the escalation gate decides on the verdict the graph would return rather than on the
proposal, a contradiction needs identification authority before it can reject the user's
version, abstention is visible and costs a resolution level, and a hedged claim is ruled on
as the user wrote it. Prompt bytes and model routing are unchanged. One frozen decision
moves — `apple-with-fruit-001` now calls the arbiter, with its taxon, resolution, confidence
and status unchanged — and five new cases take the public suite to twenty-four, all passing
with zero overconfidence. A deployment that carries its own prompt manifest must re-pin its
`policy_revision` to `0.9.0` after reviewing compatibility; a manifest bound to `0.8.0` is
refused rather than upgraded.

### Changed

- The escalation gate now computes and stores the deterministic verdict the graph would
  return before it decides whether to call the arbiter. High-confidence provisional verdicts
  therefore reach arbitration even when every internal reviewer passes silently; the
  broad/low-risk cost suppressor applies only below high confidence.
- A candidate's support strength is now adjudicated against its own taxon card from the
  evidence that survived admission, and the model's label can only lower it, never raise it.
  Confidence and the `identified` status therefore follow visible features rather than the
  primary model's self-assessment. No frozen public case moved: every recorded fixture's
  scripted strength already matched its scripted support, which is why a case exercising a
  label that outruns its evidence had to be written.
- Candidate generation receives only taxon cards with exact, trusted, non-colour support
  on usable subjects, plus comparisons among those cards. Retrieval has no top-k cutoff
  and preserves every taxon that the existing admission rules could accept.
- A taxon card declares its own confidence exceptions. `TaxonCard.confidence_exceptions`
  names the required feature *and* value, the narrowest claim the exception may carry, and
  how far it lifts the evidence-tier ceiling. Betula declares
  `bark.pattern = white_papery_with_black_marks` as `very_high` at genus, which is what
  section 6 of the domain prompt lists among its 95–100 examples and what section 14
  permits; a confidently read birch trunk is reported there instead of being held at 50–69
  by the bark ceiling. The exception is narrow by construction: pale bark earns nothing, a
  distant trunk the extractor was unsure of earns nothing, generic peeling bark earns
  nothing, no exception reaches a species claim, and a card the same packet contradicts
  earns nothing. The lift is recorded in the trace as its own `diagnostic_exception`
  confidence step.
- Frozen decision movement: `apple-with-fruit-001.arbiter_used` changes from `false` to
  `true`. Its selected taxon, status, resolution and confidence do not move. Five cases are
  new, so none moves a frozen decision: `silent-reviewers-high-confidence-001` locks the
  provisional-verdict path directly, `unattached-contradiction-claim-001` and
  `abstention-visible-001` lock the contradiction-authority and abstention rules below,
  `strong-label-thin-support-001` locks the adjudicated strength above and
  `disjunctive-user-claim-001` locks the hedged claim. The public suite stands at twenty-four
  cases with zero overconfidence.

### Added

- `Abies` (ялиця) joins the demonstration pack and the Eastern Europe region, with the bark
  characters a live case photographed and no card could represent: round-oval scars, resin
  blisters and thin irregular edge-lifting flakes. Like `larix`, it is not named in the
  domain prompt and its file header says so. `Abies` and `Picea` name the same
  `needles.attachment` path with different values — a fir needle leaves a flat round scar, a
  spruce needle sits on a woody peg — so one reading of that feature now rules the other
  genus out instead of leaving two weak candidates to be argued over.
- A subject whose resolvable features no taxon card describes now ends in its own outcome,
  `knowledge_coverage_gap`, instead of being reported as a weak photograph. The verdict
  names the knowledge base rather than the frame, lists the features that fell outside it,
  and still asks for the next useful photograph. The run stops at the evidence gate for that
  subject: with no card the admission boundary could open, the candidate generator has
  nothing to rank, so no candidate, reviewer or arbiter call is made. A gap alongside a card
  that can still be ranked changes nothing — both conditions are required.
- Run traces record what a photograph showed that no knowledge card can represent, split
  into features no card declares at all and features whose value no card lists. Recorded on
  every run, including runs with no gap, so the figure can be compared across a suite.
  Readers are told about it too: a verdict limited by the reference data now says so, rather
  than leaving the impression that the photograph was at fault.
- Run traces record how each verdict was composed: every resolution bound considered and
  the one that bound, every confidence step applied or skipped, and where a rerank came
  from. They also record when a user's claim named a taxon only to deny it, since the
  verdict then rules on no version at all.
- Run traces retain the per-subject provisional verdicts shown to the arbiter and record
  whether arbitration changed status, taxon, resolution or confidence. Runs that did not
  call the arbiter leave those change fields empty rather than reporting a false comparison.
- Run traces record what each model call spent: input, cached-input and output tokens, and
  the cost the provider itself reported. Nothing is estimated from a price table, and a
  provider that reports nothing leaves the fields empty rather than zero, because silence
  and zero are different facts. Counts cover every attempt a call made, matching the
  duration recorded beside them, so a repaired call does not understate what it used.
- Run traces record `critical_path_ms`: the wall time no amount of concurrency could
  remove, being every serial node plus the slowest member of each reviewer fan-out. Read
  against the run's total duration it says what running the three reviewers together
  actually bought.
- `scripts/bench/` summarises those traces and, separately, local agent-bridge state:
  per-node latency, prompt size, token accounting, escalation reasons and arbiter verdict
  changes per trigger. Both scripts read local files only, need no credentials, and make no
  model calls.
- The Gemini adapter can use the Vertex route, the one a Cloud billing account and its
  credits apply to. Point `GEMINI_ENDPOINT` at the Vertex publisher path and set
  `GOOGLE_ACCESS_TOKEN`: the adapter sends the bearer credential that host accepts, a token
  wins over `GEMINI_API_KEY` when both are set, and a Vertex endpoint with no token fails
  before the request instead of after it with a `401` that reads like a bad key.
  `GEMINI_THINKING_LEVEL` passes a thinking budget through when set; an unknown value is
  rejected by the API by name, not guessed at locally.
- `OPENROUTER_DATA_COLLECTION` selects whether OpenRouter may route a request to an upstream
  that logs submitted content. It defaults to `deny`, so photographs are not sent to a
  training-data endpoint unless an operator opts in, and an unrecognised value is refused
  rather than guessed. OpenRouter requests additionally require parameter-compatible
  routing, so an upstream that silently drops the structured-output request is not selected.

### Deprecated

- `EscalationPolicy.suppress_when_insufficient_evidence` is retained for configuration
  compatibility but ignored. Insufficient evidence already routes to the photo planner
  before reaching escalation; the duplicate suppressor has been removed.

### Fixed

- A candidate is no longer removed because its own decisive feature was described twice.
  A card's strong positives were also acting as the exhaustive list of readings that feature
  path may carry, so a birch photographed from white papery bark *and* from the dark cracked
  base the domain prompt says an old trunk may have lost the candidate its first reading had
  just matched — as did a poplar whose leaf was read at two of the shapes the prompt permits,
  and a fruit described as both a drupe and an apricot, which removed the group and the
  species at once. A path that already carries a reading the card declares no longer vetoes
  itself, and `knowledge/vocabulary.yaml` now declares where two words describe one organ at
  two levels of detail: an apricot is a drupe, a broad five-lobed palmate leaf is a palmate
  lobed leaf, and beech bark the prompt allows to be less than perfectly smooth with age is
  still beech bark. Both narrowings are deliberately small. Agreement about a leaf still
  cannot cancel disagreement about bark, only declared relations count, and a broader wording
  removes a veto without becoming support — so the scaly-barked trunk that this veto exists
  for is still not a beech, and a generic compound pinnate leaf still cannot identify a
  walnut on its own.
- A taxon whose own decisive feature the photograph contradicts is no longer offered as a
  candidate. When a card names a feature among its strong positives and that exact feature
  is read clearly with a different value, the card is neither retrieved nor admitted, however
  many of its general features match. Beech opened on "the trunk is straight and cylindrical"
  while the same frame showed scaly bark and the beech card calls beech bark smooth; it then
  reached four model calls. Silence on a decisive feature is still not disagreement with it,
  so a bark photograph that simply cannot show needles keeps its usual candidates.
- The next photograph asked for is the one that could raise the claim. A target whose every
  declared feature sits at or below the evidence tier this subject already reached at
  decisive trust now ranks behind one that reaches higher: two live birch runs asked for
  another bark macro of bark they had already read, and no bark photograph can lift a verdict
  past the bark ceiling. Bark requests are not dropped as a class — when the bark in hand is
  capped by doubt rather than decisive, a better photograph of it is still the honest first
  ask, and saturated targets are reordered rather than removed so a redundant question is
  never preferred to no question.
- How much of the frame a feature filled and how much the reading is trusted are no longer
  the same thing. A decisive feature read at high reliability through a partial view now
  satisfies a card's requirement and keeps its own evidence tier, instead of being demoted
  to bark-equivalent authority. Below high reliability a partial view stays capped as before,
  because `partial` covers both "unambiguous but not filling the frame" and "partly hidden,
  so the reading is incomplete" and only the attached reliability tells them apart.
- An unmet decisive requirement is described as "not established" rather than "not visible".
  The old wording was a claim about the photograph, and it was wrong whenever the feature was
  in frame but failed a trust gate — the same answer quoted that observation as its support
  two lines earlier, and sent the reader to re-shoot an image that already showed the thing.
- A contradiction can no longer reject the user's own version, mark a verdict as
  conflicting or be printed as the strongest contradiction unless the contradicting
  observation could itself have supported an identification: same subject, attached where
  attachment matters, and above bark level. Weaker contradictions are still recorded as
  findings and can still lower confidence.
- The user's own version is now read as they wrote it. A claim naming more than one taxon is
  a disjunction, ruled on by its most favourable member, so hedging between two trees is no
  longer resolved to whichever card happened to be listed first — which could return a
  rejection to a user who had named the right tree. A taxon named only to deny it ("не дуб")
  no longer becomes the claim being ruled on, and names shorter than four characters match
  whole words only, so a one-letter claim no longer matches most of the catalogue.
- An abstained run now says so in the structured result and in the limitations it prints,
  and its resolution is one level broader than the same evidence would otherwise have
  earned. Previously abstention could return the identical taxon, resolution and status with
  only the confidence lowered.
- Ordinary negation in photo descriptions no longer triggers arbitration or corrective
  tone. Challenge intent is explicit via `--challenge` or
  `CaseInput.user_challenges_previous_result`, not inferred from free text in any language.
- The input guard recognises common Ukrainian instruction redirections as well as English
  ones. Role-change warnings require a model/system role, not just phrases such as
  "you are now looking at the trunk". These are limited warning patterns, not proof that
  an input is safe or malicious.
- Extraction validates image references against the provider call's image scope and repairs
  invalid references within the existing retry budget. Explicit offline replay remains
  available for declared synthetic fixture images.
- A candidate proposal whose evidence reference is not even shaped like an identifier no
  longer aborts the run. The two evidence-reference fields on a candidate are bounded strings
  rather than identifiers, so a fragment of model deliberation leaking into
  `supporting_evidence_ids` is dropped by the same admission rule that already discards a
  well-formed reference to nothing. A candidate left without usable support is rejected
  exactly as before, and `malformed_evidence_ids` on the validation result reports the subset
  that was malformed, so a provider decoding defect stays legible instead of being filed under
  ordinary disagreement. `subject_id`, `taxon` and every other identifier keep their pattern.
  Adapters whose schema dialect supports enums additionally bind the candidate generator's
  `subject_id` and evidence references to the code-owned values, so the model is told the
  admissible set up front.
- Review recommendations retain their subject and accepted-finding ownership. A review of
  one tree no longer changes another tree's bounds, rejected findings cannot carry a
  confidence recommendation around admission, and model-selected subjects cannot suppress
  deterministic findings about other trees.
  Abstention also retains subject scope, while unaffected subjects still pass the escalation
  gate before their final decisions.
- Every detected subject receives a result, including an explicit insufficient-evidence
  result and photo request when candidate generation omits it or its evidence is unusable.
- A failed concurrent reviewer cancels and joins unfinished siblings before the error
  propagates. Every member retains an execution event; partial reviews are not merged.
- Bark-only tree assessments in frames that may contain multiple taxa now request a declared
  attachment photograph before a leaf-surface macro, so the next image establishes which tree
  owns the foliage before its morphology can affect the verdict. Unknown results also omit the
  empty "nearest alternatives: none recorded" block when no alternative was structurally
  ruled out.
- Codex-backed provider runs no longer exhaust their output allowance while constrained by
  regex patterns inside structured-output arrays. Regex validation remains enforced by the
  canonical Pydantic contract before any model answer is admitted.
- Latency and cost tables now print `n/a` when a provider did not report a metric. They no
  longer render missing cached-token or cost data as a measured zero.
- Gemini `output_tokens` now counts the model's hidden reasoning tokens, which the API
  reports beside the visible answer count and bills at the output rate. The visible count
  alone understated billable output by a factor of twenty-six on the one control case
  measured. `reasoning_output_tokens` carries the split so an answer-only figure stays
  derivable, both counters accumulate across attempts to match the duration recorded beside
  them, and a usage report whose parts do not add up to its total is logged as an
  observability warning rather than trusted.
- The Gemini adapter retries a peer connection reset within its existing bounded budget. On
  Windows an HTTPS reset can escape `urlopen` outside the handler the adapter watched, which
  aborted an otherwise healthy graph during the concurrent reviewer fan-out.
- Reviewer calls now carry the code-owned subject identifiers to the provider boundary, and
  an adapter whose schema dialect supports enums binds every returned `subject_id` to one of
  them. Gemini's supported schema subset has no length bound, so it returned a `subject_id`
  past the contract's limit and failed both structured attempts. Validation and review
  synthesis remain the authoritative boundaries; this only stops a provider from spending
  its attempts on an identifier the graph could never accept.
- The OpenRouter default model asks for its schema in the prompt tail with a plain JSON
  object response, because that free endpoint accepts a `json_schema` request without
  enforcing it. Every response is still validated against the original contract, and a
  model configured explicitly keeps the native `json_schema` request.
- The local agent-provider factory now distinguishes a short Claude rate limit from an
  exhausted account spend or session quota. Exhausted quota fails the current bridge request
  promptly instead of re-running the same CLI job every 90 seconds until the bridge's
  3,000-second timeout; transient rate limits retain their cooldown and retry behavior.
- The source distribution now names its inputs instead of sweeping the working directory.
  A local build previously packaged any untracked file sitting in the tree, so working
  notes could reach a published artifact that cannot be unpublished. Build assets, draft
  articles and the golden corpus are excluded, and `log.md` is ignored outright.

## [0.8.0] — 2026-08-30

The package, graph, deterministic policy and public baseline move together to `0.8.0` because
what a reviewer model is allowed to cite is now part of the deterministic contract. Prompt
bytes and model routing are unchanged, and every baseline metric and per-case decision is
identical to `0.7.0`.

### Changed

- Reviewer model calls no longer receive the graph state. Orchestration builds an explicit
  projection for each reviewer, and the returned result is bound by code to the evidence ids
  that projection carried, so a model finding can cite only what the model was shown. A
  provider that supplies its own scope has it overwritten. Case photographs and evidence
  remain pass-through for now: candidate generation is under review and must not decide which
  subjects a reviewer may inspect.
- Rejected findings distinguish an invented evidence id from a cross-subject citation again.
  Citations are resolved before they are scope-checked; the reverse order reported every
  unknown id as out-of-scope and made the two failures indistinguishable in a trace.
- A review result carrying no recorded scope is treated as unscoped rather than empty-scoped.
  A rerank recommendation attached to such a result previously lost all of its supporting
  evidence and was rejected with no reason code that explained why.
- Withheld knowledge-card classes render as `null` rather than an empty list, so a model
  cannot read "you were not shown any" as "none exist".

### Added

- Run traces record the bounded input each reviewer received: reviewer, evidence ids,
  transmitted image ids, candidate subjects, taxon ids and knowledge-card selection. The
  image ids are the photographs that actually reached the provider, not the ones the case
  declared, so an unreadable file cannot appear in a trace as evidence a reviewer saw.

## 0.7.0 — 2026-08-24

The package, graph, deterministic policy and public baseline move together to `0.7.0`
because attachment authority can now change the returned scientific claim. Prompt bytes and
model routing are unchanged.

### Fixed

- Decision-critical detachable evidence is now tested counterfactually. If demoting one
  uncorroborated model-authored `confirmed_attached` observation changes status, taxon,
  resolution or confidence, the conservative outcome wins. The inverse, telemetry-only
  counterfactual records when confirming an `unknown` observation cited by a model proposal
  would change the verdict, without permitting it to strengthen the returned claim. A
  deterministic component-to-root projection remains valid independent corroboration, and
  direct photographs of detached organs remain scoped to the photographed object.
- Next-photo planning now asks for a continuous attachment view before a morphology macro
  when foliage or reproductive evidence ownership is unresolved or decision-critical.
- Escalation traces now distinguish reviewer disagreement from accepted critical findings;
  legacy/custom synthesis that supplies only the former combined boolean remains actionable
  but is labelled with unknown provenance instead of inventing a disagreement. The gate's
  trigger and suppressor behavior is unchanged.
- The private photo-ledger runner forces UTF-8 mode in its Python child and decodes stdout
  strictly, so an encoding mismatch fails the run instead of persisting replacement
  characters as a successful JSON result. Local agent-provider CLI workers use the same
  strict subprocess contract.

### Added

- Run traces record evidence-authority sensitivity, critical evidence ids, the alternate
  attachment state and outcome, correction-loop retry count, and whether correction changed
  status, taxon, resolution or confidence. Model proposals are retained only as internal
  graph state so both sides of the deterministic authority counterfactual can be evaluated
  without another provider call.
- Out-of-vocabulary evidence telemetry now separates intentionally weak colour/insufficient
  features from potential knowledge-card gaps, and distinguishes missing feature paths from
  unknown values on known paths.
- The local Codex worker records token usage exposed by `codex exec --json`. The private
  ledger runner can bind to one provider state directory and aggregate measured upstream
  tokens and provider-reported cost per immutable run; it does not estimate prices when the
  upstream reports no cost.

## 0.6.0 — 2026-08-24

The deterministic policy, graph, package and public baseline move together to `0.6.0`.
Unlike the earlier experiment branch, two runs can no longer claim the same policy identity
while executing different requirement or next-photo semantics. Traces additionally record
the Git commit and dirty state when that identity is available.

### Fixed

- Anatomical components visibly belonging to one tree or material sample can now declare a
  parent identity and are deterministically folded into that root before candidate admission.
  Attached shoots and upper/lower bark zones no longer become contradictory independent tree
  identifications, while neighbouring branches and separate pile pieces remain isolated.
  Canonical observations and run traces retain the original component id for auditability.
- Bark-only abstentions now request neutral attached foliage or reproductive evidence instead
  of assuming the subject is a conifer.
- A taxon card's `required_for_high_confidence` entries are read as an expression —
  canonical feature paths or feature families joined by `_and_` and `_or_`, `_and_` binding
  tighter — and eight cards that named features nothing could observe were migrated onto real
  paths. Results no longer quote an observation as supporting evidence and report the
  requirement it satisfies as missing in the same breath: a white-barked trunk stops asking
  for `bark_pattern_or_leaf` while citing `bark.pattern`. Four cards had requirements no
  evidence could ever satisfy (`fruit_present`, `leaf_underside_and_arrangement`) and so could
  never reach high confidence however complete the photograph; a contract test now fails on
  any requirement selector that matches no declared feature. Verdicts are unchanged where the
  evidence hierarchy already capped them — bark still caps at genus and low confidence.
- The requested next photograph is now chosen against what the subject has already resolved
  instead of being the first entry of a declared list. Comparison cards bind each decisive
  difference to the photograph that would resolve it, while the cards' explicit photo order
  remains authoritative. A feature counts as resolved only when its observed value belongs
  to a relevant candidate card; an unknown but visible value cannot suppress the photograph
  needed to interpret it. Single-candidate fallback requests and real comparison requests now
  give different, truthful reasons. The Betula/Populus card no longer labels their shared
  alternate leaf arrangement as a discriminator. A photograph with no declared binding is
  still offered — unknown information value is not zero.

### Added

- Run traces now carry `code_commit_sha` and `code_dirty` when executed from a Git checkout.
  A clean commit is an immutable experiment build identity; a dirty run is marked as such
  instead of silently borrowing its parent commit's provenance.

- A separate `reviewer` model role now owns the concurrent botanical, confusion and
  confidence review fan-out. Configure it with `DENDRO_REVIEWER_PROVIDER` and
  `DENDRO_REVIEWER_MODEL`; environment-loaded configurations inherit the primary binding
  when those variables are omitted, and directly constructed legacy two-role configs keep
  the same compatibility fallback in `AppConfig.provider_for()`.
- The Dendro-owned loopback bridge factory now has one explicit three-role profile: Claude
  Code on `claude-main` for primary analysis, the OpenCode/OpenRouter/Cline Ox pool on
  `ox-factory` for concurrent review, and Codex Sol on `sol-judge` when the deterministic
  escalation gate calls the arbiter. Route-specific cache keys and provenance prevent one
  role's answer from being replayed as another's.

## [0.5.0] — 2026-07-29

Four defects in how reviewer findings compose into a verdict, all found by one live
photograph of a standing tree and none of them caught by the conformance suite, which returns
byte-identical decisions before and after. The evaluation baseline is re-frozen as
`evals/baselines/public-v0.5.0.json` with every case and metric unchanged from v0.4.0.

### Changed

- `FinalDecision.strongest_support` (a single line) is now
  `FinalDecision.supporting_evidence` (an ordered tuple). Consumers reading the JSON result
  see every validated supporting observation where they previously saw the first one.
- The deterministic policy revision moves to `0.5.0`, because the composition rules above are
  part of it. A deployment pinning its own prompt manifest must re-seal it
  (`dendro prompt-seal --write`); a manifest still attesting `0.4.0` is rejected rather than
  silently accepted against different policy.

### Fixed

- A reviewer's `recommended_resolution` and `recommended_confidence` now act as a floor for
  that model's own findings, not only as a ceiling. Reviewers who agreed on "genus is the
  highest defensible level" and filed a `lower_resolution` finding to say so had the finding
  applied on top of the genus they asked for, and the answer came back at family; three
  reviewers writing up one overclaim each cost a full confidence step, so a claim every
  reviewer recommended at `high` was reported at `low`. Deterministic findings still apply
  past the recommendation — a model cannot waive the code's own guardrails by recommending a
  comfortable number.
- Foliage that could not be traced to the analysed trunk no longer reports the whole
  identification as unsupported when other foliage *was* traced. It is recorded as a minor,
  no-material-change finding instead of becoming the subject's headline contradiction, so
  honestly marking a peripheral observation `unknown` no longer contradicts the evidence tier
  the verdict was computed from.
- The nearest alternative now looks past a candidate that collapsed into the verdict. Two
  species of one genus resolve to the same identity at genus level, which previously reported
  "no alternative recorded" while the look-alike findings were naming one.
- A verdict now lists every validated supporting observation instead of the first one. The
  fallback for an abstaining subject already listed up to eight, so an identified subject
  standing beside an insufficient-evidence one displayed *less* evidence than its neighbour —
  the better-supported answer read as the weaker one. `FinalDecision.strongest_support`
  (single line) is now `FinalDecision.supporting_evidence` (ordered tuple).

## [0.4.0] — 2026-07-28

The first public release expands the live provider boundary and makes real-photo runs
measurable, cheaper and safe from cross-image cache contamination.

### Added

- A local agent-as-provider bridge now drives all six adapters through their real wire
  dialects while an agent supplies the structured multimodal answer. It records decoded
  image digests, schemas and pending requests, supports deterministic replay and fault
  injection, and documents the complete workflow in `docs/agent-as-provider.md`.
- The bridge now speaks Anthropic's Messages API dialect in addition to OpenAI-compatible,
  Gemini and Ollama envelopes. This exercises `x-api-key`, `anthropic-version`,
  `max_tokens`, base64 image decoding and prompt-tail schema recovery without weakening
  the schema accepted by Pydantic.
- `ANTHROPIC_TIMEOUT_SECONDS` overrides the SDK's 120-second default for long agent-driven
  answers. Raising the timeout prevents one logical request from expiring and producing
  two automatic retries while a human or agent is still preparing the answer.

- `gemini` provider adapter, selectable for either role. Reads `GEMINI_API_KEY`, talks to the
  Generative Language API over plain HTTPS with no SDK and no new dependency, and requests
  structured output natively via `responseSchema`. Defaults to `gemini-3.6-flash`.
  Pro-tier models are not reachable on a free-tier key — they answer `429` with `limit: 0`,
  which no amount of retrying clears. A rate-limit `429` is different and is retried up to
  three times, waiting the delay the API itself reports: a free-tier per-minute cap is easy
  to trip when one inspection calls seven nodes. The two are told apart by `limit: 0`, so a
  billing state fails immediately instead of sleeping first.
- `nvidia` provider adapter for NVIDIA NIM, reading `NVIDIA_API_KEY`. It is written against
  the OpenAI chat-completions dialect rather than the vendor, so `NVIDIA_BASE_URL` repoints
  it at any OpenAI-compatible server. Defaults to
  `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning`, the multimodal member of that family. A
  model that cannot accept images is reported as such by name, because every node call
  carries the photograph and the server's own error for it is an opaque `500`.
- `openrouter` provider adapter, sharing the OpenAI-compatible implementation with `nvidia`;
  the two differ only in base URL, credential and default model. Reads `OPENROUTER_API_KEY`.
- `DENDRO_STRUCTURED_RETRIES` sets how many times a malformed structured response is handed
  back to the model with its validation error. Still 1 by default. A hosted frontier model
  satisfies these contracts first time; a smaller one frequently needs two or three.
- `.env` is now loaded at startup. `README.md` and `.env.example` had told the reader to
  create it since the first release; nothing read it back, so provider settings placed there
  were silently ignored. An exported variable still wins over the file.

- `ollama` provider adapter, selectable for either role via `DENDRO_PRIMARY_PROVIDER` or
  `DENDRO_ARBITER_PROVIDER`. It runs against a local `ollama serve` over plain HTTP: no API
  key, no SDK, no new dependency. `OLLAMA_HOST` overrides the default
  `http://localhost:11434`, and `DENDRO_*_MODEL` selects the model — it defaults to
  `gemma4:e4b` and **must be vision-capable**, because every node call carries images and a
  text-only model ignores them rather than failing. Calls are made at `temperature: 0`. A
  local model's schema-following is weaker than the hosted models', so malformed output —
  and the one repair retry that follows it — is the expected failure mode rather than an
  exceptional one.

- `GraphConfig.image_max_edge_px` bounds the longest edge of the photograph actually
  transmitted, defaulting to 1568 px. Every node in a case sends the same image, so an
  unbounded original is uploaded once per node: a nine-photograph run moved 349 MB for 47 MB
  of distinct images. On that run's photographs the bound cuts the transfer 7.6× with no
  change to what any node is allowed to see, since vision models downsample server-side
  anyway. Set it to `None` to send originals. Resizing needs the new `images` extra
  (`pip install dendro-inspector[images]`); without Pillow the original is sent and a
  warning names the missing extra once. EXIF orientation is applied to the pixels before
  resizing, since re-encoding drops the tag: a phone stores a portrait photograph as
  landscape plus a rotation flag, and discarding that flag without applying it hands the
  model a tree lying on its side. Images already inside the bound *and* already upright are
  passed through untouched rather than re-encoded, and formats other than JPEG and PNG are
  never rewritten.
- The domain prompt is now offered to adapters as a cacheable prompt prefix. It frames all
  seven calls in a case, so on one measured case it was 138,318 of 360,078 prompt characters
  — 38% — re-sent unchanged, and the photograph sits inside the same prefix. The Anthropic
  adapter marks a breakpoint there; adapters whose providers cache automatically, or not at
  all, ignore the advisory boundary. The text sent to the model is byte-identical either
  way, and a contract test binds the reported boundary to what `compose` actually emits so
  the two cannot drift into caching a prefix no later call reproduces.
- The evidence-quality report now records `unmatchable_evidence_ids`: trusted observations
  that no knowledge card can match on both feature and value. They are extracted, carried
  through the packet, shown to every reviewer, and then dropped at the admission boundary,
  where "the model saw nothing useful" and "the cards describe nothing the model saw" had
  been indistinguishable. A warning additionally names the features absent from every card.
  On the first live nine-photograph run this was 30% of all extracted observations, led by
  `bark.colour`, which no card mentions at all.

### Changed

- Package metadata, graph traces, deterministic prompt policy and the frozen public
  baseline now share release identity `0.4.0`. All nineteen decisions and every metric are
  identical to v0.3.0.

- The README now presents the executable graph as the central idea. Its Mermaid diagram and
  the detailed graph document are contract-tested against the declaration the executor
  walks, so public architecture diagrams cannot silently drift from runtime routing.

- Section 14 of the domain prompt (БАЗОВІ ПОРОДИ) now names the canonical evidence token
  beside each feature it describes — `біла паперова кора;` is followed by
  `→ bark.pattern = white_papery_with_black_marks`. Candidate validation matches cards by
  exact `(feature, value)` equality, so the extractor previously had to translate Ukrainian
  prose into English snake_case unaided, and 30% of one live run's trusted observations
  landed outside the vocabulary and were discarded. 110 lines carry 97 tokens; all 100
  `(feature, value)` pairs are verified against the knowledge cards by a contract test, and
  a second test enforces that the annotation is additive — the owner's prose is untouched,
  every token sits on its own line. Six card tokens remain unannotated because section 14
  has no line describing them; four of those belong to `larix`, which the prompt has never
  named. **The prompt hash changed, so any deployment pinning the old manifest must
  re-seal** (`dendro prompt-seal --write`).

### Fixed

- Agent-bridge cache keys now include every transmitted image's content digest. Two
  different photographs with the same context and schema can no longer share an answer
  authored while viewing the first image. Repair-round replays remain deliberately
  uncacheable.

- Provider calls made by the three concurrent reviewers are now recorded against the
  reviewer that made them. They share one recorder, and the trace attached every pending
  call to whichever node was written first, so every trace reported
  `botanical_reviewer calls=3` beside `confusion_reviewer calls=0` and
  `confidence_reviewer calls=0` — each with several minutes of wall time next to a call
  count of zero. Per-node cost and latency read off a trace were wrong for any run that
  reached review. A call whose node never records an event is now reported rather than
  silently discarded.
- Evidence extraction now receives a taxon-neutral vocabulary of the exact feature values
  used by the knowledge cards. Visible evidence can therefore survive strict candidate
  validation without relying on a model to guess spellings such as `scaly_plates`; the
  extractor is still told to preserve honest out-of-vocabulary observations when no listed
  token fits.
- Arbiter calls now include the deterministic pre-arbitration taxon, resolution, confidence,
  confidence band and status that would otherwise become final. This makes the runtime input
  match the arbiter prompt without exposing or inventing hidden model reasoning.
- Weak-photo results with no surviving candidate now report the subject's recorded visible
  observations and the evidence packet's context and image limitations. They no longer print
  `none recorded` when the trace contains usable observations or explicit uncertainty.
- Each adapter now reads its own credential variable. `api_key_env` was pinned per *role* —
  `primary` to `OPENAI_API_KEY`, `arbiter` to `ANTHROPIC_API_KEY` — so binding a role to any
  other vendor reported a missing credential for a key that was set.
- Regex patterns are normalized before being sent to any provider that constrains decoding.
  Pydantic writes a hyphen inside a character class as `\-`, which Gemini **accepts and then
  silently ignores** — asked for a value matching `^[a-z0-9][a-z0-9_\-]*$` it answers `F1`,
  and answers `f1` once the class is written `[a-z0-9_-]`. The identifier and value-token
  contracts were therefore unenforced on every structured call. The rewrite moves the hyphen
  to the end of the class rather than unescaping it in place, since `[a\-z]` would otherwise
  become the range `a-z`.
- The Ollama adapter no longer sends `pattern` constraints. Ollama compiles the schema into a
  GBNF grammar, and llama.cpp's converter rejects a character class containing an escaped
  hyphen (`[a-z0-9_\-]`), which is what Pydantic emits for this project's identifier and
  value-token types; every image-bearing call failed with `400 failed to parse grammar`.
  Patterns are still enforced when the response is validated.

- The distribution now ships a PEP 561 `py.typed` marker and advertises Apache-2.0 in its
  package classifiers, matching the inline type hints and repository license.

## [0.3.0] — 2026-07-27

The project no longer ships under a mascot name. Identification behaviour is unchanged — the
19-case public baseline records the same decision for every case — but every name a user
types moved, which is what makes this a major-for-0.x release rather than a patch.

### Changed — breaking

- The installed package is `dendro-inspector` and the import path is `dendro_inspector`.
- The CLI command is `dendro`, replacing `evil-duck`.
- Environment variables use the `DENDRO_` prefix, replacing `EVIL_DUCK_`. The old names are
  not read and no fallback is provided; a deployment that sets them silently gets defaults.
- Tone profiles are `standard` (default) and `direct`, replacing `evil_duck_public` and
  `evil_duck`. Their profile files moved to `prompts/personality/standard.md` and
  `prompts/personality/direct.md`.
- The domain prompt placeholder marker is `<!-- DENDRO-DOMAIN-PROMPT-PLACEHOLDER -->`.
- The domain prompt and the response-composer node prompt were reworded to drop the mascot,
  so `prompts/versions.yaml` records new hashes. Deployments pinning the previous domain
  prompt hash must re-run `dendro prompt-seal` against their own copy.
- Deterministic policy revision, graph version and package version are `0.3.0`. No
  identification rule changed — the wording that moved never had authority over a verdict —
  but the names in every trace, manifest and import moved together, and a trace is only
  useful if its version string tells you which vocabulary produced it.
- The frozen baseline is `evals/baselines/public-v0.3.0.json`. It was regenerated from a live
  run rather than copied: all 19 cases record the same decision as `public-v0.2.3.json`, and
  every metric is identical. `public-v0.2.1` through `v0.2.3` are retained as history.

## [0.2.3] — 2026-07-27

Firewood evidence now records the physical wood surface, rejects unsupported anatomy and
colour-only guesses deterministically, and preserves the domain prompt's qualified pile-level
identification path without turning one field case into botanical knowledge.

### Changed

- Wood/cut observations carry `prepared_end_grain`, `rough_end_grain`, `split_face`,
  `planed_face` or `unknown`. Legacy packets without the field parse as `unknown`; newly
  generated extractor output must answer explicitly. Pores, rays, vessels and resin canals
  require prepared transverse end grain, while coarse rings and visible resin remain usable at
  a conservative cap.
- Colour and tone are always bark-capped and cannot admit a candidate without exact non-colour
  evidence above context. Feature vocabulary remains exact: `.color`, `.colour` and `.tone`
  are classified as colour but never rewritten into one another for card matching.
- Declared split firewood deterministically forces mixed-taxa scope and requests a clean end
  grain plus surrounding bark from one labelled piece. `material_group` subjects are not
  blanket-rejected: corroborated pile-level evidence can still support a conservative result.
- Package, graph trace, deterministic prompt policy and the public baseline now share release
  identity `0.2.3`; node prompts are revision `0.2.0`.

### Added

- Three public conformance cases: rough-end-grain anatomy fails closed, split-face colour-only
  firewood abstains with a targeted request, and a corroborated Pinus log pile remains
  candidate-bearing. All nineteen cases pass with zero overconfidence, and the original sixteen
  decisions have no drift from `public-v0.2.2`.
- Duplicate `ImageLimitation.image_id` values now fail schema validation, removing tuple-order
  dependence from evidence authority.
- First piece of scientific benchmark governance, landed before any real photograph exists —
  a rule against overfitting is worthless if it arrives after the first tempting failure.

- `AGENTS.md` §16 **Benchmark Governance**: golden cases are immutable evaluation assets.
  Cards, prompts, thresholds and routing rules must not be tuned against an individual case.
  A benchmark failure may reveal a defect; it may not by itself define the fix. Changes
  motivated by one carry a `change_justification` block naming an independent domain source
  and new non-golden tests.
- Stated separation between `evals/public/` (conformance and regression, synthetic) and
  `evals/golden/` (botanical correctness, private), and the blind-evaluation requirement.

### Fixed

- Context-tier observations such as `context.site` can no longer count as positive candidate
  support, so colour plus location cannot manufacture structural corroboration.
- Five existing fake-provider fixtures now state `rough_end_grain` on their rough cut-face
  observations. This is a schema migration only: all sixteen pre-existing public decisions are
  unchanged against the frozen v0.2.2 baseline.

## [0.2.2] — 2026-07-26

Fail-closed correctness hardening. Model-proposed evidence, candidates, findings and reranks
can no longer widen a claim unless deterministic code admits the exact supporting artifact.

### Changed

**Evidence authority is candidate-specific and trust-projected.** Only same-subject image
evidence can positively support identification. Clear medium/high-reliability observations
carry their normal tier; partial or low-reliability evidence is capped to bark-equivalent
authority; obscured, not-visible, contextual-source and unattached evidence remains available
for review but cannot raise a taxonomic claim. Inferences inherit the weakest trust of every
source observation.

**Candidates fail closed at one shared admission boundary.** Primary and reviewer/arbiter
rankings now retain only known taxa with exact taxon-card matches backed by trusted evidence.
Unsupported evidence ids are removed, survivors are densely reranked, and an all-rejected set
produces an explicit abstention rather than a best-effort guess. Confidence, evidence tier and
resolution are computed from the selected candidate's admitted support, not unrelated evidence
elsewhere in the frame.

**Taxon identity follows final resolution.** Cards declare canonical broader identities. When
an upper bound broadens a species proposal to genus or family, the selected id and display name
broaden with it; if no compatible identity is declared, the result is `unknown`. Alternatives
are broadened to the same level and omitted when both candidates collapse to the same identity.

**Deterministic findings cannot be preempted by model restatements.** Findings carry an origin,
deterministic findings are adjudicated first, and duplicate detection uses material fields
rather than category/subject alone. Evidence-backed findings with foreign-subject sources are
rejected and retained with their reason code.

**Reranks are bound to the finding that admitted them.** A `rerank_candidates` finding must
have a same-result recommendation for the same subject, and that ranking passes the shared
candidate validator. Final decision consumes only `AdmittedRerank` artifacts; absent, rejected,
unsupported or conflicting recommendations leave the current ranking unchanged.

**Prompt and deterministic policy compatibility is fail-closed.** `prompts/versions.yaml` now
pins schema `1`, policy revision `0.2.2`, the canonical domain prompt path/hash, node-prompt
root/revision, exact file set and per-file hashes. Validation occurs before provider
construction. Custom `DENDRO_DOMAIN_PROMPT_PATH` deployments must also set
`DENDRO_PROMPT_MANIFEST_PATH` to a matching external compatibility attestation.

### Added

- `dendro prompt-seal` re-pins the manifest after the owner edits a prompt. Without it the
  manifest above made the documented workflow — replace `prompts/domain/system-prompt.md` —
  impossible: the run aborted on a hash mismatch and nothing could rewrite the hash. Dry run by
  default, `--write` to apply, and it never touches the policy revision, because re-sealing
  attests bytes and cannot attest that a changed prompt still means what the code implements.
- Prompt trace and `dendro prompt-info` metadata now include manifest schema, manifest path
  and hash, policy revision, node-prompt revision and compatibility status.
- The public conformance suite expands from nine to sixteen cases: unrelated high-tier evidence,
  all-candidates-removed abstention, resolution-consistent identity, deterministic-finding
  precedence, finding-bound reranks, near-miss vocabulary rejection and partial-visibility
  confidence capping. All sixteen pass with zero overconfidence against the frozen
  `public-v0.2.2` baseline; `public-v0.2.1` is preserved as the historical record.
- Broader taxon identities and the `larix` card carry their own provenance. Family placements
  are standard taxonomy that the domain prompt never states, and `larix` is not in the prompt
  at all — both previously sat under a card-level block claiming section 14. A contract test
  now fails if a family identity claims `domain_prompt` as its source.

### Fixed

- `dendro eval` configures logging like `inspect` does. Without it the new
  `candidate_validation_filtered` warning printed bare and lost `case_id`, `subject_id`,
  `dropped_evidence_ids` and `rejected_taxa` — the fields that say which candidates the new
  boundary removed — along with the JSON formatter's redaction.
- `EvalMetrics.escalations_correct` is now `escalation_decisions_correct`. It counts correct
  arbiter *decisions* over `cases`, including correct non-escalations, but sat between the two
  precision/recall denominators where it read as "16 correct out of 9".

### Notes on this release

Two things a reader of the metrics above should know.

**One pre-existing outcome moved.** `arbiter-ranking-001` confidence `medium` → `low`. The
deterministic contradiction against the Pinus proposal now contributes its conservative
downgrade even though the arbiter still reranks the answer to Picea. No other case changed its
taxon, resolution, arbiter use or retry count.

**Six fixtures were rewritten, not just re-expected.** The stricter admission boundary rejected
`arbiter-review`, `primary-conflict`, `foliage-unattached`, `bark-light-trunk`,
`bark-rough-oak-claim` and `primary-pass`, whose scripted model output used paraphrased feature
tokens and, in one case, partial visibility. Each was repaired by conforming the model output to
card vocabulary. That keeps them as conformance cases but removes the near-miss input they used
to carry, so the drift comparison is not apples to apples: one of nine outcomes changed, but six
of the nine ran on rewritten inputs. Cases 15 and 16 restore the deleted behaviours explicitly.

## [0.2.1] — 2026-07-25

Hardening pass before public push. No new capability; several things that were nearly right
made properly right.

### Changed

**Attachment provenance is a three-state enum**, not a boolean. `AttachmentStatus` is
`confirmed_attached` / `confirmed_detached` / `unknown`. A boolean collapsed "I could not
tell" into "definitely detached", and the next reader would have treated `false` as a
positive finding — a stronger claim than the extractor could make. Only
`confirmed_attached` counts at tier; the other two demote and are reported differently,
because "I could not trace the branch" asks for a different photograph than "I watched it
fall".

**`not_evaluable` added to the user-claim verdict.** Distinct from `doubtful`: doubtful
means there are reasons to doubt, not-evaluable means the photograph cannot support any
assessment in either direction. A photograph that fails the quality gate now returns
`not_evaluable` rather than crediting the system with an opinion it does not have.

**The domain prompt is a specification, not scripture.** `AGENTS.md` previously said the
prompt is always right and the code is always the bug. It now states that a divergence is a
**specification-conformance failure requiring review**, resolved through tests and domain
review rather than by assuming either side. Prompts carry errors, contradictions, stale
rules and requirements that cannot be formally implemented; the old rule made all of those
unfixable. The file is still edited only by its owner.

**Presentation register separated from domain policy.** Personality vocabulary moved out of
hardcoded Python into `prompts/personality/`, selected by `DENDRO_TONE_PROFILE`:

- `standard` (**default**) — dry and direct, safe for demos, workplaces and
  corporate deployment;
- `direct` — the author's original register.

The profile also supplies a register note appended after the domain prompt, so a public
deployment does not reproduce the prompt's own profanity examples. Switching profile changes
wording and nothing else — the contract test proves decisions are identical across both.

**Discriminators can point one way.** Confusion *edges* stay symmetric; `DecisiveDifference`
gained `favours`, because a counted fascicle of two rules Picea out and does not rule Pinus
out for anybody. Nine of the shipped discriminators are now directional.

### Added

**Provenance on every knowledge rule.** `Provenance` records source, source type, region,
life stage, season, confidence, review state, reviewer and review date — on each card, with
per-feature override. It does not make a rule true; it makes a rule *attributable*, so the
list of never-verified rules can actually be produced before the pack grows to 100 taxa.
`review_state: reviewed` requires both a reviewer and a date.

**Duplicate-prompt gate.** A contract test fails if any file is byte-identical to the
canonical domain prompt, with its own CI step. Two copies is a split brain waiting to
happen: one gets updated, the other does not, and the trace hash attests to a stale file.

**Frozen evaluation baseline** at `evals/baselines/public-v0.2.1.json`, with a regression
test. Metrics are compared directionally and per-case decisions exactly — the suite staying
green is not the same as the suite behaving the same way.

### Removed

- The duplicate domain prompt at the repository root. `prompts/domain/system-prompt.md` is
  the only canonical copy; point elsewhere with `DENDRO_DOMAIN_PROMPT_PATH`.

### Fixed

- A `fruit_photo` was requested even when the fruit was already in the frame. At the
  decisive tier with high confidence there is nothing left to ask for, and reflexive hedging
  teaches people to ignore the request entirely.

## 0.2.0 — 2026-07-25

The real dendrology domain prompt replaces the placeholder, and the system is rebuilt around
what it actually says. Previously the prompt was a text file the models read; now it is the
primary knowledge source, and its rules are enforced in code that runs whether a model
cooperates or not.

### Added

**Evidence hierarchy** (`knowledge/evidence_hierarchy.py`) — seven ranked tiers from fruit
down to context, each with a resolution and confidence ceiling. The best available tier caps
the answer. Bark tops out at low confidence however characteristic it looks.

**Attachment provenance** — `Observation.attachment_confirmed` is now mandatory on every
detachable feature family (fruit, seed, cone, leaf, needle, bud, branch) and forbidden
elsewhere. Foliage that cannot be shown to grow on the analysed trunk demotes to context: it
is recorded and reported, but cannot move the verdict.

**Ruling on the user's own version** — `CaseInput.user_claim` plus
`FinalDecision.user_claim_verdict` (`accepted` / `possible` / `doubtful` / `rejected`).
Claims are matched against taxon-card aliases in any language. Rejection requires contrary
evidence above bark level and no field context from the user; `--field-context` blocks it
outright.

**Tone gating** — hard mode is now a conjunction of seven conditions computed from the
evidence, not a status lookup. Being corrected outranks all of them. Jokes require hard mode
plus explicit permission, which is withheld after any correction or restraint finding. The
tone layer can no longer change its own permission level — the contract check enforces it.

**Five response formats** and **Ukrainian output by default**, with `--lang en` available.
Confidence renders on the prompt's X/100 scale as a band, never a point value.

**Failure-case checks**, one per named failure mode: unattached foliage, bark-only claims,
and card-driven look-alikes the model failed to name. `ReviewFinding.proposed_taxon` lets a
finding name its alternative structurally instead of in prose.

**Knowledge pack** grown from 3 conifer genera to 25 taxa with 8 comparison cards, derived
from section 14 of the domain prompt, each carrying Ukrainian aliases.

**Four new evaluation cases** — pale trunk without a named alternative, rough bark with a
user claiming oak, foliage at the frame edge, and an apple on the branch. Nine cases total.

### Changed

- A card-declared contradiction visible only in bark no longer disqualifies a candidate; it
  is recorded as a minor note. Old, weathered and urban trunks look nothing like the
  textbook.
- The look-alike check fires only when a comparison card actually links the taxa. No card
  means no declared basis for the confusion.
- Comparison discriminators are matched on the exact feature, not the family.

### Fixed

- `cached_property` on a slotted dataclass crashed every run at prompt load.

## 0.1.0 — 2026-07-25

Initial vertical slice: image and optional context → evidence extraction → candidate
generation → structured internal review → optional arbitration → confidence and resolution
decision → final response.

### Added

**Typed contracts.** Frozen, closed-world Pydantic v2 models. Observations and inferences are
separate types with enforced referential integrity; constrained string types keep prose out
of structured fields; ordinal support and confidence rather than percentages.

**Executable agent graph.** 18 nodes, declared once and rendered from that declaration, so
the diagram cannot drift from the executor. Pure routing, concurrent reviewer fan-out,
per-node execution events, retry budget of 1 with a provable termination argument.

**Knowledge as data.** Taxon, comparison and regional cards in YAML, loaded lazily per taxon.
A card's `supported_resolution` caps what any answer can claim. Adding a genus is a YAML file,
not a code change.

**Three-way internal review plus independent arbitration.** Botanical, confusion and
confidence reviewers, each combining model judgement with deterministic checks. Findings face
a fixed admissibility test with reason codes; rejections are recorded, not discarded. The
arbiter faces the same bar and can change the answer only through accepted findings.

**Configurable escalation.** Eleven individually switchable triggers and four suppressors,
with a hard-trigger tier that cost suppressors cannot override.

**Provider abstraction.** Logical `primary` / `arbiter` roles; deterministic fake adapter for
all tests; OpenAI and Anthropic adapters as lazy-imported integration boundaries. Malformed
structured output is repaired once, then raises — provider failure is never reported as
scientific uncertainty.

**Input guard.** Instruction-like content in images, filenames, captions and metadata is
recorded as evidence and never obeyed, and forces escalation. Deliberately conservative
against false positives on ordinary botanical prose.

**Tone layer that cannot lie.** The factual answer is composed first; the presentation register is
applied afterwards and a contract check fails the run if any taxon, resolution or confidence
moved.

**Evaluation.** Five deterministic public cases with nine metrics, all reported alongside
their denominators. Runs offline in CI, including on fork pull requests.

**CLI.** `inspect`, `eval`, `graph`, `prompt-info`.

**Domain prompt handling.** Loaded from disk, SHA-256 hashed into every trace, passed to
models byte-for-byte, never normalised or templated, loudly missing rather than silently
defaulted.

**Observability.** JSON logs with secret redaction; inspectable run traces recording nodes,
retries, escalation reasons, arbiter use and the domain-prompt hash — and never keys, image
bytes or hidden reasoning.

**Project scaffolding.** Apache-2.0, contribution and security policy, seven design
documents, GitHub Actions CI with a blocking secret scan.

### Known limitations

- **Knowledge is placeholder content.** Three conifer genera, no dendrologist review. Every
  card declares `placeholder_content: true` and answers backed by one carry a warning.
- **Not validated against real photographs.** The evaluation suite proves the machinery
  behaves on the situations it was built for. It measures nothing about field accuracy.
- **Provider adapters are integration boundaries, not hardened clients.** No streaming, no
  rate-limit backoff, no token accounting, no cost ceiling.
- **One regional pack**, with no `unlikely_taxa` entries.
- **Response composition is deterministic**, not model-backed. `prompts/nodes/response-composer.md`
  documents the contract a future model-backed composer would follow.
- **Retry budget is 1** and not per-node.
- Not a substitute for professional identification. Not for safety, commercial or legal
  decisions.

### Intentionally deferred

- Model-backed response composition.
- Streaming and partial results.
- Cost accounting and per-run budget ceilings.
- A wider knowledge pack, and any pack promoted past placeholder status.
- Multi-image reasoning about the same subject across frames.
- Conversation state across turns (the user-challenge escalation trigger exists but nothing
  currently carries a previous result into a new case).
- A hosted API surface.

Git history begins at v0.2.1; the older entries remain as unlinked release notes, as do
0.6.0 and 0.7.0, which were never tagged: `main` moved from v0.5.0 to v0.8.0. 0.9.0 was
not tagged either, so 1.0.0-alpha.1 is compared with v0.8.0.

[Unreleased]: https://github.com/Dendro-Inspector/Dendro-Inspector/compare/v1.0.0-alpha.1...HEAD
[1.0.0-alpha.1]: https://github.com/Dendro-Inspector/Dendro-Inspector/compare/v0.8.0...v1.0.0-alpha.1
[0.8.0]: https://github.com/Dendro-Inspector/Dendro-Inspector/compare/v0.5.0...v0.8.0
[0.5.0]: https://github.com/Dendro-Inspector/Dendro-Inspector/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/Dendro-Inspector/Dendro-Inspector/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/Dendro-Inspector/Dendro-Inspector/compare/v0.2.3...v0.3.0
[0.2.3]: https://github.com/Dendro-Inspector/Dendro-Inspector/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/Dendro-Inspector/Dendro-Inspector/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/Dendro-Inspector/Dendro-Inspector/releases/tag/v0.2.1
