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
from collections.abc import MutableMapping
from typing import Any

from langchain_core.runnables.config import var_child_runnable_config
from langchain_core.tracers.base import BaseTracer
from pydantic import BaseModel

logger = logging.getLogger(__name__)

DEFAULT_PROJECT = "multi-agent-dev-team"


class SpanMetadata(BaseModel):
    """The metadata of one agent span (C4.1, DEC-213).

    Attributes:
        agent_name: ``pm``, ``coder`` or ``qa``; ``reflect`` counts as ``coder``.
        node: Graph node the span belongs to.
        token_count: Prompt plus completion tokens of the node's calls.
        tool_calls: Tool calls the node made.
        duration_ms: Time the node took, in milliseconds.
        task_id: Task the node worked on; None for the PM.
        review_n: The k-th pass or review of the task; None for the PM.
        tool_calls_by_name: Tool calls by name; None when there were none.
        tool_errors: Tool calls that returned an error; None when none did.
        task_status: ``done`` or ``failed`` on the QA span that closes a task.
        closed_reason: Why a task closed ``failed``, on that same span.
    """
    agent_name: str
    node: str
    token_count: int
    tool_calls: int
    duration_ms: float
    task_id: str | None = None
    review_n: int | None = None
    tool_calls_by_name: dict[str, int] | None = None
    tool_errors: int | None = None
    task_status: str | None = None
    closed_reason: str | None = None


def new_run_id() -> str:
    """Returns a new run id, a UUID4 string.

    Returns:
        The id; it is also the id of the run's root trace.
    """
    return str(uuid.uuid4())


def configure_tracing(env: MutableMapping[str, str]) -> bool:
    """Returns whether LangSmith tracing is on, naming a default project if needed.

    Args:
        env: Environment variables; ``LANGSMITH_PROJECT`` is set to the
            default project when tracing is on and it is not.

    Returns:
        True when ``LANGSMITH_TRACING`` is ``true``.
    """
    on = env.get("LANGSMITH_TRACING", "").lower() == "true"
    if on:
        env.setdefault("LANGSMITH_PROJECT", DEFAULT_PROJECT)
    return on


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
        **extra: Optional fields: ``task_id``, ``review_n``,
            ``tool_calls_by_name``, ``tool_errors``, ``task_status``,
            ``closed_reason``.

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
