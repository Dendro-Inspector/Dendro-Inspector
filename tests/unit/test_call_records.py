"""What a model call leaves in the trace, however it ended.

A run can go on without an answer, so a call that left no record would make the run look
cheaper than it was. So would a counter that only some attempts of the call reported.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pydantic import BaseModel

from dendro_inspector.observability.events import ProviderCallRecord
from dendro_inspector.observability.trace import TraceRecorder
from dendro_inspector.providers.base import (
    ContentPolicyError,
    ProviderUnavailableError,
    StructuredOutputError,
    request_structured,
    usage_sink_of,
)

NOT_JSON = StructuredOutputError("not JSON")


class Answer(BaseModel):
    verdict: str


class Provider:
    """Reports what an attempt is said to have used, and then answers or raises."""

    adapter_name = "scripted"
    model = None

    def __init__(self, *attempts: tuple[dict[str, Any], Any]) -> None:
        self._attempts = iter(attempts)

    async def generate_structured(self, *, metadata, **_: Any) -> Any:
        used, outcome = next(self._attempts)
        sink = usage_sink_of(metadata)
        assert sink is not None
        if used:
            sink.record(**used)
        if isinstance(outcome, BaseException):
            raise outcome
        return Answer(verdict=outcome)


def _recorded(*attempts: tuple[dict[str, Any], Any], fails: bool = False) -> ProviderCallRecord:
    recorder = TraceRecorder("calls")
    call = request_structured(
        provider=Provider(*attempts),
        role="primary",
        node="planner",
        prompt="inspect",
        images=(),
        response_model=Answer,
        recorder=recorder,
        max_retries=1,
    )
    if fails:
        with pytest.raises(type(attempts[-1][1])):
            asyncio.run(call)
    else:
        asyncio.run(call)
    recorder.record_node("planner")
    (record,) = recorder.build().events[0].provider_calls
    return record


@pytest.mark.parametrize(
    "error",
    [
        ProviderUnavailableError("no quota left for project-17"),
        ContentPolicyError("refused: project-17"),
        OSError("project-17 has no route"),
        TimeoutError("project-17"),
        asyncio.CancelledError("project-17"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_a_call_that_failed_is_recorded_without_the_text_of_its_error(error):
    call = _recorded(({"input_tokens": 10}, error), fails=True)
    assert (call.attempts, call.validation_failures) == (1, 0)
    assert call.failure == type(error).__name__
    assert (call.input_tokens, call.output_tokens) == (10, None)
    assert "project-17" not in call.model_dump_json()


def test_a_call_whose_repairs_ran_out_failed_too():
    call = _recorded(({}, NOT_JSON), ({}, NOT_JSON), fails=True)
    assert (call.attempts, call.validation_failures) == (2, 2)
    assert call.failure == "StructuredOutputError"


def test_an_attempt_that_failed_after_a_repair_is_counted_with_the_first():
    down = ProviderUnavailableError("connection refused")
    call = _recorded(({"output_tokens": 5}, NOT_JSON), ({}, down), fails=True)
    assert (call.attempts, call.validation_failures) == (2, 1)
    assert call.failure == "ProviderUnavailableError"
    assert (call.output_tokens, call.incomplete_usage) == (5, ("output_tokens",))


def test_a_counter_that_an_attempt_left_out_is_named():
    call = _recorded(
        ({"input_tokens": 10, "reported_cost_usd": 0.5}, NOT_JSON),
        ({"input_tokens": 20, "output_tokens": 0}, "uncertain"),
    )
    assert call.failure is None
    assert (call.input_tokens, call.output_tokens, call.reported_cost_usd) == (30, 0, 0.5)
    assert call.incomplete_usage == ("output_tokens", "reported_cost_usd")
    # No attempt reported this one, so there is no number that could be taken for a total.
    assert call.cached_input_tokens is None
