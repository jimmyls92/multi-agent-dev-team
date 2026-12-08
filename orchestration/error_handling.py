"""Error classification and retries for every LLM and tool call (C4.2).

``classify_error`` gives each failure one class (DEC-220, DEC-227).
``call_resilient`` runs one call and retries it, at most ``RETRY_MAX``
times, when its class is ``transient`` or ``unknown``, with exponential
backoff, jitter and a cap (DEC-221). A ``Retry-After`` header replaces the
computed wait (DEC-234), and no wait or attempt passes the run's deadline.
When the call fails for good it raises ``StructuredError``.

The run's settings, deadline, clock, sleep and random source live in a
``RunResilience`` held in a context variable (DEC-237), so callers do not
pass them and tests replace the clock without waiting.

Typical usage example:

    with RunResilience(settings, deadline=deadline).activate():
        reply = call_resilient("openai/gpt-4.1-mini", lambda: model.invoke(messages))
"""

import logging
import os
import random
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Literal, TypeVar

import openai
from mcp.shared.exceptions import McpError

from llm_client import MissingApiKeyError
from orchestration.settings import RunSettings, load_run_settings

logger = logging.getLogger(__name__)

T = TypeVar("T")

ErrorClass = Literal[
    "transient", "unknown", "permanent_request", "permanent_config", "deadline", "circuit_open"
]

RETRYABLE: frozenset[str] = frozenset({"transient", "unknown"})
"""Classes retried by ``call_resilient`` (DEC-220, DEC-227)."""

_REASON_LIMIT = 300
"""Most characters of an error message kept in a ``StructuredError``."""

# DEC-220: an explicit table of the OpenAI SDK's exceptions; the order
# matters, since APITimeoutError is a subclass of APIConnectionError.
_POLICY: tuple[tuple[type[BaseException], ErrorClass], ...] = (
    (MissingApiKeyError, "permanent_config"),
    (openai.AuthenticationError, "permanent_config"),
    (openai.PermissionDeniedError, "permanent_config"),
    (openai.NotFoundError, "permanent_config"),
    (openai.BadRequestError, "permanent_request"),
    (openai.UnprocessableEntityError, "permanent_request"),
    (openai.APITimeoutError, "transient"),
    (openai.APIConnectionError, "transient"),
    (openai.RateLimitError, "transient"),
    (openai.InternalServerError, "transient"),
    (McpError, "transient"),
    (OSError, "transient"),
)


class StructuredError(Exception):
    """Raised when a call fails for good: no retry is left or none is allowed (DEC-223).

    Attributes:
        error_class: The class of the failure.
        key: What was called: a model id, ``mcp`` or a tool name.
        reason: The last error's type and message, cut to a safe length.
        retries: Retries made before giving up.
    """

    def __init__(self, error_class: ErrorClass, key: str, reason: str, retries: int) -> None:
        """Stores the failure's details.

        Args:
            error_class: The class of the failure.
            key: What was called.
            reason: The last error's type and message.
            retries: Retries made before giving up.
        """
        self.error_class = error_class
        self.key = key
        self.reason = reason[:_REASON_LIMIT]
        self.retries = retries
        super().__init__(f"{error_class} on {key} after {retries} retries: {self.reason}")


def classify_error(error: BaseException) -> ErrorClass:
    """Returns the class of a failure (DEC-220, DEC-227).

    Args:
        error: The exception a call raised.

    Returns:
        The class from the explicit table; a ``StructuredError`` keeps its
        own class; anything not in the table is ``unknown``, which is
        retried like a transient failure.
    """
    if isinstance(error, StructuredError):
        return error.error_class
    for kind, error_class in _POLICY:
        if isinstance(error, kind):
            return error_class
    return "unknown"


def _describe(error: BaseException) -> str:
    """Returns an error's type and message, as one line.

    Args:
        error: The exception.

    Returns:
        ``"Type: message"``.
    """
    return f"{type(error).__name__}: {error}".replace("\n", " ")


def _retry_after(error: BaseException) -> float | None:
    """Returns the seconds a provider asked to wait, if it said so (DEC-234).

    Args:
        error: The exception; only OpenAI SDK status errors carry headers.

    Returns:
        The ``Retry-After`` (or ``retry-after-ms``) value in seconds, or None
        when there is no usable header (missing, a date, or not positive).
    """
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    for name, scale in (("retry-after-ms", 0.001), ("retry-after", 1.0)):
        try:
            seconds = float(headers.get(name)) * scale
        except (TypeError, ValueError):
            continue
        if seconds > 0:
            return seconds
    return None


@dataclass
class RunResilience:
    """What ``call_resilient`` needs from the run, in a context variable (DEC-237).

    Attributes:
        settings: The run's settings (retries, delays, cool-down).
        deadline: ``clock()`` value at which the run is out of time; None
            without a time limit.
        clock: Monotonic clock in seconds.
        sleep: Waits a number of seconds.
        random: Returns a float in ``[0, 1]``, the jitter source.
    """
    settings: RunSettings
    deadline: float | None = None
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    random: Callable[[], float] = field(default=random.random)

    @contextmanager
    def activate(self) -> Iterator["RunResilience"]:
        """Makes this the context of every ``call_resilient`` inside the block.

        Yields:
            This context.
        """
        token = _current.set(self)
        try:
            yield self
        finally:
            _current.reset(token)

    def backoff(self, retry: int) -> float:
        """Returns the computed wait before a retry: exponential, capped, with jitter (DEC-221).

        Args:
            retry: The retry about to be made, from 1.

        Returns:
            ``min(RETRY_MAX_DELAY, RETRY_BASE_DELAY × 2^(retry-1))`` times a
            random factor in ``[0.5, 1]``.
        """
        step = min(self.settings.retry_max_delay, self.settings.retry_base_delay * 2 ** (retry - 1))
        return step * (0.5 + 0.5 * self.random())

    def out_of_time(self, after: float = 0.0) -> bool:
        """Returns whether the deadline passes within ``after`` seconds.

        Args:
            after: Seconds from now.

        Returns:
            False without a deadline.
        """
        return self.deadline is not None and self.clock() + after >= self.deadline


_current: ContextVar[RunResilience | None] = ContextVar("run_resilience", default=None)


def current_resilience() -> RunResilience:
    """Returns the active run's context, or one built from the environment.

    Returns:
        The context set by ``RunResilience.activate``; outside a run, a new
        one with the settings of ``os.environ`` and no deadline.
    """
    return _current.get() or RunResilience(settings=load_run_settings(os.environ))


def call_resilient(key: str, call: Callable[[], T]) -> T:
    """Returns the result of one call, retried when its failure may pass (C4.2).

    ``transient`` and ``unknown`` failures are retried up to ``RETRY_MAX``
    times; each retry logs one WARNING. Any other class fails at once.

    Args:
        key: What is called: a model id, ``mcp`` or a tool name; it names
            the call in the log.
        call: The call itself, without arguments.

    Returns:
        What ``call`` returns.

    Raises:
        StructuredError: When the call fails with a class that is not
            retried, when its retries are spent, or with class ``deadline``
            when the next attempt or wait would pass the run's deadline.
    """
    context = current_resilience()
    retry_max = context.settings.retry_max
    retries = 0
    last = "the run was already out of time"
    while True:
        if context.out_of_time():
            raise StructuredError("deadline", key, f"out of time; last error {last}", retries)
        try:
            return call()
        except Exception as error:
            error_class, last = classify_error(error), _describe(error)
            if error_class not in RETRYABLE or retries == retry_max:
                raise StructuredError(error_class, key, last, retries) from error
            retries += 1
            hinted = _retry_after(error)
            wait = (
                min(hinted, context.settings.retry_max_delay) if hinted is not None
                else context.backoff(retries)
            )
            if context.out_of_time(after=wait):
                raise StructuredError("deadline", key, f"no time to retry; last error {last}", retries - 1) from error
            logger.warning(
                "%s: retry %d of %d (attempt %d of %d) after %s %s; waiting %.2f s",
                key, retries, retry_max, retries + 1, retry_max + 1, error_class, last, wait,
            )
            context.sleep(wait)
