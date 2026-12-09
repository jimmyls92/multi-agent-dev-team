"""Error classification and retries for every LLM and tool call (C4.2).

``classify_error`` gives each failure one class (DEC-220, DEC-227).
``call_resilient`` runs one call and retries it, at most ``RETRY_MAX``
times, when its class is ``transient`` or ``unknown``, with exponential
backoff, jitter and a cap (DEC-221). A ``Retry-After`` header replaces the
computed wait (DEC-234), and no wait or attempt passes the run's deadline.
When the call fails for good it raises ``StructuredError``.
``acall_resilient`` does the same for an async call (the MCP read), and
``resilient_model_call`` is the ``create_agent`` middleware that puts every
model call through it (DEC-233).

Each key (a model id, ``mcp``) has a ``CircuitBreaker`` (C4.3, DEC-222): it
opens after ``FAILURE_THRESHOLD`` consecutive calls that failed after their
retries, fails every call at once while open, half-opens after
``BREAKER_COOLDOWN`` and lets one probe attempt decide. A breaker the last
run left open starts ``suspect``: its first failed call opens it at once
(DEC-235, ``orchestration.breaker_memory``). Every change of state is logged
at WARNING.

The run's settings, deadline, clock, sleep and random source live in a
``RunResilience`` held in a context variable (DEC-237), so callers do not
pass them and tests replace the clock without waiting.

Typical usage example:

    with RunResilience(settings, deadline=deadline).activate():
        reply = call_resilient("openai/gpt-4.1-mini", lambda: model.invoke(messages))
"""

import asyncio
import logging
import os
import random
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Literal, TypeVar

import openai
from langchain.agents.middleware import ModelRequest, wrap_model_call
from mcp.shared.exceptions import McpError

from llm_client import MissingApiKeyError
from orchestration.llm_cache import CacheMiss, ResponseCache, cache_only, count_hits
from orchestration.settings import RunSettings, load_run_settings
from orchestration.usage import count_retry

logger = logging.getLogger(__name__)

T = TypeVar("T")

BreakerState = Literal["closed", "open", "half_open", "suspect"]

FAILURE_THRESHOLD = 3
"""Consecutive failed calls that open a breaker; fixed by C4.3 (DEC-226)."""

ErrorClass = Literal[
    "transient", "unknown", "permanent_request", "permanent_config", "deadline", "circuit_open"
]

RETRYABLE: frozenset[str] = frozenset({"transient", "unknown"})
"""Classes retried by ``call_resilient`` (DEC-220, DEC-227)."""

default_sleep: Callable[[float], None] = time.sleep
"""The wait of a new ``RunResilience``; tests replace it so they never wait."""

default_async_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
"""The async wait of a new ``RunResilience``; tests replace it too."""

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
        retry_at: For ``circuit_open``, the clock value from which the next
            probe is allowed; None otherwise.
    """

    def __init__(
        self, error_class: ErrorClass, key: str, reason: str, retries: int, retry_at: float | None = None
    ) -> None:
        """Stores the failure's details.

        Args:
            error_class: The class of the failure.
            key: What was called.
            reason: The last error's type and message.
            retries: Retries made before giving up.
            retry_at: When the next probe is allowed, for ``circuit_open``.
        """
        self.error_class = error_class
        self.key = key
        self.reason = reason[:_REASON_LIMIT]
        self.retries = retries
        self.retry_at = retry_at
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
class CircuitBreaker:
    """The circuit breaker of one key: closed, open or half-open (C4.3, DEC-222).

    Attributes:
        key: The model id or ``mcp`` it protects.
        cooldown: Seconds it stays open before it half-opens.
        clock: Monotonic clock in seconds.
        state: ``closed`` (calls run), ``open`` (calls fail at once),
            ``half_open`` (the next call is a single-attempt probe) or
            ``suspect`` (left open by the last run: calls run with their
            retries, and the first failed call opens it, DEC-235).
        failures: Consecutive failed calls while closed.
        opened_at: Clock value when it last opened.
        last_reason: The error of the last failed call.
    """
    key: str
    cooldown: float
    clock: Callable[[], float]
    state: BreakerState = "closed"
    failures: int = 0
    opened_at: float = 0.0
    last_reason: str = ""

    def _move(self, state: BreakerState, why: str) -> None:
        """Changes the state and logs the transition at WARNING (C4.3).

        Args:
            state: The new state.
            why: The cause, for the log.
        """
        logger.warning("breaker %s: %s -> %s (%s)", self.key, self.state, state, why)
        self.state = state

    def _open(self, why: str) -> None:
        """Opens the circuit and starts its cool-down.

        Args:
            why: The cause, for the log.
        """
        self._move("open", f"{why}; cool-down {self.cooldown:g} s")
        self.opened_at = self.clock()
        self.failures = 0

    def before_call(self) -> bool:
        """Returns whether the coming call is the half-open probe, or raises while open (DEC-223).

        Returns:
            True when the cool-down is over and this call is the probe;
            False when the circuit is closed.

        Raises:
            StructuredError: With class ``circuit_open`` while the circuit
                is open and its cool-down is not over; nothing is called.
        """
        if self.state == "open":
            retry_at = self.opened_at + self.cooldown
            if self.clock() < retry_at:
                raise StructuredError(
                    "circuit_open", self.key, f"circuit open; last error {self.last_reason}", 0, retry_at=retry_at
                )
            self._move("half_open", "cool-down over; the next call is a probe")
        return self.state == "half_open"

    def start_suspect(self, why: str) -> None:
        """Marks a closed breaker as left open by the last run (DEC-235).

        Args:
            why: The cause, for the WARNING.
        """
        if self.state == "closed":
            self._move("suspect", why)

    def record_success(self) -> None:
        """Counts a call that answered: the count goes to 0 and the circuit closes."""
        self.failures = 0
        if self.state != "closed":
            self._move("closed", "the probe succeeded" if self.state == "half_open" else "the call succeeded")

    def record_failure(self, error_class: ErrorClass, reason: str) -> None:
        """Counts a call that failed for good, by its class (DEC-226, DEC-229).

        Only ``transient`` and ``unknown`` count. A ``deadline`` or a
        ``circuit_open`` says nothing about the provider and changes nothing
        (DEC-242); a permanent error during the probe, or on a ``suspect``
        breaker, shows the provider answers, so it closes the circuit
        (DEC-241). A counted failure on a ``suspect`` breaker opens it at
        once (DEC-235).

        Args:
            error_class: The class of the call's failure.
            reason: The failure, kept for the ``circuit_open`` errors.
        """
        if error_class in ("deadline", "circuit_open"):
            return
        if error_class not in RETRYABLE:
            if self.state in ("half_open", "suspect"):
                who = "the probe" if self.state == "half_open" else "the call"
                self._move("closed", f"{who} reached the provider ({error_class})")
            return
        self.last_reason = reason
        if self.state == "half_open":
            self._open("the probe failed")
            return
        if self.state == "suspect":  # DEC-235: the provider is still down; no need for 3 calls
            self._open("the first call failed after the last run left it open")
            return
        self.failures += 1
        if self.failures >= FAILURE_THRESHOLD:
            self._open(f"{self.failures} consecutive failed calls")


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
        breakers: The run's breakers by key (DEC-235).
        async_sleep: Waits a number of seconds without blocking the event
            loop, for ``acall_resilient``.
    """
    settings: RunSettings
    deadline: float | None = None
    clock: Callable[[], float] = time.monotonic
    # Read when the context is built, so tests can swap the module's defaults.
    sleep: Callable[[float], None] = field(default_factory=lambda: default_sleep)
    random: Callable[[], float] = field(default=random.random)
    breakers: dict[str, CircuitBreaker] = field(default_factory=dict)
    async_sleep: Callable[[float], Awaitable[None]] = field(default_factory=lambda: default_async_sleep)

    def breaker(self, key: str) -> CircuitBreaker:
        """Returns the breaker of a key, created closed on first use (DEC-222).

        Args:
            key: A model id or ``mcp``.

        Returns:
            The key's breaker in this run.
        """
        if key not in self.breakers:
            self.breakers[key] = CircuitBreaker(key, self.settings.breaker_cooldown, self.clock)
        return self.breakers[key]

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

    def start_suspect(self, keys: list[str]) -> None:
        """Starts the breakers of the keys the last run left open as ``suspect`` (DEC-235).

        Args:
            keys: Model ids or ``mcp``.
        """
        for key in keys:
            self.breaker(key).start_suspect("the last run left it open")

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
_default: RunResilience | None = None


def current_resilience() -> RunResilience:
    """Returns the active run's context, or the process's default one (DEC-240).

    Returns:
        The context set by ``RunResilience.activate``; outside a run, one
        shared context with the settings of ``os.environ`` and no deadline,
        built on first use, so its breakers keep their counts.
    """
    global _default
    active = _current.get()
    if active is not None:
        return active
    if _default is None:
        _default = RunResilience(settings=load_run_settings(os.environ))
    return _default


def reset_default_resilience() -> None:
    """Drops the default context; the next call outside a run builds a new one (DEC-240)."""
    global _default
    _default = None


class _Attempts:
    """The attempts of one call: what ``call_resilient`` and ``acall_resilient`` share.

    Only the way of waiting differs between the two; the breaker, the
    deadline, the classification, the backoff and the log live here.

    Attributes:
        key: What is called.
        context: The run's resilience context.
        breaker: The key's breaker; None when the call has none.
        retryable: Classes retried.
        retry_max: Retries allowed: 0 for a half-open probe (DEC-226).
        retries: Retries made so far.
        last: The last error, for the ``deadline`` message.
    """

    def __init__(self, key: str, retryable: frozenset[str], breaker: bool) -> None:
        """Asks the key's breaker for permission and sets the retries allowed.

        Args:
            key: What is called.
            retryable: Classes retried.
            breaker: Whether the key has a breaker.

        Raises:
            StructuredError: With class ``circuit_open`` while the breaker
                is open.
        """
        self.key = key
        self.context = current_resilience()
        self.breaker = self.context.breaker(key) if breaker else None
        probe = self.breaker.before_call() if self.breaker else False
        self.retryable = retryable
        self.retry_max = 0 if probe else self.context.settings.retry_max
        self.retries = 0
        self.last = "the run was already out of time"

    def check_time(self) -> None:
        """Raises when no attempt may start because the run is out of time.

        Raises:
            StructuredError: With class ``deadline``.
        """
        if self.context.out_of_time():
            raise StructuredError("deadline", self.key, f"out of time; last error {self.last}", self.retries)

    def failed(self, error: Exception) -> float:
        """Returns the wait before the next attempt, or raises when there is none.

        Call it inside the ``except`` block, so the error is chained.

        Args:
            error: What the attempt raised.

        Returns:
            Seconds to wait: the ``Retry-After`` hint capped by
            ``RETRY_MAX_DELAY`` (DEC-234) or the computed backoff (DEC-221).

        Raises:
            StructuredError: When the class is not retried or the retries
                are spent (the breaker learns of it), or with class
                ``deadline`` when the wait does not fit before the deadline.
        """
        error_class, self.last = classify_error(error), _describe(error)
        if error_class not in self.retryable or self.retries == self.retry_max:
            if self.breaker is not None:
                self.breaker.record_failure(error_class, self.last)
            raise StructuredError(error_class, self.key, self.last, self.retries) from error
        self.retries += 1
        hinted = _retry_after(error)
        settings = self.context.settings
        wait = min(hinted, settings.retry_max_delay) if hinted is not None else self.context.backoff(self.retries)
        if self.context.out_of_time(after=wait):
            raise StructuredError(
                "deadline", self.key, f"no time to retry; last error {self.last}", self.retries - 1
            ) from error
        logger.warning(
            "%s: retry %d of %d (attempt %d of %d) after %s %s; waiting %.2f s",
            self.key, self.retries, self.retry_max, self.retries + 1, self.retry_max + 1,
            error_class, self.last, wait,
        )
        count_retry()  # DEC-225
        return wait

    def succeeded(self, from_cache: bool = False) -> None:
        """Tells the breaker the call answered, unless the answer came from the cache.

        A cached answer says nothing about the provider: a half-open
        breaker keeps its probe for the next real call, and a closed one
        keeps its failure count (DEC-264).

        Args:
            from_cache: Whether the response cache gave the answer.
        """
        if self.breaker is not None and not from_cache:
            self.breaker.record_success()


def call_resilient(
    key: str, call: Callable[[], T], retryable: frozenset[str] = RETRYABLE, breaker: bool = True
) -> T:
    """Returns the result of one call, retried when its failure may pass (C4.2).

    Failures whose class is in ``retryable`` are retried up to
    ``RETRY_MAX`` times; each retry logs one WARNING and is counted in the
    running node's ``retries`` (DEC-225). Any other class fails at once.
    The key's breaker is asked first: while it is open nothing is called;
    when it is half-open the call is a single attempt without retries
    (DEC-226). The breaker then learns how the call ended.

    Args:
        key: What is called: a model id, ``mcp`` or a tool name; it names
            the call in the log.
        call: The call itself, without arguments.
        retryable: Classes retried; tools pass only ``transient`` (DEC-220).
        breaker: Whether the key has a breaker; local tools have none
            (DEC-243).

    Returns:
        What ``call`` returns.

    Raises:
        StructuredError: When the call fails with a class that is not
            retried, when its retries are spent, with class ``deadline``
            when the next attempt or wait would pass the run's deadline, or
            with class ``circuit_open`` while the key's breaker is open.
    """
    attempts = _Attempts(key, retryable, breaker)
    while True:
        attempts.check_time()
        try:
            with count_hits() as hits:
                result = call()
        except Exception as error:
            attempts.context.sleep(attempts.failed(error))
        else:
            attempts.succeeded(from_cache=hits[0] > 0)  # DEC-264
            return result


async def acall_resilient(
    key: str, call: Callable[[], Awaitable[T]], retryable: frozenset[str] = RETRYABLE, breaker: bool = True
) -> T:
    """Returns the result of one async call, retried like ``call_resilient`` (DEC-244).

    The waits use the context's ``async_sleep``, so the event loop is not
    blocked.

    Args:
        key: What is called, e.g. ``mcp``.
        call: Makes a new awaitable for each attempt.
        retryable: Classes retried.
        breaker: Whether the key has a breaker.

    Returns:
        What the awaited call returns.

    Raises:
        StructuredError: As ``call_resilient``.
    """
    attempts = _Attempts(key, retryable, breaker)
    while True:
        attempts.check_time()
        try:
            result = await call()
        except Exception as error:
            await attempts.context.async_sleep(attempts.failed(error))
        else:
            attempts.succeeded()
            return result


Degradation = Literal["stop_run", "close_task", "skip"]


def degrade(error: BaseException, node: str | None) -> Degradation:
    """Returns what the run does when a node fails for good: the one table of DEC-228.

    Args:
        error: What the node raised; a ``StructuredError`` keeps its class,
            anything else is classified (a bug of ours is ``unknown``).
        node: Graph node: ``pm``, ``coder``, ``reflect`` or ``qa``; None
            (a node outside the team graph) stops the run.

    Returns:
        ``stop_run`` for the PM, for a configuration failure (``permanent_config``)
        of the Coder or the QA, and for an unknown node; ``skip`` for Reflect,
        which is optional; ``close_task`` otherwise, so the run goes on with
        the next task (C4.3, DEC-223).
    """
    if node == "reflect":
        return "skip"
    if node not in ("coder", "qa") or classify_error(error) == "permanent_config":
        return "stop_run"
    return "close_task"


def model_key(model: object) -> str:
    """Returns the breaker key of a chat model: its model id (DEC-245).

    Args:
        model: The chat model of a request.

    Returns:
        ``model_name`` (or ``model``) when the model has one; its class name
        otherwise, as for test fakes without an id.
    """
    for name in ("model_name", "model"):
        value = getattr(model, name, None)
        if isinstance(value, str) and value:
            return value
    return type(model).__name__


def call_model(model: object, call: Callable[[], T]) -> T:
    """Returns the result of one model call: ``call_resilient``, then the cache when the circuit is open.

    While the model's breaker is open, the call is tried once more against
    the response cache alone: a fresh answer is returned with a WARNING; a
    miss raises inside the cache, before any request leaves, and the
    ``circuit_open`` error is raised (C4.3, DEC-223, DEC-261). A model
    without our cache (``CACHE_TTL=0``) is never tried, since its call would
    reach the provider. The breaker learns nothing from this try.

    Args:
        model: The chat model the call uses; its ``cache`` is checked.
        call: The call itself, without arguments.

    Returns:
        What ``call`` returns.

    Raises:
        StructuredError: As ``call_resilient``; with class ``circuit_open``
            when the circuit is open and the cache has no fresh answer.
    """
    key = model_key(model)
    try:
        return call_resilient(key, call)
    except StructuredError as error:
        cache = getattr(model, "cache", None)
        if error.error_class != "circuit_open" or not isinstance(cache, ResponseCache) or cache.ttl == 0:
            raise
        try:
            with cache_only():
                result = call()
        except CacheMiss:
            raise error from None
        logger.warning("%s: circuit open; answered from the response cache", key)
        return result


@wrap_model_call
def resilient_model_call(request: ModelRequest, handler: Callable[[ModelRequest], T]) -> T:
    """Runs one model call of a ``create_agent`` through ``call_model`` (DEC-233, DEC-261).

    Only the model call is repeated, never the agent loop, and the call
    limit counts answered calls only (AC-4.2-17). With the circuit open, a
    fresh cached answer is returned.

    Args:
        request: The model request.
        handler: Runs the request against the model.

    Returns:
        The model's response.

    Raises:
        StructuredError: When the call fails for good.
    """
    return call_model(request.model, lambda: handler(request))
