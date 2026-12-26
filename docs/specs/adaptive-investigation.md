# Adaptive investigation: letting hypotheses ask the photographs a question

- **Status:** Draft
- **Owner:** Dendro Inspector maintainers
- **Date:** 2026-12-24
- **Last-verified:** 2026-12-26

Why the graph gained an optional second look at the photographs, what is built, what is not
known, and the comparison that decides whether it is ever switched on. How it works is in
[model roles](../model-roles.md#adaptive-investigation-experimental).

| Claim | Status |
| --- | --- |
| Where recorded runs lost evidence and hypotheses | `VERIFIED` by `dendro loss-audit` on 130 recorded inspections, two rows by an earlier version of it |
| The investigation works as described, and is absent when off | `VERIFIED` by local tests with scripted models and synthetic scenes |
| It cannot clear a tree the evidence had ruled out | `VERIFIED` on synthetic scenes built from the cards, below |
| It improves answers | `UNKNOWN`: no model has run it |

## What was measured

130 finished inspections of November 2026 on development photographs, two model routes, 577
photographs, trace schema 6. 85 named a tree and 45 did not. `loss-audit` reads no labels:

| Loss | Records | Of the 45 unnamed | Occurrences |
| --- | --- | --- | --- |
| A photograph no observation names | 43 | 12 | 141 of 577 |
| A trusted reading a correction did not bring back | 10 | 6 | 33 |
| A photograph a correction did not bring back | 3 | 1 | 10 |
| A hypothesis proposed and refused by its card | 49 | 11 | 63 |
| A card the evidence opens and nobody proposed | 116 | 35 | 254 |
| A telling feature unread on an organ in view | 123 | 45 | 449 |
| A name resting on one photograph of several | 48 of 85 named | | 51 |
| Readings that cannot describe one tree | 39 | 12 | 44 |

Read with care:

- **Photo coverage hides unread photographs.** Of the 141, 136 are listed under a subject and
  so count as `referenced`, though no reading cites them. One is `missing`.
- **Ten inspections retried, and all ten lost a trusted reading.** The retry replaces the
  packet. It was meant to repair one finding.
- **A card nobody proposed is rarely a lost answer.** The evidence opens a card by any trusted
  match, shared features included. Of the 254, two had a distinguishing reading and nothing
  against them, one of those in an unnamed record. The rest lacked what a name needs.
- **Unread is not unreadable-by-mistake.** The count says that the organ was seen on some
  photograph, not that the feature could be made out. One feature, `bark.plate_build`, is open
  in 41 of the 45 unnamed records, so the number partly describes a few cards.
- **Conflicts have three causes** that a count cannot separate: two trees under one subject,
  one trunk at two heights, and a misreading.
- **Two rows come from an earlier version of the audit and were not counted again**, because the
  runs are not in the repository. It listed at most ten unread features for a subject, so 449 and
  41 are lower bounds under the old rules. The counts of 123 and 45 records also used the old
  test for visibility. The current audit excludes organs mentioned only by the uploader or
  reported out of view. The earlier audit judged a name by the card of that name alone, so
  48 and 51 miss names broader than the card that led to them, such as a maple answered as
  `acer`, and names given on a combination. They can also include a name that a second card
  behind it shows on another photograph.

Two more figures from the same records. 36 subject verdicts were held back because no
distinguishing feature had been read. Reviewers asked for a new photograph about 370 times and
for another look at the ones in hand 15 times.

## What this says about the graph

The criteria are not what stops it. Relaxing the distinguishing-feature rule offline names more
trees, some of them wrongly, from the same readings. What is fixed is the order: photographs
are read once, by a call that does not know which question matters, and three reviewers and an
arbiter then argue over that list. None of them can add a reading, so a better argument cannot
recover what was not looked at, and the only way back replaces everything.

The change is therefore to the method of collecting evidence, not to the rules of deciding.

## Alternatives not taken

| Alternative | Why not |
| --- | --- |
| Accept weaker support, or let a hypothesis lower the bar | Turns abstentions into wrong names. Excluded by the determinism boundary |
| A fixed checklist of features for each genus or pair | One more rigid list. It asks what the authors expected and not what this case leaves open |
| Ask for every feature on every photograph | An earlier comparison found one photograph per call doubled false reports, at several times the cost |
| Replace the graph with one agent that looks, ranks and concludes | The caller that wants an answer would also read the photograph. Nothing would separate what was seen from what was hoped for |
| More reviewers, or agreement between models | They share the readings and the photograph. Agreement is not evidence |

## What is built

An investigator that sees the open differential and decides freely what to look at or whether
to stop; a probe that makes each look without knowing what is hoped for; and code that admits
the checks, merges the readings and keeps an account of each. New evidence re-enters the
released graph at the quality gate. Setting: `DENDRO_INVESTIGATION`, `off` by default.

The model is free in what to doubt, which alternative to raise, where to look and when to stop.
It is not free to report a reading, to make a repeated look count twice, to ask until the
answer changes, or to name a tree without the evidence every other answer needs.

**One rule was wrong at first.** Two looks that disagreed both stopped counting, for a tree and
against it. A sweep over the cards built 104 scenes that name a tree, added one trusted reading
against it, and had that reading looked at again: once disputed, once placed on another tree.
With the first rule 132 of those 198 looks turned a withheld answer into a name or raised its
confidence. None do now. The scenes are synthetic: they show what the rules allow, not how often
a model would do it.

## Limits

- **Nothing is known about accuracy**, cost per case in practice, how well a model places the
  close-up box, or how reliably it recognises the same tree on two photographs.
- **More looks, more misreadings.** A misread distinguishing feature can earn a wrong name.
  This is the main risk, so the wrong-name rate is the first criterion below.
- **The choice of looks is not blind**, only the looks are. The probe also receives the whole
  domain prompt, as the extractor does, and with several subjects their descriptions.
- **It starts after candidates exist.** An inspection the quality gate ends for lack of
  evidence never reaches it. None of the 45 ended there.
- **An objection is kept even when it was the mistake.** Where a neighbour's leaf had ruled the
  right tree out, a look that sees whose leaf it is says so and does not give the name back.
  Only a reading of the same feature on another photograph can, by the released rule that one
  organ may be read twice.
- **An alternative raised when no look changes the evidence is recorded and not weighed.** The
  candidates are derived again only from new evidence. By the count above that costs little.
- **A correction whose looks find nothing is still reviewed again**, as it is after a
  re-extraction that returns the same packet, so a reviewer may answer differently about
  evidence that has not changed. The comparison counts such answers.
- **Subjects are not redrawn.** A look can say that a photograph shows another tree and take
  its reading out of account. It cannot split one subject into two or join two that are one
  tree, and an enabled investigation also removes the re-extraction that could have.
- **Another photograph is not always another witness.** Agreement is counted over distinct
  photographs. Three views of one cut are three photographs and one cut, and code cannot tell.
- **It can only add what the cards can use.** Where a card's distinguishing features cannot be
  photographed at the distance people photograph trees, the answer is a card review by the
  owner, not another look.

## Order of measurement

Nothing here has been run. Every step after the first costs model calls and needs the owner's
approval.

1. **Offline**, done: `loss-audit` on recorded runs; tests with scripted models. Shows that the
   mechanism does what it says, and nothing about photographs.
2. **Shadow** on 20 to 30 development inspections, with no spend limit and no deadline set, as a
   round is not run under either. Up to two more calls each, answer unchanged.
   Read the ledger, not the labels: the share of looks that read something, that confirm, that
   contradict, that see another subject, and the investigator's reasons for stopping. Have a
   person check 50 looks against the photographs without seeing the earlier readings. **Stop
   here if more than 1 look in 10 that reported a value misread it** (proposed).
3. **Held-out**, below. Development photographs are not used to choose the settings between
   steps 2 and 3, except to stop.

## Held-out comparison

A proposal to add to [`v1-heldout-protocol.md`](v1-heldout-protocol.md) **before** it is signed,
or to run as a protocol of its own on units of its own. It uses that document's set, labels,
outcomes and unit of independence, the physical tree. It changes none of its thresholds.

| Arm | What runs |
| --- | --- |
| **B. Base** | The graph configuration being considered for release, investigation `off` |
| **B′. Base again** | The same configuration, run a second time |
| **I. Investigation** | The same configuration with `DENDRO_INVESTIGATION=enabled`, defaults otherwise |

All arms use the same commit, model, photographs and image size, in an order drawn at random
for each unit. B′ is there because two identical runs already differ: a gain of I over B no
larger than that of B′ over B is noise.

The arms do not cost the same: I makes more model calls. A gain would show that investigating
helps, not that the *choice* of looks does. Only an arm that makes as many looks chosen without
the hypotheses could show that, and it is worth building only if I passes.

**Primary outcomes**, one per physical tree. Where a tree has several units, one is drawn at
random before the run:

- **S, safety.** Among named answers, I's wrong-genus rate is at most 5% and not above B's, and
  on units with no card or no establishable genus I names a carded genus no more often than B.
- **G, gain.** More trees go from not-correct to correct than the reverse (exact McNemar test,
  two-sided p < 0.05), and the net gain exceeds that of B′ over B.

| Result | Decision (proposed) |
| --- | --- |
| S and G hold | `enabled` may become the default, as a separate change |
| S fails | It stays off. The wrong names are read look by look in the ledger |
| S holds, G does not | It stays off. No cost is taken on for a gain that was not shown |

**Size.** For G, 12 trees gained against 2 lost gives p = 0.013 and 10 against 2 gives 0.039;
9 against 2 is not enough (0.065). For S, a 95% Wilson upper bound at or under 5% needs 74
named trees with none wrong, or 110 with one. A set of 80 trees can therefore show a gain and
cannot by itself establish the 5% ceiling; the report must say which of the two it did.

**Also reported, deciding nothing:** each unit's outcome under all arms, with the full table of
moves between correct, wrong and withheld (withheld to correct and withheld to wrong above
all); correct names withdrawn by a contradicting look; answers that changed with no change in
evidence; results apart for `mixed_subjects`, `bark_only` and `confusable`; model calls, tokens
and time.

**Fixed before the first answer is read:** the commit, prompts and settings; the unit list and
its random draws; who labels. Labels come from a specialist who has not seen any arm's answer.
Manual chat sessions, agreement between models and forum opinions are not labels. A change made
after reading a result needs new trees.

## Change justification

```yaml
change_justification:
  observed_failure: >
    45 of 130 recorded inspections named nothing. In all 45 a feature that would tell the open
    hypotheses apart was unread although the same organ had been read, and all ten correction
    retries lost trusted readings.
  generalized_failure_class: >
    Evidence is collected once, before any hypothesis exists, and no later step can ask the
    photographs a question; a correction replaces evidence instead of adding to it.
  independent_domain_source: >
    Domain prompt section 16 (two or three real candidates call for specific further views: the
    leaf from below, the attachment, bark at the base and higher up), section 2 (foliage counts
    only if it belongs to the tree analysed) and section 3 (are there real similar alternatives,
    is the photograph good enough).
  new_non_golden_tests: >
    tests/integration/test_investigation_end_to_end.py, tests/unit/test_evidence_ledger.py,
    tests/unit/test_differential_board.py, tests/unit/test_image_crop.py,
    tests/unit/test_loss_audit.py, and the routing and termination tests in
    tests/contract/test_graph_contract.py. Scenes are synthetic and built from the cards.
  affected_rules: >
    No card, threshold, cap or admission rule. Routing gains edges that exist only when the
    setting is on.
  benchmark_cases_rechecked: >
    The public suite with the setting off: unchanged. No golden case was run or read.
```
