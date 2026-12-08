"""Tests of the circuit breaker and its per-run registry (Lab 4.2, T2).

Covers spec `lab_4_2_resilience` AC-4.2-10 to AC-4.2-15 (DEC-222, DEC-223,
DEC-226, DEC-229, DEC-235, DEC-240..DEC-242) and, from T7, AC-4.2-35 and
AC-4.2-36 (the breakers' memory across runs, DEC-254). Time is fake: the
cool-down passes by moving ``FakeTime.now``; the memory's wall clock is
replaced in ``orchestration.breaker_memory``.
"""

import logging
import os

import openai
import pytest

from orchestration import breaker_memory
from orchestration.breaker_memory import BreakerMemory, load_suspects, save_open_breakers
from orchestration.error_handling import (
    RunResilience,
    StructuredError,
    call_resilient,
    current_resilience,
    reset_default_resilience,
)
from tests.resilience_helpers import FakeTime, FlakyCall, make_resilience, status_error, transient
from tests.test_degradation import _down, _passes, _team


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


# --- AC-4.2-35 and AC-4.2-36: memory across runs (DEC-235, DEC-254) ---------


def _end_run_with_open_breaker(path, monkeypatch, saved_at: float = 1000.0) -> None:
    """Runs a context that opens the breaker of ``m`` and saves the memory, as ``run()`` does at its end.

    Args:
        path: The memory file.
        monkeypatch: Pytest's monkeypatch fixture.
        saved_at: Wall-clock time of the end of the run.
    """
    fake = FakeTime()
    monkeypatch.setattr(breaker_memory, "wall_clock", lambda: saved_at)
    with make_resilience(fake).activate() as first:
        _open(fake)
    save_open_breakers(path, first, {})


def _next_run(path, monkeypatch, at: float) -> RunResilience:
    """Returns a new run's context, started at wall-clock ``at`` from the memory file, as ``run()`` builds it."""
    monkeypatch.setattr(breaker_memory, "wall_clock", lambda: at)
    context = make_resilience(FakeTime())
    context.start_suspect(list(load_suspects(path)))
    return context


@pytest.mark.parametrize("second_call_fails", [True, False])
def test_ac_4_2_35_suspect_next_run(tmp_path, monkeypatch, caplog, second_call_fails):
    path = tmp_path / "breaker_state.json"
    _end_run_with_open_breaker(path, monkeypatch)
    caplog.clear()

    with caplog.at_level(logging.WARNING):
        context = _next_run(path, monkeypatch, at=1000.0 + 600)
        with context.activate():
            call = FlakyCall(always=transient()) if second_call_fails else FlakyCall()
            if second_call_fails:
                with pytest.raises(StructuredError):
                    call_resilient("m", call)
            else:
                assert call_resilient("m", call) == "ok"

    assert [m for m in _transitions(caplog) if "suspect" in m][0].startswith("breaker m: closed -> suspect")
    assert len([m for m in _transitions(caplog) if "closed -> suspect" in m]) == 1
    if second_call_fails:
        assert call.calls == 4
        assert context.breaker("m").state == "open"
        assert any("suspect -> open" in m for m in _transitions(caplog))
    else:
        assert call.calls == 1 and context.breaker("m").state == "closed"


def test_ac_4_2_36_stale_state_ignored(tmp_path, monkeypatch, caplog):
    path = tmp_path / "breaker_state.json"
    _end_run_with_open_breaker(path, monkeypatch, saved_at=1000.0)
    assert _next_run(path, monkeypatch, at=1000.0 + 2 * 3600).breaker("m").state == "closed"

    path.write_text("{not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert _next_run(path, monkeypatch, at=1000.0).breaker("m").state == "closed"
    assert len([r for r in caplog.records if r.levelno == logging.WARNING and "Breaker memory" in r.getMessage()]) == 1

    path.unlink()
    assert _next_run(path, monkeypatch, at=1000.0).breakers == {}


@pytest.mark.timeout(120)
def test_ac_4_2_35_run_saves_and_reads_memory(isolated_run, monkeypatch, caplog):
    monkeypatch.setenv("BREAKER_COOLDOWN", "3600")
    _team(_down() * 3, tasks=4)
    path = breaker_memory.memory_path(os.environ)
    assert BreakerMemory.model_validate_json(path.read_text(encoding="utf-8")).open == ["model-a"]

    with caplog.at_level(logging.WARNING):
        state, *_ = _team(_passes(1, 2))

    assert [t.status for t in state.tasks] == ["done", "done"]
    assert any("model-a: closed -> suspect" in m for m in _transitions(caplog))
    assert any("model-a: suspect -> closed" in m for m in _transitions(caplog))
    assert BreakerMemory.model_validate_json(path.read_text(encoding="utf-8")).open == []


def test_ac_4_2_36_untouched_suspect_is_kept(tmp_path, monkeypatch):
    path = tmp_path / "breaker_state.json"
    _end_run_with_open_breaker(path, monkeypatch, saved_at=1000.0)
    monkeypatch.setattr(breaker_memory, "wall_clock", lambda: 1600.0)
    suspects = load_suspects(path)
    context = make_resilience(FakeTime())
    context.start_suspect(list(suspects))

    save_open_breakers(path, context, suspects)

    assert load_suspects(path) == {"m": 1000.0}
    monkeypatch.setattr(breaker_memory, "wall_clock", lambda: 1000.0 + 3601)
    assert load_suspects(path) == {}


def test_ac_4_2_36_future_time_ignored(tmp_path, monkeypatch):
    path = tmp_path / "breaker_state.json"
    _end_run_with_open_breaker(path, monkeypatch, saved_at=5000.0)

    assert _next_run(path, monkeypatch, at=1000.0).breakers == {}
