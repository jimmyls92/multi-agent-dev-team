"""Tests of the run's result, each task's verification and the final report (Lab 4.2, T5).

Covers spec `lab_4_2_resilience` AC-4.2-27 to AC-4.2-31 (DEC-228, DEC-232,
DEC-249..DEC-251, IMP-029, IMP-030): three results, where only full approval
is ``success``; a ``verification`` per task; a final report that says what
was built and what is missing; the result on the root span; and the QA's
last error kept when it could not review a task.
"""

import json
import logging
from pathlib import Path

import pytest
from pydantic import ValidationError

import agents.coder_agent as coder_agent
import agents.coder_reflection as coder_reflection
import main
from orchestration.error_handling import StructuredError
from orchestration.graph import run
from orchestration.run_log import RunFinishedLine, TaskClosedLine, read_log
from orchestration.state import ProjectState, RunFiles
from orchestration.telemetry import RunTelemetry
from tests.coder_helpers import state_data
from tests.fakes import ScriptedChatModel
from tests.test_integration_loop import FakeCoder, FakeQA, _pm, _task_draft, failing, qa_broken
from tests.test_tracing import MemoryTracer, meta
from tests.test_usage import RATES

REPO = Path(__file__).resolve().parent.parent


def _state(*statuses: str, error: str = "", **task_changes) -> ProjectState:
    """Returns a state whose tasks have the given statuses (as many tasks as statuses).

    Args:
        *statuses: Status of each task, in order.
        error: The run's error.
        **task_changes: Fields set on every task, e.g. ``closed_reason``.

    Returns:
        The validated state.
    """
    data = state_data()
    template = data["tasks"][0]
    tasks = [{**template, "task_id": f"task_{k + 1}", "status": status, **task_changes}
             for k, status in enumerate(statuses)]
    return ProjectState.model_validate({**data, "tasks": tasks, "error": error})


# --- AC-4.2-27 --------------------------------------------------------------


@pytest.mark.parametrize("state, result", [
    (_state("done", "done"), "success"),
    (_state("done", "failed", closed_reason="review limit reached"), "partially_completed"),
    (_state("done", "failed", closed_reason="out of time"), "partially_completed"),
    (ProjectState(requirement="r"), "partially_completed"),
    (_state("failed", "failed"), "partially_completed"),
    (_state("done", "failed", error="Settings: bad"), "error"),
], ids=["all-done", "review-limit", "out-of-time", "no-tasks", "none-approved", "error"])
def test_ac_4_2_27_three_results(monkeypatch, capsys, state, result):
    monkeypatch.setattr(main, "run", lambda requirement: state)

    code = main.main(["build it"])

    assert state.verdict()[0] == state.outcome == result
    assert f"RESULT: {result}" in capsys.readouterr().out
    assert code == (0 if result == "success" else 1)


def test_ac_4_2_27_unresolved_is_no_result():
    with pytest.raises(ValidationError):
        RunFinishedLine(run_id="r", result="unresolved", tasks_done=0, tasks_failed=0, token_count=0,
                        cost_usd=0.0, duration_ms=1.0)
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert "RESULT: unresolved" not in readme
    assert "RESULT: partially_completed" in readme


# --- AC-4.2-28 and AC-4.2-31 ------------------------------------------------


def _four_endings(isolated_run, monkeypatch):
    """Runs four tasks that end approved, rejected at the limit, unverified and with no code.

    Returns:
        The final state, the telemetry and the tracer.
    """
    monkeypatch.setenv("QA_MAX_ITERATIONS", "2")

    def content(prompt: str) -> str:
        """Writes the file, except for task 4, whose model is down."""
        if "Do part 4." in prompt:
            raise StructuredError("transient", "model-a", "APIConnectionError: Connection error.", 3)
        return "X = 1\n"

    coder = FakeCoder(isolated_run, content)
    monkeypatch.setattr(coder_agent, "run_agent", coder)
    monkeypatch.setattr(coder_reflection, "run_agent", coder)
    monkeypatch.setattr(coder_reflection, "evaluate_version",
                        lambda *a, **k: coder_reflection.SelfEvaluationBase(items=[]))
    telemetry = RunTelemetry(RATES)
    tracer = MemoryTracer()
    telemetry.callbacks.append(tracer)
    qa = FakeQA({"task_2": [failing], "task_3": [qa_broken]})
    state = run("r" * 20, pm_model=_pm(*[_task_draft(k) for k in range(1, 5)]),
                coder_model=ScriptedChatModel([]), qa_review=qa, telemetry=telemetry)
    return state, telemetry, tracer


@pytest.mark.timeout(120)
def test_ac_4_2_28_verification_field(isolated_run, monkeypatch, tmp_path):
    state, telemetry, tracer = _four_endings(isolated_run, monkeypatch)

    assert [t.verification for t in state.tasks] == ["approved", "rejected", "unverified", "none"]
    assert [t.status for t in state.tasks] == ["done", "failed", "failed", "failed"]
    lines = read_log(tmp_path / "run_logs" / f"{telemetry.run_id}.jsonl")
    closed = {x.task_id: x.verification for x in lines if isinstance(x, TaskClosedLine)}
    assert closed == {"task_1": "approved", "task_2": "rejected", "task_3": "unverified", "task_4": "none"}
    report = json.loads((tmp_path / "cost_reports" / f"{telemetry.run_id}.json").read_text())
    assert [t["verification"] for t in report["tasks"]] == ["approved", "rejected", "unverified", "none"]
    qa_spans = [meta(s) for s in tracer.spans() if meta(s)["node"] == "qa"]
    assert {m["task_id"]: m["verification"] for m in qa_spans if "task_status" in m} == {
        "task_1": "approved", "task_2": "rejected", "task_3": "unverified"}


@pytest.mark.timeout(120)
def test_ac_4_2_31_qa_reason_kept(isolated_run, monkeypatch, tmp_path):
    state, telemetry, _ = _four_endings(isolated_run, monkeypatch)

    reason = state.tasks[2].closed_reason
    assert "the QA could not review it" in reason and "QA step 'MCP read' failed" in reason
    lines = read_log(tmp_path / "run_logs" / f"{telemetry.run_id}.jsonl")
    [closed] = [x for x in lines if isinstance(x, TaskClosedLine) and x.task_id == "task_3"]
    assert closed.closed_reason == reason
    report = json.loads((tmp_path / "cost_reports" / f"{telemetry.run_id}.json").read_text())
    assert report["tasks"][2]["closed_reason"] == reason


def test_ac_4_2_31_reason_is_cut():
    from agents.qa_agent import _closed_reason
    from orchestration.state import Issue, QAReport

    long = QAReport(task_id="t", issues=[Issue(severity="High", location="QA", description="x" * 5000,
                                                fix="none", source="qa")])

    assert len(_closed_reason(long)) < 400


# --- AC-4.2-29 --------------------------------------------------------------


def test_ac_4_2_29_final_report():
    state = _state("done", "failed", "pending").model_copy(deep=True)
    done, failed, pending = state.tasks
    done.files, failed.files = ["app.py"], ["validation.py"]
    done.verification = "approved"
    failed.closed_reason, failed.error_class = "Coder Agent error: transient on model-a", "transient"
    state.code = {"app.py": "print(1)\n", "validation.py": "X = 1\n"}
    state.run_files = RunFiles(run_id="abc-123", run_log="logs/abc-123.jsonl", cost_report="costs/abc-123.json")

    report = state.final_report()

    assert "task_1 — done" in report
    assert "task_2 — failed (transient): Coder Agent error: transient on model-a" in report
    assert "task_3 — not attempted" in report
    assert "app.py — approved by the QA" in report
    assert "validation.py — not verified" in report
    for part in ("logs/abc-123.jsonl", "costs/abc-123.json", "trace abc-123"):
        assert part in report


# --- AC-4.4-30 --------------------------------------------------------------


def test_ac_4_4_30_report_says_tracing_off():
    state = _state("done")
    state.run_files = RunFiles(run_id="abc-123", run_log="l.jsonl", cost_report="c.json",
                               tracing_off="LANGSMITH_TRACING is not true")

    report = state.final_report()

    assert "LangSmith: off (LANGSMITH_TRACING is not true)" in report
    assert "trace abc-123" not in report


@pytest.mark.parametrize("env, expected", [
    ({"LANGSMITH_TRACING": "false", "LANGSMITH_API_KEY": "k"}, "LANGSMITH_TRACING is not true"),
    ({"LANGSMITH_TRACING": "true"}, "LANGSMITH_API_KEY is not set"),
    ({"LANGSMITH_TRACING": "true", "LANGSMITH_API_KEY": "k"}, None),
])
def test_ac_4_4_30_run_files_know_tracing(monkeypatch, env, expected):
    for name in ("LANGSMITH_TRACING", "LANGSMITH_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    files = RunTelemetry(RATES).run_files()

    assert files.tracing_off == expected


# --- AC-4.2-30 --------------------------------------------------------------


@pytest.mark.timeout(120)
def test_ac_4_2_30_result_on_root_span(isolated_run, monkeypatch):
    state, telemetry, tracer = _four_endings(isolated_run, monkeypatch)

    [root] = tracer.roots()
    data = meta(root)
    assert (data["result"], data["tasks_done"], data["tasks_failed"]) == ("partially_completed", 1, 3)
    assert data["reason"] == state.verdict()[1]
    assert "result:partially_completed" in root.tags
    assert state.run_files is not None and state.run_files.run_id == telemetry.run_id


@pytest.mark.timeout(120)
def test_ac_4_2_30_root_failure_is_logged(isolated_run, monkeypatch, caplog):
    def broken(self):
        """Fails like a tracer that cannot be read."""
        raise RuntimeError("tracer gone")

    monkeypatch.setattr(RunTelemetry, "_root_runs", broken)

    with caplog.at_level(logging.WARNING):
        state, _, tracer = _four_endings(isolated_run, monkeypatch)

    assert state.verdict()[0] == "partially_completed"
    assert any("tracer gone" in m for m in caplog.messages)
    assert "result" not in meta(tracer.roots()[0])
