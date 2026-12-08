"""Tests of the circuit breaker and its per-run registry (Lab 4.2, T2).

Covers spec `lab_4_2_resilience` AC-4.2-10 to AC-4.2-15 (DEC-222, DEC-223,
DEC-226, DEC-229, DEC-235, DEC-240..DEC-242). Time is fake: the cool-down
passes by moving ``FakeTime.now``.
"""

import logging

import openai
import pytest

from orchestration.error_handling import (
    StructuredError,
    call_resilient,
    current_resilience,
    reset_default_resilience,
)
from tests.resilience_helpers import FakeTime, FlakyCall, make_resilience, status_error, transient


def _fail(key: str, error: Exception | None = None) -> FlakyCall:
    """Makes one call through the wrapper that always fails, and returns it.

    Args:
        key: The breaker's key.
        error: The error to raise; a transient one by default.

    Returns:
        The failing call, to read how many times it ran.
    """
    call = FlakyCall(always=error or transient())
    with pytest.raises(StructuredError):
        call_resilient(key, call)
    return call


def _transitions(caplog) -> list[str]:
    """Returns the WARNING messages about a breaker's change of state."""
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "->" in r.getMessage()]


def _open(fake: FakeTime, key: str = "m"):
    """Opens the breaker of ``key`` with 3 failed calls in the active context.

    Args:
        fake: The fake time of the active context.
        key: The breaker's key.

    Returns:
        The fake time at which the breaker opened.
    """
    for _ in range(3):
        _fail(key)
    assert current_resilience().breaker(key).state == "open"
    return fake.now


# --- AC-4.2-10 and AC-4.2-11 -----------------------------------------------


def test_ac_4_2_10_opens_after_three_calls(caplog):
    fake = FakeTime()
    with make_resilience(fake).activate() as context, caplog.at_level(logging.WARNING):
        attempts = [_fail("m").calls for _ in range(2)]
        assert context.breaker("m").state == "closed"
        attempts.append(_fail("m").calls)

    assert attempts == [4, 4, 4]
    assert context.breaker("m").state == "open"
    [transition] = _transitions(caplog)
    assert "m" in transition and "closed -> open" in transition and "30 s" in transition


def test_ac_4_2_11_success_resets():
    with make_resilience(FakeTime()).activate() as context:
        _fail("m"), _fail("m")
        assert call_resilient("m", FlakyCall()) == "ok"
        _fail("m"), _fail("m")

    assert context.breaker("m").state == "closed"


# --- AC-4.2-12 and AC-4.2-13 -----------------------------------------------


def test_ac_4_2_12_open_fails_fast():
    fake = FakeTime()
    with make_resilience(fake).activate():
        opened = _open(fake)
        waited = list(fake.sleeps)
        call = FlakyCall()
        with pytest.raises(StructuredError) as raised:
            call_resilient("m", call)

    assert call.calls == 0
    assert fake.sleeps == waited
    error = raised.value
    assert (error.error_class, error.key) == ("circuit_open", "m")
    assert "APIConnectionError" in error.reason
    assert error.retry_at == opened + 30


def test_ac_4_2_13_still_open_before_cooldown():
    fake = FakeTime()
    with make_resilience(fake).activate() as context:
        fake.now = _open(fake) + 29
        with pytest.raises(StructuredError) as raised:
            call_resilient("m", FlakyCall())

    assert raised.value.error_class == "circuit_open"
    assert context.breaker("m").state == "open"


def test_ac_4_2_13_probe_success_closes(caplog):
    fake = FakeTime()
    with make_resilience(fake).activate() as context:
        fake.now = _open(fake) + 30
        call = FlakyCall()
        with caplog.at_level(logging.WARNING):
            assert call_resilient("m", call) == "ok"

    assert call.calls == 1
    assert context.breaker("m").state == "closed"
    transitions = _transitions(caplog)
    assert ["open -> half_open" in t for t in transitions] == [False, True, False]
    assert "half_open -> closed" in transitions[2]


def test_ac_4_2_13_probe_failure_reopens(caplog):
    fake = FakeTime()
    with make_resilience(fake, BREAKER_COOLDOWN="45").activate() as context:
        fake.now = _open(fake) + 45
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            call = _fail("m")
        reopened = fake.now
        with pytest.raises(StructuredError) as raised:
            call_resilient("m", FlakyCall())

    assert call.calls == 1
    assert context.breaker("m").state == "open"
    assert [t.split(": ", 1)[1][:17] for t in _transitions(caplog)] == ["open -> half_open", "half_open -> open"]
    assert raised.value.retry_at == reopened + 45


def test_ac_4_2_13_probe_permanent_error_closes():
    fake = FakeTime()
    with make_resilience(fake).activate() as context:
        fake.now = _open(fake) + 30
        call = _fail("m", status_error(openai.AuthenticationError, 401))

    assert call.calls == 1
    assert context.breaker("m").state == "closed"


# --- AC-4.2-14 --------------------------------------------------------------


def test_ac_4_2_14_permanent_does_not_count():
    with make_resilience(FakeTime()).activate() as context:
        for _ in range(3):
            _fail("m", status_error(openai.BadRequestError, 400))
        for _ in range(3):
            _fail("m", status_error(openai.AuthenticationError, 401))

    assert context.breaker("m").state == "closed"


def test_ac_4_2_14_deadline_does_not_count():
    fake = FakeTime()
    with make_resilience(fake, deadline=0.5).activate() as context:
        for _ in range(3):
            call = _fail("m")
            fake.now = 0.0

    assert call.calls == 1
    assert context.breaker("m").state == "closed"


# --- AC-4.2-15 --------------------------------------------------------------


def test_ac_4_2_15_breakers_are_isolated():
    fake = FakeTime()
    with make_resilience(fake).activate():
        _open(fake, "a")
        assert call_resilient("b", FlakyCall()) == "ok"
        assert call_resilient("mcp", FlakyCall()) == "ok"
        with pytest.raises(StructuredError):
            call_resilient("a", FlakyCall())

    with make_resilience(FakeTime()).activate() as next_run:
        assert next_run.breaker("a").state == "closed"
        assert call_resilient("a", FlakyCall()) == "ok"


def test_ac_4_2_15_default_context_outside_a_run():
    first = current_resilience()
    assert current_resilience() is first

    reset_default_resilience()

    assert current_resilience() is not first
