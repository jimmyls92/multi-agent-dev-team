"""Tests of what the run does when a call fails for good (Lab 4.2, T4).

Covers spec `lab_4_2_resilience` AC-4.2-22 to AC-4.2-26 (DEC-223, DEC-228,
DEC-246..DEC-248): one table decides whether a failure stops the run, closes
its task or skips Reflect; the node guard applies it and records it in the
span and the run log. T5 adds ``verification`` and the
``partially_completed`` result; T6 (AC-4.2-32 to AC-4.2-34, DEC-231,
DEC-252, DEC-253) sends the files of a Coder pass that failed to the QA.
"""

import logging

import openai
import pytest

from langgraph.runtime import Runtime

import agents.coder_reflection
import tools.handlers
from agents.coder_agent import CoderRunContext, make_coder_node
from orchestration.error_handling import StructuredError, degrade
from orchestration.graph import run
from orchestration.run_log import NodeLine, TaskClosedLine, read_log
from orchestration.state import Issue, QAReport
from orchestration.telemetry import RunTelemetry
from tests.coder_helpers import approve_all, clean_evaluation, successful_task, two_task_state
from tests.fakes import ScriptedChatModel, tool_call_reply
from tools.code_executor import run_python
from tools.handlers import dispatch_tool
from tests.resilience_helpers import status_error, transient
from tests.test_integration_loop import _task_draft
from tests.test_pm_agent import REQUIREMENT, _spec_reply, _tasks_reply
from tests.test_tracing import MemoryTracer, meta
from tests.test_usage import RATES

ATTEMPTS = 4
"""Attempts of one call that keeps failing: the first and 3 retries."""

CLASSES = ["transient", "unknown", "circuit_open", "deadline", "permanent_request", "permanent_config"]


def _pm(tasks: int) -> ScriptedChatModel:
    """Returns a PM fake that plans ``tasks`` tasks, the first covering every criterion."""
    return ScriptedChatModel([_spec_reply(), _tasks_reply([_task_draft(k) for k in range(1, tasks + 1)])],
                             model_name="model-a")


def _passes(*tasks: int) -> list:
    """Returns the Coder replies of a first pass that works, for each task number given."""
    replies = []
    for k in tasks:
        replies += successful_task("X = 1\n", f"file_{k}.py") + [clean_evaluation(1)]
    return replies


def _down(error_factory=transient) -> list:
    """Returns the replies of one call that fails every attempt."""
    return [error_factory() for _ in range(ATTEMPTS)]


def _team(coder_script: list, tasks: int = 2, pm=None, review=approve_all):
    """Runs the team with fake models, a tracer and the given QA.

    Args:
        coder_script: Replies of the Coder's model, Reflect's evaluation included.
        tasks: Tasks the PM plans.
        pm: The PM's model; None plans ``tasks`` tasks.
        review: The QA's work for one task.

    Returns:
        The final state, the telemetry, the tracer and the Coder's model.
    """
    telemetry = RunTelemetry(RATES)
    tracer = MemoryTracer()
    telemetry.callbacks.append(tracer)
    coder = ScriptedChatModel(coder_script, model_name="model-a")
    state = run(REQUIREMENT, pm_model=pm or _pm(tasks), coder_model=coder, qa_review=review, telemetry=telemetry)
    return state, telemetry, tracer, coder


def _nodes(tracer, task_id: str) -> list[str]:
    """Returns the nodes that ran for a task, in order."""
    return [meta(span)["node"] for span in tracer.spans() if meta(span).get("task_id") == task_id]


# --- AC-4.2-22 --------------------------------------------------------------


def _expected(node: str, error_class: str) -> str:
    """Returns the degradation DEC-228 sets for a node and a class: the table, once."""
    if node == "pm":
        return "stop_run"
    if node == "reflect":
        return "skip"
    return "stop_run" if error_class == "permanent_config" else "close_task"


@pytest.mark.parametrize("node", ["pm", "coder", "reflect", "qa"])
@pytest.mark.parametrize("error_class", CLASSES)
def test_ac_4_2_22_degrade_table(node, error_class):
    error = StructuredError(error_class, "model-a", "boom", 0)

    assert degrade(error, node) == _expected(node, error_class)


def test_ac_4_2_22_plain_exception_is_classified():
    assert degrade(RuntimeError("bug"), "coder") == "close_task"
    assert degrade(status_error(openai.AuthenticationError, 401), "qa") == "stop_run"


# --- AC-4.2-23 --------------------------------------------------------------


@pytest.mark.timeout(120)
def test_ac_4_2_23_close_task_and_continue(isolated_run):
    state, _, tracer, coder = _team(_down() + _passes(2))

    first, second = state.tasks
    assert first.status == "failed" and first.error_class == "transient"
    assert "transient" in first.closed_reason and "APIConnectionError" in first.closed_reason
    assert _nodes(tracer, "task_1") == ["coder"]
    assert second.status == "done"
    assert state.error == ""
    assert first.verification == "none" and state.outcome == "partially_completed"
    assert not any(name.startswith("file_1") for name in state.code)


# --- AC-4.2-24 --------------------------------------------------------------


@pytest.mark.timeout(120)
def test_ac_4_2_24_open_circuit_no_crash(isolated_run, monkeypatch, caplog):
    monkeypatch.setenv("BREAKER_COOLDOWN", "3600")

    with caplog.at_level(logging.WARNING):
        state, _, _, coder = _team(_down() * 3, tasks=4)

    assert len(coder.calls) == 3 * ATTEMPTS
    assert [t.status for t in state.tasks] == ["failed"] * 4
    assert [t.error_class for t in state.tasks] == ["transient"] * 3 + ["circuit_open"]
    assert state.error == "" and state.outcome == "partially_completed"
    assert any("closed -> open" in m for m in caplog.messages)
    assert not [r for r in caplog.records if r.exc_info and r.name.startswith(("orchestration", "agents"))]


# --- AC-4.2-25 --------------------------------------------------------------


def test_ac_4_2_25_config_failure_stops_pm(isolated_run):
    pm = ScriptedChatModel([status_error(openai.AuthenticationError, 401)], model_name="model-a")

    state, _, _, coder = _team([], pm=pm)

    assert "permanent_config" in state.error
    assert state.tasks == [] and coder.calls == []


@pytest.mark.timeout(120)
def test_ac_4_2_25_config_failure_stops_coder(isolated_run):
    state, _, _, coder = _team(_passes(1) + [status_error(openai.NotFoundError, 404)], tasks=3)

    assert "permanent_config" in state.error
    assert [t.status for t in state.tasks] == ["done", "failed", "pending"]
    assert state.tasks[1].error_class == "permanent_config"
    assert "file_1.py" in state.code


@pytest.mark.timeout(120)
def test_ac_4_2_25_reflect_model_failure_skips(isolated_run):
    script = successful_task("X = 1\n", "file_1.py") + [status_error(openai.AuthenticationError, 401)]

    state, _, tracer, _ = _team(script + _passes(2))

    assert [t.status for t in state.tasks] == ["done", "done"]
    assert state.error == ""
    assert _nodes(tracer, "task_1") == ["coder", "reflect", "qa"]


@pytest.mark.timeout(120)
def test_ac_4_2_25_reflect_crash_skips(isolated_run, monkeypatch):
    def crash(*args, **kwargs):
        """Fails like a workspace that cannot be restored."""
        raise OSError("cannot restore the workspace")

    monkeypatch.setattr(agents.coder_reflection, "reflect_task", crash)
    script = successful_task("X = 1\n", "file_1.py") + successful_task("X = 2\n", "file_2.py")

    state, telemetry, tracer, _ = _team(script)

    assert [t.status for t in state.tasks] == ["done", "done"]
    assert state.error == ""
    reflect = [meta(s) for s in tracer.spans() if meta(s)["node"] == "reflect"]
    assert [m["degradation"] for m in reflect] == ["skip", "skip"]
    assert state.tasks[0].reflection is not None and state.tasks[0].reflection.high is None


# --- QA infrastructure failures (DEC-246) -----------------------------------


@pytest.mark.timeout(120)
@pytest.mark.parametrize("error_class, statuses, stopped", [
    ("transient", ["failed", "done"], False),
    ("permanent_config", ["failed", "pending"], True),
])
def test_ac_4_2_22_qa_failure_reaches_the_guard(isolated_run, error_class, statuses, stopped):
    async def review(task):
        """Fails the first task like a dead MCP server or model; approves the rest."""
        if task.task_id == "task_1":
            raise StructuredError(error_class, "mcp", "server did not answer", 3)
        return await approve_all(task)

    state, _, tracer, _ = _team(_passes(1, 2), review=review)

    assert [t.status for t in state.tasks] == statuses
    assert bool(state.error) is stopped
    assert state.tasks[0].error_class == error_class
    assert _nodes(tracer, "task_1") == ["coder", "reflect", "qa"]


# --- AC-4.2-26 --------------------------------------------------------------


@pytest.mark.timeout(120)
def test_ac_4_2_26_failure_in_telemetry(isolated_run, tmp_path):
    state, telemetry, tracer, _ = _team(_down() + _passes(2))

    [span] = [meta(s) for s in tracer.spans() if meta(s).get("task_id") == "task_1"]
    reason = state.tasks[0].closed_reason
    assert (span["error_class"], span["degradation"], span["retries"]) == ("transient", "close_task", 3)
    assert span["closed_reason"] == reason
    lines = read_log(tmp_path / "run_logs" / f"{telemetry.run_id}.jsonl")
    [line] = [x for x in lines if isinstance(x, NodeLine) and x.task_id == "task_1"]
    assert (line.error_class, line.degradation, line.retries, line.closed_reason) == (
        "transient", "close_task", 3, reason)
    closed = next(x for x in lines if isinstance(x, TaskClosedLine) and x.task_id == "task_1")
    assert (closed.status, closed.error_class, closed.closed_reason) == ("failed", "transient", reason)


# --- AC-4.2-32 to AC-4.2-34: degraded Coder pass (DEC-231, DEC-252, DEC-253) ---


def _degraded_pass(content: str, path: str = "file_1.py") -> list:
    """Returns the Coder replies of a pass that writes and runs a file, then fails for good before ``Finish``."""
    return successful_task(content, path)[:3] + _down()


async def _check_on_disk(task):
    """Stands for the QA: runs the task's file in a subprocess and approves it only if it prints 1.

    Args:
        task: The task reviewed.

    Returns:
        An approved report, or one with a High issue when the file is
        missing or wrong.
    """
    path = tools.handlers.CODER_WORKSPACE_DIR / "file_1.py" if task.task_id == "task_1" else None
    if path is None:
        return await approve_all(task)
    execution = run_python(str(path)) if path.is_file() else None
    output = execution.output if execution else "missing"
    if "1" in output.split():
        return QAReport(task_id=task.task_id, tests_passed=1)
    issue = Issue(severity="High", location="test_task_1.py::test_x", description=f"printed {output!r}",
                  fix="Print 1.", source="test")
    return QAReport(task_id=task.task_id, issues=[issue], tests_failed=1)


@pytest.mark.timeout(120)
def test_ac_4_2_32_degraded_pass_to_qa(isolated_run):
    state, _, tracer, _ = _team(_degraded_pass("print(1)\n") + _passes(2), review=_check_on_disk)

    first = state.tasks[0]
    assert _nodes(tracer, "task_1") == ["coder", "qa"]
    assert first.status == "done" and first.verification == "approved"
    assert first.coder_failure == "transient" and first.result is None
    assert state.code["file_1.py"] == "print(1)\n"
    assert "task_1 — done (approved after a Coder failure: transient)" in state.final_report()
    [span] = [meta(s) for s in tracer.spans() if meta(s).get("task_id") == "task_1" and meta(s)["node"] == "coder"]
    assert (span["error_class"], span["degradation"]) == ("transient", "to_review")


@pytest.mark.timeout(120)
def test_ac_4_2_33_no_degraded_loop(isolated_run):
    plan = successful_task()[:1]
    script = _degraded_pass("print(0)\n") + plan + _down() + _passes(2)

    state, _, tracer, _ = _team(script, review=_check_on_disk)

    first, second = state.tasks
    assert _nodes(tracer, "task_1") == ["coder", "qa", "coder"]
    assert first.status == "failed" and first.verification == "rejected"
    assert first.error_class == "transient" and first.reviews == 1
    assert second.status == "done"


def test_ac_4_2_34_written_files_registry(isolated_run):
    writes: list[str] = []
    token = tools.handlers.current_writes.set(writes)
    try:
        dispatch_tool("write_file", {"path": "a.py", "content": "A = 1\n"})
        dispatch_tool("write_file", {"path": "../outside.py", "content": "B = 1\n"})
        dispatch_tool("read_file", {"path": "a.py"})
    finally:
        tools.handlers.current_writes.reset(token)
    assert writes == ["a.py"]

    script = [tool_call_reply("Plan", {"steps": ["Write a", "Write b"]}, "call_plan"),
              tool_call_reply("write_file", {"thought": "a", "path": "a.py", "content": "A = 1\n"}, "c1"),
              tool_call_reply("write_file", {"thought": "b", "path": "pkg/b.py", "content": "B = 2\n"}, "c2"),
              *_down()]
    node = make_coder_node(ScriptedChatModel(script, model_name="model-a"), close_tasks=False)

    update = node(two_task_state(), Runtime(context=CoderRunContext()))

    [task, _] = update["tasks"]
    assert task.status == "in_progress" and task.result is None and task.coder_failure == "transient"
    assert {k: update["code"][k] for k in ("a.py", "pkg/b.py")} == {"a.py": "A = 1\n", "pkg/b.py": "B = 2\n"}
    [request] = update["messages"]
    assert (request.intent, request.payload["task_id"], request.payload["review"]) == ("review_request", "task_1", 1)
