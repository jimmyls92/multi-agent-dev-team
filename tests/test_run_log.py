"""Tests of the structured run log and its task and run events (Lab 4.1, T4).

Covers spec `lab_4_1_tracing` AC-4.1-17, AC-4.1-18, AC-4.1-25, AC-4.1-26 and
AC-4.1-28 (DEC-210, DEC-213, DEC-214, DEC-218, DEC-219). The log is read back
from its file with its own Pydantic models and compared with what the
in-memory tracer saw, with the cost report and with the final state.
"""

import json
import time

import pytest
from pydantic import ValidationError

import agents.coder_agent as coder_agent
from orchestration.cost_report import CostReport
from orchestration.graph import run
from orchestration.run_log import NodeLine, RunFinishedLine, TaskClosedLine, parse_line, read_log
from orchestration.telemetry import RunTelemetry
from tests.coder_helpers import clean_evaluation, successful_task
from tests.fakes import ScriptedChatModel, provider_down
from tests.test_cost_report import (  # noqa: F401
    _invalid_settings, _out_of_time, _pm_fails, _read, _review_limit, _unarchivable,
)
from tests.test_integration_loop import FakeQA, _pm, _task_draft, approved, failing, loop  # noqa: F401
from tests.test_pm_agent import REQUIREMENT, _spec_reply, _tasks_reply
from tests.test_tracing import MemoryTracer, meta, traced
from tests.test_usage import RATES, _looping_run, _two_task_run, _with_usage


@pytest.fixture
def log_dir(tmp_path):
    """Returns the folder the autouse fixture points the run log to."""
    return tmp_path / "run_logs"


def _log(log_dir, run_id: str | None = None) -> list:
    """Returns the run's log lines, read with their models.

    Args:
        log_dir: Folder the run wrote to.
        run_id: Run to read; None reads the only log in the folder.

    Returns:
        The parsed lines, in file order.
    """
    files = [log_dir / f"{run_id}.jsonl"] if run_id else list(log_dir.glob("*.jsonl"))
    assert len(files) == 1 and files[0].exists()
    return read_log(files[0])


def _failing_second_task(isolated_run, monkeypatch):
    """Runs two tasks: the first is approved after one review, the second fails at the review limit.

    Returns:
        The tracer and the telemetry of the run.
    """
    monkeypatch.setenv("QA_MAX_ITERATIONS", "2")
    telemetry = RunTelemetry(RATES)
    tracer = MemoryTracer()
    telemetry.callbacks.append(tracer)
    passes = []
    for task in (1, 1, 2, 2):
        passes += successful_task("X = 1\n", f"file_{task}.py") + [clean_evaluation(1)]
    pm = ScriptedChatModel(_with_usage([_spec_reply(), _tasks_reply([_task_draft(1), _task_draft(2)])]), model_name="model-a")
    coder = ScriptedChatModel(_with_usage(passes), model_name="model-a")
    qa = FakeQA({"task_1": [failing, approved], "task_2": [failing]})
    run(REQUIREMENT, pm_model=pm, coder_model=coder, qa_review=qa, telemetry=telemetry)
    return tracer, telemetry


@pytest.mark.timeout(120)
def test_ac_4_1_17_run_log_lines(isolated_run, tmp_path, log_dir):
    tracer, telemetry = traced(_looping_run, isolated_run, tmp_path)

    nodes = [line for line in _log(log_dir, telemetry.run_id) if isinstance(line, NodeLine)]

    spans = tracer.spans()
    assert len(nodes) == len(spans) > 5
    for line, span in zip(nodes, spans):
        ours = set(NodeLine.model_fields) - {"event", "run_id", "status"}
        expected = {k: v for k, v in meta(span).items() if k in ours}  # the span also holds LangGraph's own keys
        assert line.run_id == telemetry.run_id and line.status == "ok"
        assert line.model_dump(exclude_none=True, exclude={"event", "run_id", "status"}) == expected
    raw = [json.loads(text) for text in (log_dir / f"{telemetry.run_id}.jsonl").read_text().splitlines()]
    assert all(set(r) <= {"event", "run_id", "agent_name", "node", "task_id", "review_n", "duration_ms", "token_count",
                          "tool_calls", "retries", "response_cache_hits", "status", "tool_calls_by_name", "tool_errors"}
               for r in raw if r["event"] == "node")


@pytest.mark.timeout(120)
def test_ac_4_1_18_failed_node_logged(isolated_run, log_dir):
    telemetry = RunTelemetry(RATES)
    tracer = MemoryTracer()
    telemetry.callbacks.append(tracer)
    pm = ScriptedChatModel(_with_usage([_spec_reply(), _tasks_reply([_task_draft(1), _task_draft(2)])]), model_name="model-a")
    task_2 = successful_task("X = 1\n", "file_2.py") + [clean_evaluation(1)]
    coder = ScriptedChatModel(provider_down("API down") + task_2, model_name="model-a")

    run(REQUIREMENT, pm_model=pm, coder_model=coder, qa_review=FakeQA({}), telemetry=telemetry)

    lines = _log(log_dir, telemetry.run_id)
    nodes = [line for line in lines if isinstance(line, NodeLine)]
    assert [(n.node, n.status) for n in nodes] == [
        ("pm", "ok"), ("coder", "error"), ("coder", "ok"), ("reflect", "ok"), ("qa", "ok")]
    assert len(tracer.spans()) == len(nodes) and len(tracer.roots()) == 1


@pytest.mark.timeout(120)
def test_ac_4_1_25_task_closed_event(isolated_run, monkeypatch, log_dir):
    _, telemetry = _failing_second_task(isolated_run, monkeypatch)

    lines = _log(log_dir, telemetry.run_id)

    closed = [line for line in lines if isinstance(line, TaskClosedLine)]
    assert [(c.task_id, c.status, c.reviews) for c in closed] == [("task_1", "done", 2), ("task_2", "failed", 2)]
    assert closed[0].closed_reason == "" and closed[1].closed_reason
    for event in closed:
        mine = [n for n in lines if isinstance(n, NodeLine) and n.task_id == event.task_id]
        assert event.token_count == sum(n.token_count for n in mine) > 0
        assert event.duration_ms > 0 and event.run_id == telemetry.run_id
        qa_lines = [i for i, line in enumerate(lines) if isinstance(line, NodeLine) and line.node == "qa" and line.task_id == event.task_id]
        assert lines.index(event) == qa_lines[-1] + 1  # right after the QA line that closed it


def test_ac_4_1_25_task_closed_by_out_of_time(loop, monkeypatch, log_dir):
    _, pm = _out_of_time(loop, monkeypatch)

    lines = _log(log_dir)

    closed = [line for line in lines if isinstance(line, TaskClosedLine)]
    assert [(c.task_id, c.status, c.closed_reason) for c in closed] == [
        ("task_1", "failed", "out of time"), ("task_2", "failed", "out of time")]
    assert [c.token_count for c in closed[1:]] == [0] and closed[1].duration_ms == 0
    assert isinstance(lines[-1], RunFinishedLine) and lines.index(closed[-1]) == len(lines) - 2


def test_ac_4_1_25_task_closed_by_guard(isolated_run, log_dir):
    pm = ScriptedChatModel(_with_usage([_spec_reply(), _tasks_reply([_task_draft(1), _task_draft(2)])]), model_name="model-a")
    task_2 = successful_task("X = 1\n", "file_2.py") + [clean_evaluation(1)]
    coder = ScriptedChatModel(provider_down("API down") + task_2, model_name="model-a")

    run(REQUIREMENT, pm_model=pm, coder_model=coder, qa_review=FakeQA({}))

    lines = _log(log_dir)
    closed, second = [line for line in lines if isinstance(line, TaskClosedLine)]
    assert (second.task_id, second.status) == ("task_2", "done")
    assert (closed.task_id, closed.status, closed.reviews) == ("task_1", "failed", 0)
    assert "API down" in closed.closed_reason
    assert lines[lines.index(closed) - 1].status == "error"


@pytest.mark.parametrize("scenario, result, fragment", [
    (_review_limit, "partially_completed", "task_1 not approved"),
    (_out_of_time, "partially_completed", "not approved"),
    (_pm_fails, "error", "PM down"),
    (_invalid_settings, "error", "QA_MAX_ITERATIONS"),
    (_unarchivable, "error", "cannot archive"),
], ids=["review-limit", "out-of-time", "pm-fails", "invalid-settings", "unarchivable"])
def test_ac_4_1_26_run_finished_event(loop, monkeypatch, tmp_path, log_dir, scenario, result, fragment):
    scenario(loop, monkeypatch)

    lines = _log(log_dir)

    assert [isinstance(line, RunFinishedLine) for line in lines].count(True) == 1
    last = lines[-1]
    report = _read(tmp_path / "cost_reports")
    assert isinstance(last, RunFinishedLine) and last.run_id == report.run_id
    assert (last.result, last.reason) == (result, report.reason) and fragment in last.reason
    assert (last.token_count, last.cost_usd) == (report.total.total_tokens, report.total.cost_usd)
    assert last.tasks_done == sum(t.status == "done" for t in report.tasks)
    assert last.tasks_failed == sum(t.status == "failed" for t in report.tasks)
    assert last.duration_ms >= 0


@pytest.mark.timeout(120)
def test_ac_4_1_26_success(isolated_run, tmp_path, log_dir):
    _, telemetry = traced(_two_task_run, isolated_run, tmp_path)

    last = _log(log_dir, telemetry.run_id)[-1]

    assert (last.result, last.reason, last.tasks_done, last.tasks_failed) == ("success", "", 2, 0)


@pytest.mark.timeout(120)
def test_ac_4_1_28_read_back_with_models(isolated_run, tmp_path, log_dir):
    _, telemetry = traced(_two_task_run, isolated_run, tmp_path)
    path = log_dir / f"{telemetry.run_id}.jsonl"

    lines = [parse_line(text) for text in path.read_text().splitlines()]
    report_text = (tmp_path / "cost_reports" / f"{telemetry.run_id}.json").read_text()
    report = CostReport.model_validate_json(report_text)

    assert {type(line) for line in lines} == {NodeLine, TaskClosedLine, RunFinishedLine}
    assert [line.event for line in lines].count("run_finished") == 1
    assert report.total.total_tokens == sum(r.prompt_tokens + r.completion_tokens for r in report.records)
    raw = json.loads(path.read_text().splitlines()[0])
    with pytest.raises(ValidationError):
        parse_line(json.dumps({**raw, "surprise": 1}))
    with pytest.raises(ValidationError):
        parse_line(json.dumps({k: v for k, v in raw.items() if k != "duration_ms"}))
    with pytest.raises(ValidationError):
        CostReport.model_validate_json(json.dumps({**json.loads(report_text), "surprise": 1}))
    with pytest.raises(ValidationError):
        CostReport.model_validate_json(json.dumps({k: v for k, v in json.loads(report_text).items() if k != "total"}))
