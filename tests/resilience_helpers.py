"""Test doubles for the resilience tests: fake time, scripted failing calls and SDK errors.

``FakeTime`` replaces the wrapper's clock, sleep and random source, so no
test waits for real; ``FlakyCall`` raises scripted errors before it answers.
"""

import httpx
import openai

from orchestration.error_handling import RunResilience
from orchestration.settings import load_run_settings

REQUEST = httpx.Request("POST", "https://openrouter.test/api/v1/chat/completions")
"""A request to attach to the SDK errors built in the tests."""


def status_error(cls: type[openai.APIStatusError], status: int, headers: dict | None = None):
    """Returns an OpenAI SDK status error with a real HTTP response.

    Args:
        cls: The SDK exception class.
        status: HTTP status code of the response.
        headers: Response headers, e.g. ``Retry-After``.

    Returns:
        The exception instance.
    """
    response = httpx.Response(status, request=REQUEST, headers=headers or {})
    return cls(f"HTTP {status}", response=response, body=None)


def transient() -> Exception:
    """Returns a transient error (a lost connection)."""
    return openai.APIConnectionError(request=REQUEST)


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

    async def async_sleep(self, seconds: float) -> None:
        """Records a wait like ``sleep``, without blocking the event loop.

        Args:
            seconds: Seconds to wait.
        """
        self.sleep(seconds)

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


def make_resilience(fake: FakeTime, deadline: float | None = None, **settings) -> RunResilience:
    """Returns a run context with default settings changed by ``settings`` and fake time.

    Args:
        fake: The fake clock, sleep and random source.
        deadline: Moment, on the fake clock, when the run is out of time.
        **settings: Environment variables to set, e.g. ``RETRY_MAX="0"``.

    Returns:
        The resilience context, with an empty registry of breakers.
    """
    return RunResilience(
        settings=load_run_settings(settings), deadline=deadline,
        clock=fake.clock, sleep=fake.sleep, random=fake.random, async_sleep=fake.async_sleep,
    )
