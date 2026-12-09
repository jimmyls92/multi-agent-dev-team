"""Trace of a run: metadata of each node's span and the root's id (DEC-207, DEC-208, DEC-213).

LangGraph already makes one trace per run with one span per node. Nothing
here wraps the nodes: the node guard adds the metadata to the span of the
node it runs, just before the span closes, and ``run()`` gives the root the
run's id. LangSmith is switched on only by the environment
(``LANGSMITH_TRACING``, ``LANGSMITH_API_KEY``, ``LANGSMITH_PROJECT``,
``LANGSMITH_ENDPOINT``).

Typical usage example:

    meta = make_span_metadata("qa", "qa", 1200, 0, 850.0)
    set_node_metadata(meta.model_dump(exclude_none=True))
"""

import logging
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from langchain_core.runnables.config import var_child_runnable_config
from langchain_core.tracers.base import BaseTracer
from pydantic import BaseModel

from orchestration.usage import count_tool

logger = logging.getLogger(__name__)


class SpanMetadata(BaseModel):
    """The metadata of one agent span (C4.1, DEC-213).

    Attributes:
        agent_name: ``pm``, ``coder`` or ``qa``; ``reflect`` counts as ``coder``.
        node: Graph node the span belongs to.
        token_count: Prompt plus completion tokens of the node's calls.
        tool_calls: Tool calls the node made.
        duration_ms: Time the node took, in milliseconds.
        retries: Retries of its LLM, tool and MCP calls; 0 when none
            (DEC-225).
        response_cache_hits: Its model calls answered by our response
            cache; 0 when none. Not the provider's KV cache (DEC-262).
        task_id: Task the node worked on; None for the PM.
        review_n: The k-th pass or review of the task; None for the PM.
        tool_calls_by_name: Tool calls by name; None when there were none.
        tool_errors: Tool calls that returned an error; None when none did.
        task_status: ``done`` or ``failed`` on the QA span that closes a task.
        closed_reason: Why a task closed ``failed``, on that same span or on
            the span of a node whose failure closed it.
        verification: How the task's code was checked, on the QA span that
            closes a task (DEC-232).
        error_class: Class of the node's failure; None when it did not fail.
        degradation: What the run did about it: ``stop_run``,
            ``close_task``, ``skip`` or ``to_review`` (the Coder's files
            went to the QA) (DEC-228, DEC-253).
    """
    agent_name: str
    node: str
    token_count: int
    tool_calls: int
    duration_ms: float
    retries: int = 0
    response_cache_hits: int = 0
    task_id: str | None = None
    review_n: int | None = None
    tool_calls_by_name: dict[str, int] | None = None
    tool_errors: int | None = None
    task_status: str | None = None
    closed_reason: str | None = None
    verification: str | None = None
    error_class: str | None = None
    degradation: str | None = None


def new_run_id() -> str:
    """Returns a new run id, a UUID4 string.

    Returns:
        The id; it is also the id of the run's root trace.
    """
    return str(uuid.uuid4())


def tracing_status(env: Mapping[str, str]) -> str:
    """Returns why LangSmith tracing cannot work in this run, or an empty string when it can.

    Args:
        env: Environment variables.

    Returns:
        ``LANGSMITH_TRACING is not true``, ``LANGSMITH_API_KEY is not set``
        or an empty string.
    """
    if env.get("LANGSMITH_TRACING", "").lower() != "true":
        return "LANGSMITH_TRACING is not true"
    if not env.get("LANGSMITH_API_KEY"):
        return "LANGSMITH_API_KEY is not set"
    return ""


def make_span_metadata(
    agent_name: str, node: str, token_count: int, tool_calls: int, duration_ms: float, **extra: Any
) -> SpanMetadata:
    """Returns the metadata of one agent span.

    Args:
        agent_name: ``pm``, ``coder`` or ``qa``.
        node: Graph node.
        token_count: Prompt plus completion tokens.
        tool_calls: Tool calls made.
        duration_ms: Duration in milliseconds.
        **extra: Optional fields: ``retries``, ``task_id``, ``review_n``,
            ``tool_calls_by_name``, ``tool_errors``, ``task_status``,
            ``closed_reason``, ``error_class``, ``degradation``.

    Returns:
        The validated metadata.
    """
    return SpanMetadata(
        agent_name=agent_name, node=node, token_count=token_count,
        tool_calls=tool_calls, duration_ms=duration_ms, **extra,
    )


def set_node_metadata(metadata: dict[str, Any]) -> None:
    """Adds metadata to the span of the graph node that is running.

    The span of a node is made when the node starts, and its token count and
    duration are known only when it ends, so the node guard calls this from
    inside the node. Any tracer of the run (LangSmith's or a test's) sends
    the span with the metadata when it closes. If the run has no tracer, or
    the tracer cannot be found, nothing happens: telemetry never breaks a
    run (DEC-211).

    Args:
        metadata: Keys and values to add.
    """
    try:
        config = var_child_runnable_config.get()
        manager = (config or {}).get("callbacks")
        parent = getattr(manager, "parent_run_id", None)
        for handler in getattr(manager, "handlers", []):
            if isinstance(handler, BaseTracer) and (run := handler.run_map.get(str(parent))) is not None:
                run.extra.setdefault("metadata", {}).update(metadata)
    except Exception as exc:
        logger.warning("Span metadata not set: %s: %s", type(exc).__name__, exc)


@dataclass
class ToolCall:
    """What a traced tool call returned, filled in by the code that makes it.

    Attributes:
        output: The call's result, shown as the span's output.
        error: Whether the call failed: an invalid argument, a timeout or a
            failed read; not a pytest run that finished with failing tests.
    """
    output: Any = ""
    error: bool = False


@contextmanager
def traced_tool(name: str, args: dict[str, Any]) -> Iterator[ToolCall]:
    """Records one tool call as a span of the running node and counts it (DEC-217).

    Used for the QA's tools (MCP reads and pytest), which are not LangChain
    tools. The span is opened with the run's callback manager, so it hangs
    from the node's span for any tracer, also from the QA's thread and event
    loop. With no tracer the call is only counted, and a failure of the
    tracing itself never reaches the caller (DEC-211).

    Args:
        name: Tool name, e.g. ``read_file``.
        args: The call's arguments, shown as the span's input.

    Yields:
        The call's result holder: set ``output`` and, if it failed, ``error``.

    Raises:
        Exception: Whatever the body raises; the span ends as an error and
            the call is counted as one.
    """
    call = ToolCall()
    span = _open_tool_span(name, args)
    try:
        yield call
    except BaseException as exc:
        _close_tool_span(span, error=exc)
        count_tool(name, error=True)
        raise
    _close_tool_span(span, output=call.output)
    count_tool(name, error=call.error)


def _open_tool_span(name: str, args: dict[str, Any]) -> Any:
    """Opens a tool span under the running node; None when it cannot.

    Args:
        name: Tool name.
        args: The call's arguments.

    Returns:
        The callback run manager of the span, or None.
    """
    try:
        manager = (var_child_runnable_config.get() or {}).get("callbacks")
        if manager is None:
            return None
        return manager.on_tool_start({"name": name}, str(args), name=name, inputs=args)
    except Exception as exc:
        logger.warning("Tool span not opened: %s: %s", type(exc).__name__, exc)
        return None


def _close_tool_span(span: Any, output: Any = None, error: BaseException | None = None) -> None:
    """Closes a tool span with its output or its error; does nothing without a span.

    Args:
        span: What ``_open_tool_span`` returned.
        output: The call's result.
        error: The exception that ended the call.
    """
    if span is None:
        return
    try:
        if error is not None:
            span.on_tool_error(error)
        else:
            span.on_tool_end(output)
    except Exception as exc:
        logger.warning("Tool span not closed: %s: %s", type(exc).__name__, exc)
