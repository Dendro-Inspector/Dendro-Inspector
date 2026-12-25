"""The spend limit of one inspection.

A run has stages it must complete to have anything to say (plan, extraction, candidates,
the first review round) and stages it may add: a round of investigation, a correction retry,
which repeats extraction, candidate generation and review, and the arbiter. The limit applies
to the second kind only. A stage of that kind starts while it fits under the limit and is left
out otherwise, and the run then answers from what it already has, through the same paths a
spent retry budget and a suppressed arbiter already take. Reaching the limit is never a
failure and never a provider error dressed as uncertainty: the trace and the answer both say
that a stage was not run.

Whether a stage fits is decided before it starts, so a stage that has started finishes. Its
size in requests is known from the graph. Its size in tokens is not known in advance and is
taken from the same run: a retry is expected to cost what the round before it cost, and the
arbiter what the largest reviewer call did. Repair attempts inside a started stage are
counted afterwards and are why a limit can be exceeded by part of one stage.

An investigation comes before the first review, so its size includes the three reviews that
must follow: it may use up what a retry would have cost, and never a review. A call the run
has not made yet is taken to cost what the most similar one did. The investigator reads what
the candidate generator reads, the probe reads photographs as the extractor does, and a
review is no smaller than the candidate call. In shadow mode an investigation is only
recorded, and it is left out under any limit, a deadline included.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Final

from dendro_inspector.config import InvestigationMode
from dendro_inspector.graph.definition import NodeName

if TYPE_CHECKING:
    from dendro_inspector.config import GraphConfig
    from dendro_inspector.observability.trace import RunSpend


class Stage(StrEnum):
    """A stage the spend limit may leave out. The value is what the state and trace record."""

    INVESTIGATION = "investigation"
    CORRECTION_RETRY = "correction_retry"
    ARBITRATION = "arbitration"


#: How a stop is named where reasons are recorded: an abstention cause, an escalation
#: suppressor.
SPEND_LIMIT_REACHED: Final = "spend_limit_reached"

_REVIEWERS = (
    NodeName.BOTANICAL_REVIEWER.value,
    NodeName.CONFUSION_REVIEWER.value,
    NodeName.CONFIDENCE_REVIEWER.value,
)
#: The model calls one correction retry repeats.
_RETRY_ROUND = (
    NodeName.EVIDENCE_EXTRACTOR.value,
    NodeName.CANDIDATE_GENERATOR.value,
    *_REVIEWERS,
)
#: One round of investigation that finds something, and the reviews that must follow it.
_INVESTIGATION_ROUND = (
    NodeName.INVESTIGATOR.value,
    NodeName.EVIDENCE_PROBE.value,
    NodeName.CANDIDATE_GENERATOR.value,
    *_REVIEWERS,
)
#: Whose size stands in for a call this run has not made yet.
_SIZED_LIKE = {
    NodeName.INVESTIGATOR.value: NodeName.CANDIDATE_GENERATOR.value,
    NodeName.EVIDENCE_PROBE.value: NodeName.EVIDENCE_EXTRACTOR.value,
    **dict.fromkeys(_REVIEWERS, NodeName.CANDIDATE_GENERATOR.value),
}


def stage_size(stage: Stage, spend: RunSpend, *, investigation: bool = False) -> tuple[int, int]:
    """Requests and tokens a stage is expected to take, from this run's own last calls.

    With an ``investigation`` enabled a correction retry is one round of it.
    """
    if stage is Stage.INVESTIGATION or (stage is Stage.CORRECTION_RETRY and investigation):
        return len(_INVESTIGATION_ROUND), sum(
            spend.latest_tokens.get(node, spend.latest_tokens.get(_SIZED_LIKE.get(node, node), 0))
            for node in _INVESTIGATION_ROUND
        )
    if stage is Stage.CORRECTION_RETRY:
        return len(_RETRY_ROUND), sum(spend.latest_tokens.get(node, 0) for node in _RETRY_ROUND)
    return 1, max((spend.latest_tokens.get(node, 0) for node in _REVIEWERS), default=0)


def affords(config: GraphConfig, spend: RunSpend, stage: Stage) -> bool:
    """Whether ``stage`` still fits under the configured limits. No limit affords anything.

    A round that is only recorded fits under no limit, a deadline included. What it used would
    be missing when a correction or the arbiter is weighed later, or when the time runs out,
    and a measurement must not change the answer.
    """
    if stage is Stage.INVESTIGATION and config.investigation is not InvestigationMode.ENABLED:
        return (
            config.max_model_calls is None
            and config.max_tokens is None
            and config.deadline_seconds is None
        )
    requests, tokens = stage_size(
        stage, spend, investigation=config.investigation is InvestigationMode.ENABLED
    )
    if config.max_model_calls is not None and spend.requests + requests > config.max_model_calls:
        return False
    return config.max_tokens is None or spend.tokens + tokens <= config.max_tokens
