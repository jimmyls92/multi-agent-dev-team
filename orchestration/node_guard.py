"""Shared guard that keeps every graph node from raising (DEC-202).

A node that raises would stop the LangGraph run with a traceback. Every
node of the team graph (PM, Coder, reflect, QA) is wrapped in
``guard_node``, which asks ``degrade`` what the failure means (DEC-228):
``stop_run`` closes the task as failed and returns ``error``, which every
router reads to end the run; ``close_task`` closes only the task, so the
run goes on with the next one (C4.3); ``skip`` lets the node's own fallback
build the update (Reflect sends the Coder's version, DEC-247); a node may
also hand over the work it did before closing its task (the Coder's files go
to the QA, DEC-253). A failed call
(``StructuredError``) is logged without a traceback; anything else is one of
our bugs and keeps its traceback.

Typical usage example:

    def make_qa_node(review=None):
        def qa_node(state, runtime): ...
        return guard_node("QA", qa_node)
"""

import functools
import logging
import time
from collections.abc import Callable

from orchestration.error_handling import StructuredError, classify_error, degrade
from orchestration.state import ProjectState, TaskState
from orchestration.telemetry import current_telemetry
from orchestration.tracing import make_span_metadata, set_node_metadata
from orchestration.usage import AGENT_OF_NODE, NodeStats, current_stats, current_task_id

logger = logging.getLogger(__name__)

TaskOf = Callable[[ProjectState], TaskState | None]
OnSkip = Callable[..., dict]


def task_in_progress(state: ProjectState) -> TaskState | None:
    """Returns the first task in progress, or None.

    Args:
        state: Current state.

    Returns:
        The task the Coder-QA loop is working on, if any.
    """
    return next((task for task in state.tasks if task.status == "in_progress"), None)


def _span_metadata(
    graph_node: str, task: TaskState | None, stats: NodeStats, started: float, update: dict,
    failure: dict | None = None,
) -> dict:
    """Returns the metadata of the span of one node execution (DEC-213).

    Args:
        graph_node: Graph node (``pm``, ``coder``, ``reflect`` or ``qa``).
        task: The task the node worked on, as it was when the node started.
        stats: What the execution used.
        started: ``time.monotonic()`` when it started.
        update: The update the node returns.
        failure: ``error_class``, ``degradation`` and ``closed_reason`` of a
            node that failed; None when it did not (DEC-228).

    Returns:
        The metadata; optional fields are left out when empty. A QA that
        closes the task also says how it ended.
    """
    # DEC-225, DEC-262: always present, 0 included
    extra: dict = {"retries": stats.retries, "response_cache_hits": stats.response_cache_hits}
    if task is not None:
        extra.update(task_id=task.task_id, review_n=task.reviews + 1)
    if stats.tools:
        extra["tool_calls_by_name"] = dict(stats.tools)
    if stats.tool_errors:
        extra["tool_errors"] = stats.tool_errors
    if graph_node == "qa" and task is not None:
        closed = next((t for t in update.get("tasks", []) if t.task_id == task.task_id), None)
        if closed is not None and closed.status in ("done", "failed"):
            extra["task_status"] = closed.status
            extra["verification"] = closed.verification  # DEC-232
            if closed.status == "failed":
                extra["closed_reason"] = closed.closed_reason
    if failure:
        extra.update({k: v for k, v in failure.items() if v})
    meta = make_span_metadata(
        AGENT_OF_NODE[graph_node], graph_node, stats.tokens, sum(stats.tools.values()),
        max((time.monotonic() - started) * 1000, 0.001), **extra,
    )
    return meta.model_dump(exclude_none=True)


def _log_node(metadata: dict, status: str, started: float, state: ProjectState, update: dict) -> None:
    """Writes the node's log line and, for each task the node closed, its ``task_closed`` line (DEC-213).

    Args:
        metadata: The span's metadata.
        status: ``ok`` or ``error``.
        started: ``time.monotonic()`` when the node started.
        state: The state the node started from.
        update: The update the node returns.
    """
    telemetry = current_telemetry.get()
    if telemetry is None:
        return
    telemetry.record_node(metadata, status, started)
    before = {task.task_id: task.status for task in state.tasks}
    for task in update.get("tasks", []):
        if task.status in ("done", "failed") and before.get(task.task_id) != task.status:
            telemetry.task_closed(task)


def _failure_update(
    name: str, exc: Exception, action: str, state: ProjectState, task: TaskState | None, node: str | None
) -> tuple[dict, dict]:
    """Returns the update of a node that failed, and its failure for the span (DEC-228).

    Args:
        name: Name of the node in the log.
        exc: What the node raised.
        action: ``stop_run`` or ``close_task``; without a task the run stops.
        state: The state the node started from.
        task: The task the node worked on, if any.
        node: The node's name in the graph.

    Returns:
        The update (``progress``, the task closed ``failed`` with its
        ``closed_reason`` and ``error_class``, and ``error`` for
        ``stop_run``) and the failure's fields for the span.
    """
    error = f"{type(exc).__name__}: {exc}"
    error_class = classify_error(exc)
    if task is None:
        action = "stop_run"
    # A failed call is expected and already logged; any other exception is our bug.
    log = logger.error if isinstance(exc, StructuredError) else logger.exception
    log("%s failed (%s): %s", name, action, error)
    reason = f"{name} error: {error}"
    # DEC-250: a QA that failed could not check the code; elsewhere the last verdict stays.
    verification = {"verification": "unverified"} if node == "qa" else {}
    update: dict = {"progress": [f"{name}: failed ({action}) — {error}"]}
    if action == "stop_run":
        update["error"] = error
    if task is not None:
        update["tasks"] = [
            t.model_copy(update={"status": "failed", "closed_reason": reason, "error_class": error_class,
                                 **verification})
            if t.task_id == task.task_id else t
            for t in state.tasks
        ]
    failure = {"error_class": error_class, "degradation": action, "closed_reason": reason if task else ""}
    return update, failure


def guard_node(
    name: str, node: Callable[..., dict], task_of: TaskOf = task_in_progress, graph_node: str | None = None,
    on_skip: OnSkip | None = None, on_close: OnSkip | None = None,
) -> Callable[..., dict]:
    """Returns the node wrapped so that an exception never leaves it (DEC-202, DEC-228).

    The wrapper keeps the node's signature (``functools.wraps``), so
    LangGraph still injects ``runtime`` into nodes that take it. It also
    tells the usage callback which task each LLM call belongs to and adds
    the node's metadata to its span when it ends (DEC-213).

    Args:
        name: Name shown in the log and the progress note, e.g. ``"QA"``.
        node: The node function; takes the state and, optionally, the
            runtime.
        task_of: Returns the task the node works on in a given state; it
            is marked ``failed`` when the node raises. Defaults to the task
            in progress.
        graph_node: The node's name in the graph; None adds no span
            metadata, and a failure stops the run.
        on_skip: Builds the update when ``degrade`` says ``skip``; called
            with the state, the exception and the node's other arguments.
            Without it, or if it raises, the run stops (DEC-247).
        on_close: Called like ``on_skip`` when ``degrade`` says
            ``close_task``; returns the update that hands the node's work
            over for review, or None to close the task (DEC-253). If it
            raises, the task is closed.

    Returns:
        The guarded node. It returns the node's update unchanged, or, when
        the node raises, what ``degrade`` decides: the update of
        ``on_skip`` or ``on_close``, or one with ``progress``, the task
        closed ``failed`` and, for ``stop_run``, ``error``.
    """

    @functools.wraps(node)
    def guarded(state: ProjectState, *args, **kwargs) -> dict:
        """Runs the node and turns any exception into the update ``degrade`` decides.

        Args:
            state: Current state.
            *args: Other positional arguments of the node (the runtime).
            **kwargs: Other keyword arguments of the node (the runtime).

        Returns:
            The node's update, or the update of its failure.
        """
        task = task_of(state)
        stats, started = NodeStats(), time.monotonic()
        # DEC-213: the usage callback reads the task and the stats of each call from here.
        task_token = current_task_id.set(task.task_id if task else None)
        stats_token = current_stats.set(stats)
        try:
            status, failure = "ok", None
            try:
                update = node(state, *args, **kwargs)
            except Exception as exc:  # DEC-202: no node raises out of the graph
                status = "error"
                action = degrade(exc, graph_node)  # DEC-228
                update = None
                if action == "skip" and on_skip is not None:
                    try:
                        update = on_skip(state, exc, *args, **kwargs)
                        logger.warning("%s skipped: %s: %s", name, type(exc).__name__, exc)
                        failure = {"error_class": classify_error(exc), "degradation": "skip"}
                    except Exception as skip_exc:
                        logger.exception("%s: skipping failed too: %s", name, skip_exc)
                        action = "stop_run"
                elif action == "close_task" and on_close is not None:
                    try:  # DEC-253: work already done goes to the QA instead of being lost
                        update = on_close(state, exc, *args, **kwargs)
                    except Exception as close_exc:
                        logger.exception("%s: handing over the work failed: %s", name, close_exc)
                    if update is not None:
                        logger.warning("%s failed; its work goes to review: %s: %s", name, type(exc).__name__, exc)
                        failure = {"error_class": classify_error(exc), "degradation": "to_review"}
                if update is None:
                    update, failure = _failure_update(name, exc, "close_task" if action == "close_task" else "stop_run",
                                                      state, task, graph_node)
            if graph_node is not None:
                try:  # DEC-211: telemetry never changes the result of a node
                    metadata = _span_metadata(graph_node, task, stats, started, update, failure)
                    set_node_metadata(metadata)
                    _log_node(metadata, status, started, state, update)
                except Exception as exc:
                    logger.warning("Telemetry of %s failed and was skipped: %s: %s", name, type(exc).__name__, exc)
            return update
        finally:
            current_task_id.reset(task_token)
            current_stats.reset(stats_token)

    return guarded
