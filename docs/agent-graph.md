# Agent graph

- **Status:** Current
- **Owner:** Dendro Inspector maintainers
- **Date:** 2026-09-05
- **Last-verified:** 2026-12-24

The graph is declared once in
[`graph/definition.py`](../src/dendro_inspector/graph/definition.py). The diagram below,
the output of `dendro graph`, and the topology the executor walks are all rendered or
validated from that declaration, so the picture cannot drift from the code. A contract test
asserts that every routing target is a declared edge.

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

`input`, `output` and `internal_gate` are rendering pseudo-nodes. The first two mark the
boundary; `internal_gate` is a pure routing decision over the review synthesis rather than a
node with side effects.

## Nodes

| Node | Model? | Responsibility | Typed output |
| --- | --- | --- | --- |
| `input_guard` | no | Record instruction-like content, missing files, user pushback | `GuardReport` |
| `planner` | primary | Decide which features to look for | `InspectionPlan` |
| `evidence_extractor` | primary | Enumerate identity scopes/components, normalize components to their roots, and leave out a subject named with no observation and no photograph | `EvidencePacket` |
| `evidence_quality` | no | Decide whether any claim is possible | `EvidenceQualityReport` |
| `photo_planner` | no | Convert "not enough" into a specific photo request | `FinalDecision[]` |
| `candidate_generator` | primary | Propose rankings; admit only known, same-subject, card-matched support; retain evidence-backed no-card taxa as open-world | `CandidateSet[]`, `OpenWorldCandidate[]` |
| `investigator` | primary | Only with an investigation on: sees the open differential and chooses which looks would tell the hypotheses apart, or stops | `InvestigationPlan` |
| `evidence_probe` | primary | Only with an investigation on: makes the accepted looks without being told the hypotheses; code merges what they found into the evidence | `ProbeReport`, `LedgerEntry[]` |
| `adaptive_gate` | no | Only with adaptive routing on: derive which reviewer models the round needs, and file the code-raised findings of the ones it will not call | `RoutingAssessment` |
| `botanical_reviewer` | reviewer | Botany; card-declared contradictions | `ReviewResult` |
| `confusion_reviewer` | reviewer | Look-alikes, colour dependence, region assumptions | `ReviewResult` |
| `confidence_reviewer` | reviewer | Calibration, earned resolution, invalid negatives | `ReviewResult` |
| `review_synthesizer` | no | Deterministic-first finding admission; bind validated reranks | `ReviewSynthesis` |
| `correction_worker` | no | Spend one retry, clear derived state | state |
| `abstain` | no | Lower the claim, mark the run abstained | state |
| `escalation_gate` | no | Store provisional verdicts, then decide whether the arbiter is worth calling | `EscalationDecision` |
| `arbiter` | **arbiter** | Independent challenge | `ReviewResult` |
| `arbiter_synthesizer` | no | Same admissibility bar as internal review | `ReviewSynthesis` |
| `final_decision` | no | Compose bounds; select resolution-consistent identity | `FinalDecision[]` |
| `response_composer` | no | Structured result plus the five-part text | `CaseResponse` |
| `tone_layer` | no | Voice only; contract-checked | `CaseResponse` |

Every node has one responsibility, takes typed input, returns typed output, writes an
execution event, and is testable on its own without a provider.

The escalation gate calls the deterministic decision engine before it evaluates triggers.
Those `GraphState.provisional_decisions` are the verdicts the graph would return without an
arbiter. The arbiter projection reads the stored tuple rather than recomputing it, and the
trace compares it with the eventual decisions field by field.

The candidate and rerank boundaries are deliberately inside deterministic nodes. Candidate
proposals lose unknown taxa, foreign evidence and card-unmatched support before entering state;
an unknown taxon with trusted support is kept beside the admitted set as an open-world
candidate, which no reviewer ranks and no verdict selects.
Review synthesis stores only exact accepted finding/ranking pairs in `admitted_reranks`, and
final decision derives confidence, evidence tier, resolution and identity from admitted
candidate-specific support. The graph topology did not need a new node to enforce these rules.

## Routing rules

| At | Condition | Goes to |
| --- | --- | --- |
| `evidence_quality` | `quality.sufficient` | `candidate_generator` |
| | otherwise | `photo_planner` |
| `candidate_generator` | `investigation` is not `off` and a round is due | `investigator` |
| | otherwise | on to review |
| `investigator` | it asked for a check that code accepted | `evidence_probe` |
| | otherwise | on to review |
| `evidence_probe` | a look changed the evidence, in `enabled` mode | `evidence_quality` |
| | otherwise | on to review |
| on to review | `open_world_discovery` and no subject has an admitted candidate | `final_decision` |
| | otherwise | `attachment_authority_gate` |
| `attachment_authority_gate` | `adaptive_routing` is `off` (the default) | the three reviewers |
| | otherwise | `adaptive_gate` |
| `adaptive_gate` | the plan is applied and calls no reviewer model | `review_synthesizer` |
| | otherwise | the reviewers the plan calls; all three unless it is applied |
| `internal_gate` | `synthesis.unresolvable` | `abstain` |
| | `retry_required` and `retries < budget` | `correction_worker` |
| | `retry_required` and budget spent | `abstain` |
| | otherwise | `escalation_gate` |
| `correction_worker` | `investigation` is `enabled` | `investigator` |
| | otherwise | `evidence_extractor` |
| `escalation_gate` | `escalation.required` | `arbiter` |
| | otherwise | `final_decision` |

Precedence at the internal gate matters. An unresolvable finding must not be retried, and a
retry request with no budget left degrades to abstention rather than looping.

`unresolvable` is set only by a grounded finding. A model's uncited `critical` + `abstain`
takes the `otherwise` branch and is settled before `final_decision`: abstained if the arbiter
independently confirms it or if arbitration does not run. See
[`docs/review-pipeline.md`](review-pipeline.md#an-abstention-needs-a-basis-or-a-second-opinion).

The adaptive gate is an experiment and is off by default, in which case it never runs and
the graph is the one released. Both of its edges point forward, so it adds no loop. A plan
that calls no reviewer model still passes through `review_synthesizer`: every reviewer's
code-raised findings are adjudicated on every route. See
[`docs/model-roles.md`](model-roles.md#adaptive-routing-experimental).

An investigation is an experiment too and is off by default, in which case neither of its
nodes runs and the graph is the one released. With it on, a round is due after candidate
generation once in `shadow` mode, and in `enabled` mode until a round ends the investigation
or `investigation_rounds` is used up. Evidence that a look changed goes back through the
quality gate and the candidate generator, so a new reading passes every check a first
reading passes. See
[`docs/model-roles.md`](model-roles.md#adaptive-investigation-experimental).

## Parallelism

The three reviewers are independent and run concurrently as one logical step. They receive
the same input state, and the executor merges only the reviews each one *appended* — a
reviewer that tried to change anything else has its change discarded, which is the intended
contract rather than a silent race. Events are recorded after the gather so trace order
follows the declared fan-out order rather than whichever coroutine finished first.

A failing member cancels unfinished siblings, and the executor waits for those tasks to
terminate before propagating the original exception. All member events are recorded, even
on failure or caller cancellation; cancelled members have failed status and a `cancelled`
detail. Completed members retain their provider calls and projections. Failed rounds never
merge partial reviews into the decision state.

Under an applied review plan the step runs only the reviewers that plan calls. The others
leave no node event, because nothing of theirs ran; the plan in the trace's
`routing_history` names them, and their review in `review_rounds` has `model_called: false`.

## Retry and stop conditions

**Budget: 1** (`GraphConfig.retry_budget`).

A retry is requested only by an accepted finding with `required_action:
re_extract_evidence` — for example, features recorded as absent that were really just not
visible. The correction worker then:

1. increments `retries` and records it in the trace;
2. hands the accepted corrections to the extractor, which appends them to its prompt;
3. **clears** `candidate_sets`, `reviews`, `routing_assessment`, `synthesis` and `quality`,
   so the second pass cannot inherit the first pass's conclusions.

With an investigation enabled the retry is a round of it instead. The corrections go to the
investigator, which decides where to look, and the evidence and candidates stay: a new
extraction replaces the packet, and what the first one had read and the second did not is
gone. Only `reviews`, `routing_assessment` and `synthesis` are cleared. Evidence, quality and
candidates are derived again as soon as a look changes the evidence.

When the budget is spent the graph does one of: lower taxonomic resolution, request a
targeted photograph, or abstain. It never loops. See
[`docs/architecture.md`](architecture.md#termination) for the termination argument, and
`tests/unit/test_routing.py` for the branch-by-branch tests.

Abstention bounds retain the subjects of the accepted blocking findings. A case-wide finding
covers every subject; a subject-specific finding leaves other subjects' bounds intact. The
escalation gate still runs afterwards so an unaffected high-confidence result receives its
normal arbitration check. A fully abstained case suppresses arbitration.

`max_steps` (default 64) is a backstop against a routing bug, not the primary guarantee. It
raises `GraphExecutionError` rather than returning a degraded answer.

### Spend limit

`GraphConfig.max_model_calls` (`DENDRO_MAX_MODEL_CALLS`) and `GraphConfig.max_tokens`
(`DENDRO_MAX_TOKENS`) bound what one inspection may spend. Both are unset by default, and an
unset limit changes nothing.

A limit applies only to the stages a run may add: a correction retry (extraction, candidate
generation and the three reviews again, five calls), the arbiter (one call) and, when it is
on, a round of investigation (investigator, probe, candidate generation, and the three
reviews that must still follow, six calls; a correction retry is then sized the same). The plan,
the first extraction, candidate generation and the first review round always run, because
without them there is nothing to answer from. A stage starts only while it fits under every
configured limit, decided before it starts:

| Limit | What is counted | How a stage's size is known |
| --- | --- | --- |
| `max_model_calls` | Requests sent, each repair attempt included | From the graph: five for a retry, one for the arbiter |
| `max_tokens` | Input tokens (cached input included) plus output tokens, as providers report them | From the same run: a retry is taken to cost what the round before it cost, the arbiter what the largest review call did |

A stage that does not fit is left out, and the run answers from what it has:

- A retry that was asked for and not run goes to `abstain`, as when the retry budget is
  spent. The abstention's recorded cause is `spend_limit_reached`, not `retry_budget_spent`.
- A round of investigation that does not fit is not started, and the run goes on to review
  with the evidence it has. In `shadow` mode a round is not started under any limit,
  `deadline_seconds` included, because what it used could leave out a later stage, which
  changes the answer, or miss the deadline, which loses it. The trace records it.
- An arbiter call that was due and not made is recorded as an escalation with its reasons
  and `suppressed_by: [spend_limit_reached]`. This is the one suppressor that stands against
  a hard trigger, because it is an operator's ceiling and not a judgement that the call is
  unnecessary. The answer is the provisional verdict, which code had already capped. An
  abstention that was waiting for the arbiter fails closed, as for any arbitration that did
  not run.

Either way `GraphState.budget_stops` names the stage, and each result's limitations tell the
reader that it was not run. Reaching a limit never fails the run and is never reported as
missing evidence.

What a limit does not do. A stage that has started finishes, so repair attempts inside it
can take the run past the limit by part of one stage. A provider that reports no token
usage is not bounded by `max_tokens`. `deadline_seconds` is a different control: it bounds
wall-clock time and fails the run with its partial trace.

## Execution paths

| Scenario | Nodes executed |
| --- | --- |
| Clean genus answer | Guard through tone, without arbitration |
| Insufficient evidence | Quality gate diverts to photo planner |
| Escalated | Adds arbiter and arbiter synthesis |
| One retry | Correction worker repeats extraction through review synthesis |
| Investigation, shadow | Adds `investigator` and, if it asked for a look, `evidence_probe`; nothing else changes |
| Investigation, enabled | The same, then quality gate and candidate generator again after each round that changed the evidence |
| Adaptive routing, shadow | Adds `adaptive_gate` before the reviewers; nothing else changes |
| Adaptive routing, applied | `adaptive_gate`, then only the planned reviewers, or none |

Exact executed-node counts live in each run trace.

## Adding a node

1. add the name to `NodeName` and `NODE_KINDS`, plus a label in `DISPLAY_LABELS`;
2. wire its edges into `GRAPH_EDGES`;
3. add the routing rule to `graph/routing.py`;
4. implement `async def run(state, ctx) -> GraphState` in `nodes/`;
5. register it in `nodes/__init__.py:build_registry`.

The contract tests fail if you miss any of these: `validate_definition()` catches an
unwired node, the registry check catches a missing implementation, and the routing-target
test catches an edge you route to but did not declare.

## Implementation references

- [`src/dendro_inspector/graph/definition.py`](../src/dendro_inspector/graph/definition.py)
- [`src/dendro_inspector/graph/routing.py`](../src/dendro_inspector/graph/routing.py)
- [`src/dendro_inspector/graph/executor.py`](../src/dendro_inspector/graph/executor.py)
- [`tests/contract/test_graph_contract.py`](../tests/contract/test_graph_contract.py)
