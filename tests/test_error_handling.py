"""Tests of error classification, retries and backoff (Lab 4.2, T1).

Covers spec `lab_4_2_resilience` AC-4.2-1 to AC-4.2-9 (DEC-220, DEC-221,
DEC-227, DEC-234, DEC-236). No test waits for real: the wrapper's clock,
sleep and random source are replaced by ``FakeTime``.
"""

import logging

import httpx
import openai
import pytest
from mcp.shared.exceptions import McpError
from mcp.types import ErrorData

from llm_client import MissingApiKeyError
from orchestration import graph
from orchestration.error_handling import RunResilience, StructuredError, call_resilient, classify_error
from orchestration.settings import RunSettings, load_run_settings, timeout_warning

_REQUEST = httpx.Request("POST", "https://openrouter.test/api/v1/chat/completions")


def _status_error(cls: type[openai.APIStatusError], status: int, headers: dict | None = None):
    """Returns an OpenAI SDK status error with a real HTTP response.

    Args:
        cls: The SDK exception class.
        status: HTTP status code of the response.
        headers: Response headers, e.g. ``Retry-After``.

    Returns:
        The exception instance.
    """
    response = httpx.Response(status, request=_REQUEST, headers=headers or {})
    return cls(f"HTTP {status}", response=response, body=None)


def _transient() -> Exception:
    """Returns a transient error (a lost connection)."""
    return openai.APIConnectionError(request=_REQUEST)


class FakeTime:
    """A clock, a sleep and a random source that never wait.

    Attributes:
        now: Current time in seconds.
        sleeps: Every wait requested, in order.
        value: What the random source returns, in ``[0, 1]``.
    """

    def __init__(self, value: float = 1.0) -> None:
        """Starts at time 0.

        Args:
            value: Fixed output of the random source.
        """
        self.now = 0.0
        self.sleeps: list[float] = []
        self.value = value

    def clock(self) -> float:
        """Returns the current fake time."""
        return self.now

    def sleep(self, seconds: float) -> None:
        """Records a wait and moves the clock forward by it.

        Args:
            seconds: Seconds to wait.
        """
        self.sleeps.append(seconds)
        self.now += seconds

    def random(self) -> float:
        """Returns the fixed random value."""
        return self.value


class FlakyCall:
    """A call that raises the given errors in order, then returns ``"ok"``.

    Attributes:
        errors: Errors still to raise; ``None`` means "return".
        calls: How many times it ran.
        always: An error raised on every call once ``errors`` is spent.
    """

    def __init__(self, *errors: Exception | None, always: Exception | None = None) -> None:
        """Stores the errors to raise.

        Args:
            *errors: Errors to raise on the first calls, in order.
            always: Error raised on every later call; None returns "ok".
        """
        self.errors = list(errors)
        self.calls = 0
        self.always = always

    def __call__(self) -> str:
        """Runs once: raises the next error or returns ``"ok"``.

        Returns:
            ``"ok"`` when there is no error to raise.

        Raises:
            Exception: The next scripted error.
        """
        self.calls += 1
        error = self.errors.pop(0) if self.errors else self.always
        if error is not None:
            raise error
        return "ok"


def _resilience(fake: FakeTime, deadline: float | None = None, **settings) -> RunResilience:
    """Returns a run context with default settings changed by ``settings`` and fake time.

    Args:
        fake: The fake clock, sleep and random source.
        deadline: Moment, on the fake clock, when the run is out of time.
        **settings: Environment variables to set, e.g. ``RETRY_MAX="0"``.

    Returns:
        The resilience context.
    """
    return RunResilience(
        settings=load_run_settings(settings), deadline=deadline,
        clock=fake.clock, sleep=fake.sleep, random=fake.random,
    )


def _retry_warnings(caplog) -> list[logging.LogRecord]:
    """Returns the WARNING records about a retry."""
    return [r for r in caplog.records if r.levelno == logging.WARNING and "retry" in r.getMessage()]


# --- AC-4.2-1 ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (openai.APIConnectionError(request=_REQUEST), "transient"),
        (openai.APITimeoutError(request=_REQUEST), "transient"),
        (_status_error(openai.RateLimitError, 429), "transient"),
        (_status_error(openai.InternalServerError, 503), "transient"),
        (_status_error(openai.BadRequestError, 400), "permanent_request"),
        (_status_error(openai.UnprocessableEntityError, 422), "permanent_request"),
        (_status_error(openai.AuthenticationError, 401), "permanent_config"),
        (_status_error(openai.PermissionDeniedError, 403), "permanent_config"),
        (_status_error(openai.NotFoundError, 404), "permanent_config"),
        (MissingApiKeyError("OPENROUTER_API_KEY is not set"), "permanent_config"),
        (OSError("pipe broken"), "transient"),
        (McpError(ErrorData(code=-1, message="timed out")), "transient"),
        (_status_error(openai.ConflictError, 409), "unknown"),
        (TypeError("bad"), "unknown"),
        (AttributeError("bad"), "unknown"),
        (Exception("bad"), "unknown"),
    ],
)
def test_ac_4_2_1_classify_error(error, expected):
    assert classify_error(error) == expected


# --- AC-4.2-2 to AC-4.2-5 ---------------------------------------------------


def test_ac_4_2_2_transient_then_success(caplog):
    fake, call = FakeTime(), FlakyCall(_transient(), _transient())

    with _resilience(fake).activate(), caplog.at_level(logging.WARNING):
        result = call_resilient("model-a", call)

    assert result == "ok"
    assert call.calls == 3
    warnings = _retry_warnings(caplog)
    assert len(warnings) == 2
    for record, attempt in zip(warnings, ("2 of 4", "3 of 4")):
        message = record.getMessage()
        assert attempt in message
        assert "transient" in message and "APIConnectionError" in message
        assert "model-a" in message and "waiting" in message


def test_ac_4_2_3_persistent_failure_stops():
    fake, call = FakeTime(), FlakyCall(always=_transient())

    with _resilience(fake).activate(), pytest.raises(StructuredError) as raised:
        call_resilient("model-a", call)

    assert call.calls == 4
    error = raised.value
    assert (error.error_class, error.key, error.retries) == ("transient", "model-a", 3)
    assert "APIConnectionError" in error.reason


def test_ac_4_2_4_unknown_is_retried(caplog):
    fake, call = FakeTime(), FlakyCall(RuntimeError("boom"))

    with _resilience(fake).activate(), caplog.at_level(logging.WARNING):
        assert call_resilient("model-a", call) == "ok"

    assert call.calls == 2
    [warning] = _retry_warnings(caplog)
    assert "unknown" in warning.getMessage() and "RuntimeError" in warning.getMessage()


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (_status_error(openai.AuthenticationError, 401), "permanent_config"),
        (_status_error(openai.BadRequestError, 400), "permanent_request"),
    ],
)
def test_ac_4_2_5_permanent_not_retried(error, expected, caplog):
    fake, call = FakeTime(), FlakyCall(always=error)

    with _resilience(fake).activate(), caplog.at_level(logging.WARNING), pytest.raises(StructuredError) as raised:
        call_resilient("model-a", call)

    assert call.calls == 1
    assert fake.sleeps == []
    assert _retry_warnings(caplog) == []
    assert (raised.value.error_class, raised.value.retries) == (expected, 0)


# --- AC-4.2-6 to AC-4.2-8 ---------------------------------------------------


def _waits(value: float, **settings) -> list[float]:
    """Returns the waits of a call that always fails, with a fixed random value.

    Args:
        value: What the random source returns.
        **settings: Environment variables for the run settings.

    Returns:
        The waits requested between attempts.
    """
    fake = FakeTime(value)
    with _resilience(fake, **settings).activate(), pytest.raises(StructuredError):
        call_resilient("model-a", FlakyCall(always=_transient()))
    return fake.sleeps


def test_ac_4_2_6_backoff_with_jitter():
    low = _waits(0.0, RETRY_BASE_DELAY="1", RETRY_MAX_DELAY="8")
    high = _waits(1.0, RETRY_BASE_DELAY="1", RETRY_MAX_DELAY="8")

    assert len(low) == len(high) == 3
    for n, (a, b) in enumerate(zip(low, high), start=1):
        step = min(8, 2 ** (n - 1))
        assert 0.5 * step <= a <= step and 0.5 * step <= b <= step
    assert low != high
    assert low[0] < low[1] < low[2] and high[0] < high[1] < high[2]
    assert max(_waits(1.0, RETRY_BASE_DELAY="4", RETRY_MAX_DELAY="5")) <= 5


def test_ac_4_2_7_retry_after_honoured():
    short = _status_error(openai.RateLimitError, 429, {"Retry-After": "3"})
    long = _status_error(openai.RateLimitError, 429, {"Retry-After": "120"})

    for error, expected in ((short, 3), (long, 8)):
        fake = FakeTime(0.0)
        with _resilience(fake, RETRY_MAX_DELAY="8").activate():
            call_resilient("model-a", FlakyCall(error))
        assert fake.sleeps == [expected]


def test_ac_4_2_8_deadline_stops_retries():
    fake, call = FakeTime(1.0), FlakyCall(always=_transient())

    with _resilience(fake, deadline=1.5).activate(), pytest.raises(StructuredError) as raised:
        call_resilient("model-a", call)

    assert call.calls == 2
    assert fake.sleeps == [1.0]
    assert raised.value.error_class == "deadline"
    assert "APIConnectionError" in raised.value.reason


def test_ac_4_2_8_no_attempt_after_deadline():
    fake, call = FakeTime(), FlakyCall()
    fake.now = 10.0

    with _resilience(fake, deadline=5.0).activate(), pytest.raises(StructuredError) as raised:
        call_resilient("model-a", call)

    assert call.calls == 0
    assert raised.value.error_class == "deadline"


# --- AC-4.2-9 ---------------------------------------------------------------


def test_ac_4_2_9_retry_settings_defaults():
    settings = load_run_settings({})

    assert (settings.retry_max, settings.retry_base_delay) == (3, 1)
    assert (settings.retry_max_delay, settings.breaker_cooldown) == (8, 30)
    assert timeout_warning(settings) == ""


def test_ac_4_2_9_retry_max_zero_makes_one_attempt():
    fake, call = FakeTime(), FlakyCall(always=_transient())

    with _resilience(fake, RETRY_MAX="0").activate(), pytest.raises(StructuredError) as raised:
        call_resilient("model-a", call)

    assert call.calls == 1
    assert raised.value.retries == 0


@pytest.mark.parametrize(
    ("env", "match"),
    [
        ({"RETRY_MAX": "4"}, "RETRY_MAX must be at most 3"),
        ({"RETRY_MAX": "-1"}, "RETRY_MAX"),
        ({"RETRY_BASE_DELAY": "0"}, "RETRY_BASE_DELAY"),
        ({"RETRY_BASE_DELAY": "4", "RETRY_MAX_DELAY": "2"}, "RETRY_MAX_DELAY"),
        ({"BREAKER_COOLDOWN": "0"}, "BREAKER_COOLDOWN"),
    ],
)
def test_ac_4_2_9_invalid_retry_settings(env, match):
    with pytest.raises(ValueError, match=match):
        load_run_settings(env)


def test_ac_4_2_9_timeout_warning_at_start(monkeypatch, caplog):
    monkeypatch.setenv("LLM_TIMEOUT", "600")
    monkeypatch.setenv("RUN_TIMEOUT", "60")

    def no_archive(*args):
        """Stops the run right after its settings are read."""
        raise OSError("stop here")

    monkeypatch.setattr(graph.workspace, "archive_workspace", no_archive)

    with caplog.at_level(logging.WARNING):
        state = graph.run("a requirement")

    assert state.error.startswith("Workspace")
    warnings = [r.getMessage() for r in caplog.records if "RUN_TIMEOUT" in r.getMessage()]
    assert len(warnings) == 1
    assert "2424 s" in warnings[0]
    assert isinstance(load_run_settings({"LLM_TIMEOUT": "600", "RUN_TIMEOUT": "60"}), RunSettings)
