"""LangGraph graph of the agent team (C2.3, DEC-094, DEC-197).

The team graph runs the PM and then the Coder-QA loop over the PM's tasks::

    START → pm →(route_after_pm)→ coder → reflect → qa →(route_after_qa)→ coder | END

The PM never raises; on failure, or without tasks, the run ends without
calling the Coder (DEC-087, DEC-110). The Coder runs one pass of the
current task, ``reflect`` evaluates it and sends the best version to the
QA in a ``review_request``, and the QA answers by A2A; its verdict closes
the task or sends it back to the Coder, until the review limit
(DEC-163, DEC-177, DEC-178). Each run gets its own memory window and
settings through the run context (DEC-104, DEC-197), starts with an empty
workspace (DEC-114), a time limit checked by every router of the team
graph (``out_of_time``, DEC-168) and a step limit that ends a runaway loop
with the state kept (DEC-115, DEC-180).

The Coder also has its own graph, ``START → coder ⟲ → END``, run from a
state that already has tasks; there the Coder closes each task itself
(Lab 2.2, DEC-100, DEC-101).

Typical usage example:

    state = run("Build a REST API with GET /health")
    print(state.outcome, state.tasks)
    final = build_coder_graph().invoke(state, context=CoderRunContext())

Attributes:
    PM_NODE: Name of the PM node in the graph.
    CODER_NODE: Name of the Coder node in the graph.
    REFLECT_NODE: Name of the self-reflection node.
    QA_NODE: Name of the QA node.
    OUT_OF_TIME_NODE: Name of the node that closes the open tasks once
        ``RUN_TIMEOUT`` is spent (DEC-168, DEC-180).
"""

import logging
import os
import time
from datetime import datetime, timedelta

from langchain_core.language_models import BaseChatModel
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

import orchestration.workspace as workspace
import tools.handlers
from agents.coder_agent import CoderRunContext, make_coder_node
from agents.coder_reflection import make_reflect_node
from agents.pm_agent import MAX_TASKS, make_pm_node
from agents.qa_agent import Review, make_qa_node
from orchestration import breaker_memory
from orchestration.error_handling import RunResilience
from orchestration.settings import RunSettings, cache_note, load_cache_settings, load_run_settings, timeout_warning
from orchestration.state import ProjectState
from orchestration.telemetry import RunTelemetry, current_telemetry
from orchestration.usage import AGENT_OF_NODE

PM_NODE = "pm"
CODER_NODE = "coder"
REFLECT_NODE = "reflect"
QA_NODE = "qa"
OUT_OF_TIME_NODE = "out_of_time"
OUT_OF_TIME_REASON = "out of time"

logger = logging.getLogger(__name__)


def _out_of_time(state: ProjectState) -> bool:
    """Returns whether the run's deadline has passed (DEC-168, DEC-198).

    Args:
        state: Current state.

    Returns:
        True when the state has a deadline and the monotonic clock is past
        it.
    """
    return state.deadline is not None and time.monotonic() >= state.deadline


def route_after_pm(state: ProjectState) -> str:
    """Returns the node that follows the PM: the Coder, ``out_of_time`` or END (DEC-110).

    Args:
        state: State after the PM's step.

    Returns:
        ``END`` on error or without tasks; ``OUT_OF_TIME_NODE`` once the
        deadline has passed; ``CODER_NODE`` otherwise.
    """
    if state.error or not state.tasks:
        return END
    return OUT_OF_TIME_NODE if _out_of_time(state) else CODER_NODE


def route_after_coder(state: ProjectState) -> str:
    """Returns the node that follows the Coder: itself again, or END (DEC-103).

    Args:
        state: State after the Coder's step.

    Returns:
        ``CODER_NODE`` while a task is pending and ``error`` is empty;
        ``END`` otherwise.
    """
    if not state.error and any(task.status == "pending" for task in state.tasks):
        return CODER_NODE
    return END


def route_after_pass(state: ProjectState) -> str:
    """Returns the node after a Coder pass in the team graph: reflect, the QA, the next task or END.

    Args:
        state: State after the Coder's step.

    Returns:
        ``END`` on error; ``OUT_OF_TIME_NODE`` once the deadline has
        passed; ``REFLECT_NODE`` while a task is in progress, or
        ``QA_NODE`` when its pass failed after writing files and has no
        result to reflect on (DEC-231, DEC-253); when the Coder closed its
        task, Reflect and the QA are skipped (DEC-228): ``CODER_NODE`` while
        a task is pending, ``END`` otherwise.
    """
    if state.error:
        return END
    if _out_of_time(state):
        return OUT_OF_TIME_NODE
    current = next((task for task in state.tasks if task.status == "in_progress"), None)
    if current is not None:
        return REFLECT_NODE if current.result is not None else QA_NODE
    return CODER_NODE if any(task.status == "pending" for task in state.tasks) else END


def route_after_reflect(state: ProjectState) -> str:
    """Returns the node after reflect: the QA, or END on error.

    Args:
        state: State after the reflect step.

    Returns:
        ``END`` on error; ``OUT_OF_TIME_NODE`` once the deadline has
        passed; ``QA_NODE`` otherwise.
    """
    if state.error:
        return END
    return OUT_OF_TIME_NODE if _out_of_time(state) else QA_NODE


def route_after_qa(state: ProjectState) -> str:
    """Returns the node after the QA's verdict: the Coder again, or END (DEC-163, DEC-178).

    The QA has already set the task's status; this only reads it.

    Args:
        state: State after the QA's step.

    Returns:
        ``END`` on error or when no task is open; ``OUT_OF_TIME_NODE`` once
        the deadline has passed; ``CODER_NODE`` while a task is in progress
        (sent back) or pending.
    """
    open_tasks = any(task.status in ("in_progress", "pending") for task in state.tasks)
    if state.error or not open_tasks:
        return END
    return OUT_OF_TIME_NODE if _out_of_time(state) else CODER_NODE


def out_of_time(state: ProjectState) -> dict:
    """Closes every open task as ``failed`` "out of time" and ends the run (DEC-168, DEC-198).

    Done tasks, the code and the last result and report of the task in
    progress are kept.

    Args:
        state: State once the deadline has passed.

    Returns:
        Update with ``tasks`` and ``progress``.
    """
    closed = [task.task_id for task in state.tasks if task.status in ("pending", "in_progress")]
    tasks = [
        task.model_copy(update={"status": "failed", "closed_reason": OUT_OF_TIME_REASON})
        if task.task_id in closed else task
        for task in state.tasks
    ]
    note = (f"Run out of time (time limit ended at {state.deadline_at}): "
            f"{', '.join(closed)} closed as failed.")
    logger.warning(note)
    telemetry = current_telemetry.get()
    if telemetry is not None:  # DEC-218: this node is not guarded, so it logs the closings itself
        for task in tasks:
            if task.task_id in closed:
                telemetry.task_closed(task)
    return {"tasks": tasks, "progress": [note]}


def step_limit(settings: RunSettings) -> int:
    """Returns the most graph steps a run may take (DEC-180).

    Args:
        settings: The run's loop settings.

    Returns:
        The PM, then coder, reflect and qa for each review of each task,
        plus a margin.
    """
    return 1 + MAX_TASKS * settings.qa_max_iterations * 3 + 3


def _agent(node: str) -> dict[str, str]:
    """Returns the metadata a node gives every run inside it: its agent (DEC-263).

    LangGraph passes the metadata of ``add_node`` to the node's runs, LLM
    calls included, so Monitoring can group them by ``agent_name``.

    Args:
        node: Graph node name.

    Returns:
        ``{"agent_name": ...}``; ``reflect`` belongs to the Coder.
    """
    return {"agent_name": AGENT_OF_NODE[node]}


def _add_coder(builder: StateGraph, model: BaseChatModel | None) -> None:
    """Adds the Coder node and its self-loop to a graph under construction.

    Args:
        builder: The graph being built; its context schema must be
            ``CoderRunContext``.
        model: Chat model for the Coder; None uses the configured one.
    """
    builder.add_node(CODER_NODE, make_coder_node(model), metadata=_agent(CODER_NODE))
    builder.add_conditional_edges(CODER_NODE, route_after_coder, [CODER_NODE, END])


def build_coder_graph(coder_model: BaseChatModel | None = None) -> CompiledStateGraph:
    """Returns the compiled Coder graph, run from a state that has tasks.

    Invoke it with ``context=CoderRunContext()`` so the run has its own
    memory window (DEC-104).

    Args:
        coder_model: Chat model for the Coder; None uses the configured one
            (``LLM_MODEL``).

    Returns:
        The compiled graph ``START → coder ⟲ → END``.
    """
    builder = StateGraph(ProjectState, context_schema=CoderRunContext)
    _add_coder(builder, coder_model)
    builder.add_edge(START, CODER_NODE)
    return builder.compile()


def build_graph(
    pm_model: BaseChatModel | None = None,
    coder_model: BaseChatModel | None = None,
    qa_review: Review | None = None,
) -> CompiledStateGraph:
    """Returns the compiled team graph: the PM, then the Coder-QA loop over its tasks.

    Invoke it with ``context=CoderRunContext()`` so the run has its own
    memory window and settings (DEC-104, DEC-197).

    Args:
        pm_model: Chat model for the PM; None uses the configured one
            (``PM_MODEL``).
        coder_model: Chat model for the Coder and its self-evaluation; None
            uses the configured one (``LLM_MODEL``).
        qa_review: Does the QA's work for one task; None uses ``run_qa``
            (DEC-197).

    Returns:
        The compiled graph ``START → pm → coder → reflect → qa ⟲ → END``,
        with ``out_of_time → END`` reachable from every router.
    """
    builder = StateGraph(ProjectState, context_schema=CoderRunContext)
    builder.add_node(PM_NODE, make_pm_node(pm_model), metadata=_agent(PM_NODE))
    builder.add_node(CODER_NODE, make_coder_node(coder_model, close_tasks=False), metadata=_agent(CODER_NODE))
    builder.add_node(REFLECT_NODE, make_reflect_node(coder_model), metadata=_agent(REFLECT_NODE))
    builder.add_node(QA_NODE, make_qa_node(qa_review), metadata=_agent(QA_NODE))
    builder.add_node(OUT_OF_TIME_NODE, out_of_time)
    builder.add_edge(START, PM_NODE)
    builder.add_conditional_edges(PM_NODE, route_after_pm, [CODER_NODE, OUT_OF_TIME_NODE, END])
    builder.add_conditional_edges(CODER_NODE, route_after_pass,
                                  [REFLECT_NODE, QA_NODE, CODER_NODE, OUT_OF_TIME_NODE, END])
    builder.add_conditional_edges(REFLECT_NODE, route_after_reflect, [QA_NODE, OUT_OF_TIME_NODE, END])
    builder.add_conditional_edges(QA_NODE, route_after_qa, [CODER_NODE, OUT_OF_TIME_NODE, END])
    builder.add_edge(OUT_OF_TIME_NODE, END)
    return builder.compile()


def _failed(state: ProjectState, error: str) -> ProjectState:
    """Returns the state with an error set and noted in the progress log.

    Args:
        state: The state to end the run with.
        error: The failure message.

    Returns:
        A copy of the state with ``error`` and one more progress note.
    """
    logger.error(error)
    return state.model_copy(update={"error": error, "progress": [*state.progress, error]})


def run(
    requirement: str,
    pm_model: BaseChatModel | None = None,
    coder_model: BaseChatModel | None = None,
    qa_review: Review | None = None,
    telemetry: RunTelemetry | None = None,
) -> ProjectState:
    """Returns the final state of one run of the team graph for a requirement.

    Never raises once the requirement is valid: invalid loop settings, a
    workspace that cannot be archived and a run that hits the step limit
    end with ``error`` set; a run out of time ends normally through
    ``out_of_time``. The loop settings are read once, here, for the whole
    run, and the deadline is set from ``RUN_TIMEOUT`` (DEC-180, DEC-197,
    DEC-198). Each progress note is logged at INFO
    when the step that wrote it ends (DEC-120). Whatever the way it ends,
    the run writes its cost report (DEC-218).

    Args:
        requirement: The user's requirement.
        pm_model: Chat model for the PM; None uses the configured one.
        coder_model: Chat model for the Coder; None uses the configured one.
        qa_review: Does the QA's work for one task; None uses ``run_qa``.
        telemetry: The run's telemetry; None creates it from the
            environment (DEC-219). Tests pass their own to read it.

    Returns:
        The final state, validated as ``ProjectState`` (the graph yields
        dicts).

    Raises:
        ValidationError: If the requirement is empty.
    """
    telemetry = telemetry or RunTelemetry.start(os.environ)  # DEC-212, DEC-219
    with telemetry.activate():
        state = _run(requirement, pm_model, coder_model, qa_review, telemetry)
    state = state.model_copy(update={"run_files": telemetry.run_files()})  # DEC-251
    telemetry.close(state)  # DEC-218: every way of ending leaves its report
    return state


def _run(
    requirement: str,
    pm_model: BaseChatModel | None,
    coder_model: BaseChatModel | None,
    qa_review: Review | None,
    telemetry: RunTelemetry,
) -> ProjectState:
    """Returns the final state of a run; ``run`` closes the telemetry after it.

    Args:
        requirement: The user's requirement.
        pm_model: Chat model for the PM; None uses the configured one.
        coder_model: Chat model for the Coder; None uses the configured one.
        qa_review: Does the QA's work for one task; None uses ``run_qa``.
        telemetry: The run's telemetry.

    Returns:
        The final state.

    Raises:
        ValidationError: If the requirement is empty.
    """
    state = ProjectState(requirement=requirement)
    try:
        settings = load_run_settings(os.environ)
        cache = load_cache_settings(os.environ)  # DEC-272: a bad CACHE_TTL stops the start
    except ValueError as exc:
        return _failed(state, f"Settings: {exc}")
    if warning := timeout_warning(settings):  # DEC-236
        logger.warning(warning)
    if telemetry.rates_error:  # DEC-212: no model is invoked with invalid rates
        return _failed(state, f"Rates: {telemetry.rates_error}")
    try:
        # DEC-114: read at call time, so the configured (or test) folders apply.
        archive = workspace.archive_workspace(tools.handlers.CODER_WORKSPACE_DIR, workspace.REPO_ROOT)
    except (ValueError, OSError) as exc:
        return _failed(state, f"Workspace: cannot archive the previous files — {exc}")
    if archive is not None:
        state = state.model_copy(
            update={"progress": [f"Workspace: previous files moved to {archive}."]}
        )
    # DEC-198: the routers check the monotonic deadline; deadline_at is for people.
    deadline_at = (datetime.now().astimezone() + timedelta(seconds=settings.run_timeout)).isoformat(
        timespec="seconds"
    )
    state = state.model_copy(update={
        "deadline": time.monotonic() + settings.run_timeout,
        "deadline_at": deadline_at,
        "progress": [
            *state.progress,
            f"Run: time limit {settings.run_timeout} s, until {deadline_at}.",
            cache_note(cache),  # DEC-272
        ],
    })
    for note in state.progress:
        logger.info(note)
    logged = len(state.progress)
    last = state.model_dump()
    limit = step_limit(settings)
    # DEC-235, DEC-237: one registry of breakers per run; retries see the run's deadline.
    resilience = RunResilience(settings=settings, deadline=state.deadline)
    memory = breaker_memory.memory_path(os.environ)
    suspects = breaker_memory.load_suspects(memory)
    resilience.start_suspect(list(suspects))  # DEC-235, DEC-254
    try:
        with resilience.activate():
            # DEC-115: stream keeps the last state, which invoke would lose on the limit.
            for last in build_graph(pm_model, coder_model, qa_review).stream(
                state,
                context=CoderRunContext(settings=settings),
                config=telemetry.graph_config(limit),
                stream_mode="values",
            ):
                # DEC-120: each step's notes are logged as soon as the step ends.
                for note in last["progress"][logged:]:
                    logger.info(note)
                logged = len(last["progress"])
                # DEC-249: the root closes with the graph; the last step leaves the final result.
                telemetry.annotate_root(ProjectState.model_validate(last))
    except GraphRecursionError:
        return _failed(ProjectState.model_validate(last), f"Run stopped: step limit of {limit} reached.")
    finally:
        breaker_memory.save_open_breakers(memory, resilience, suspects)
    return ProjectState.model_validate(last)
