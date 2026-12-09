"""Tests of the run's trace: one root, one span per node, with metadata (Lab 4.1, T3).

Covers spec `lab_4_1_tracing` AC-4.1-10 .. AC-4.1-14, AC-4.1-16, AC-4.1-22, AC-4.1-23 and AC-4.1-24
(DEC-207, DEC-208, DEC-213, DEC-215, DEC-219). An in-memory tracer, a
LangChain callback handed to the graph, records every run the way LangSmith
would receive it (id, parent id, name, metadata), so no network is used. The
runs use fake models and, for the first task, the real QA.
"""

import os
import time
import uuid
from collections import Counter
from pathlib import Path

import pytest
from dotenv import dotenv_values
from langsmith import Client
from langchain_core.tracers.base import BaseTracer
from langchain_core.tracers.schemas import Run

from orchestration.cost_report import CostReport
from orchestration.llm_cache import ResponseCache
from orchestration.graph import run
from orchestration.run_log import RunFinishedLine, read_log
from orchestration.telemetry import RunTelemetry
from orchestration.tracing import traced_tool
from orchestration.usage import AGENT_OF_NODE, node_of
from tests.coder_helpers import clean_evaluation, successful_task
from tests.fakes import ScriptedChatModel, tool_call_reply
from tests.test_cost_report import _read
from tests.test_integration_loop import FakeQA, _pm, _task_draft, approved, failing
from tests.test_pm_agent import REQUIREMENT, _spec_reply, _tasks_reply
from tests.test_usage import RATES, _looping_run, _two_task_run, _with_usage

AGENTS = {"pm", "coder", "qa"}


class MemoryTracer(BaseTracer):
    """Tracer that keeps every finished run instead of sending it anywhere.

    Attributes:
        runs: Finished runs, in the order they ended.
    """

    def __init__(self):
        """Starts with no runs."""
        super().__init__()
        self.runs: list[Run] = []

    def _persist_run(self, run: Run) -> None:
        """Ignores the root run: ``_end_trace`` already keeps it.

        Args:
            run: The finished root run.
        """

    def _end_trace(self, run: Run) -> None:
        """Keeps the finished run, then lets the base class clean up.

        Args:
            run: The finished run.
        """
        self.runs.append(run)
        super()._end_trace(run)

    def spans(self) -> list[Run]:
        """Returns the agent spans, the runs the node guard annotated, in start order.

        Every run inside a node carries ``agent_name`` (DEC-263) and the root
        carries ``token_count``; only a node's own span carries ``node``.
        """
        return sorted((r for r in self.runs if "node" in meta(r)), key=lambda r: r.start_time)

    def roots(self) -> list[Run]:
        """Returns the runs with no parent."""
        return [r for r in self.runs if r.parent_run_id is None]

    def descends_from(self, run: Run, ancestor: Run) -> bool:
        """Returns whether ``ancestor`` is above ``run`` through parent ids.

        Args:
            run: A finished run.
            ancestor: The candidate ancestor.

        Returns:
            True when following ``parent_run_id`` from ``run`` reaches it.
        """
        by_id = {r.id: r for r in self.runs}
        parent = by_id.get(run.parent_run_id)
        while parent is not None:
            if parent.id == ancestor.id:
                return True
            parent = by_id.get(parent.parent_run_id)
        return False


def meta(run: Run) -> dict:
    """Returns the metadata of a run.

    Args:
        run: A finished run.

    Returns:
        Its metadata dict (empty when it has none).
    """
    return (run.extra or {}).get("metadata", {})


def traced(scenario, isolated_run, tmp_path):
    """Runs a scenario of ``tests.test_usage`` with an in-memory tracer.

    Args:
        scenario: ``_two_task_run`` or ``_looping_run``.
        isolated_run: Temporary Coder workspace.
        tmp_path: Pytest's temporary directory.

    Returns:
        The tracer and the run's telemetry.
    """
    telemetry = RunTelemetry(RATES)
    tracer = MemoryTracer()
    telemetry.callbacks.append(tracer)
    scenario(isolated_run, tmp_path, telemetry)
    return tracer, telemetry


@pytest.mark.timeout(120)
def test_ac_4_1_10_single_root(isolated_run, tmp_path):
    tracer, _ = traced(_looping_run, isolated_run, tmp_path)

    [root] = tracer.roots()
    assert len(tracer.runs) > 10
    assert all(tracer.descends_from(r, root) for r in tracer.runs if r is not root)


@pytest.mark.timeout(120)
@pytest.mark.parametrize("scenario, expected", [
    (_two_task_run, {"pm": 1, "coder": 2, "reflect": 2, "qa": 2}),
    (_looping_run, {"pm": 1, "coder": 3, "reflect": 3, "qa": 3}),
], ids=["two-task", "looping"])
def test_ac_4_1_11_span_per_invocation(isolated_run, tmp_path, scenario, expected):
    tracer, _ = traced(scenario, isolated_run, tmp_path)

    [root] = tracer.roots()
    assert Counter(meta(r)["node"] for r in tracer.spans()) == expected
    assert all(r.parent_run_id == root.id for r in tracer.spans())


@pytest.mark.timeout(120)
def test_ac_4_1_12_span_metadata_fields(isolated_run, tmp_path):
    tracer, _ = traced(_looping_run, isolated_run, tmp_path)

    for span in tracer.spans():
        m = meta(span)
        assert m["agent_name"] in AGENTS
        assert isinstance(m["token_count"], int) and m["token_count"] >= 0
        assert isinstance(m["tool_calls"], int) and m["tool_calls"] >= 0
        assert m["duration_ms"] > 0
        assert ("task_id" in m and "review_n" in m) == (m["node"] != "pm")
        if m["node"] == "reflect":
            assert m["agent_name"] == "coder"
        if m["tool_calls"] == 0:
            assert "tool_calls_by_name" not in m and "tool_errors" not in m
    steps = [(meta(s)["node"], meta(s)["task_id"], meta(s)["review_n"]) for s in tracer.spans() if meta(s)["node"] != "pm"]
    for node in ("coder", "reflect", "qa"):
        assert [(t, k) for n, t, k in steps if n == node] == [("task_1", 1), ("task_1", 2), ("task_2", 1)]


@pytest.mark.timeout(120)
def test_ac_4_1_13_span_values_match_calls(isolated_run, tmp_path):
    tracer, telemetry = traced(_looping_run, isolated_run, tmp_path)

    records = telemetry.recorder.records
    for span in tracer.spans():
        m = meta(span)
        mine = [r for r in records if r.node == m["node"] and r.task_id == m.get("task_id")]
        if m["node"] != "pm":
            same = [s for s in tracer.spans() if meta(s)["node"] == m["node"] and meta(s)["task_id"] == m["task_id"]]
            assert sum(meta(s)["token_count"] for s in same) == sum(r.prompt_tokens + r.completion_tokens for r in mine)
        else:
            assert m["token_count"] == sum(r.prompt_tokens + r.completion_tokens for r in mine)
    for span in tracer.spans():  # every scripted call carries 100 + 10 tokens: a span owns exactly its own calls
        calls = [r for r in tracer.runs if r.run_type == "llm" and tracer.descends_from(r, span)]
        assert meta(span)["token_count"] == 110 * len(calls), (meta(span)["node"], meta(span).get("review_n"))
    coder_spans = [meta(s) for s in tracer.spans() if meta(s)["node"] == "coder"]
    assert [m["tool_calls"] for m in coder_spans] == [2, 2, 2]
    assert all(m["tool_calls_by_name"] == {"write_file": 1, "exec_python": 1} for m in coder_spans)
    assert all("tool_errors" not in m for m in coder_spans)
    assert {meta(s)["tool_calls"] for s in tracer.spans() if meta(s)["node"] in ("pm", "reflect")} == {0}


@pytest.mark.timeout(120)
def test_ac_4_1_13_tool_errors_counted(isolated_run, tmp_path):
    telemetry = RunTelemetry(RATES)
    tracer = MemoryTracer()
    telemetry.callbacks.append(tracer)
    first = [
        tool_call_reply("Plan", {"steps": ["Write app.py", "Run it"]}, "call_plan"),
        tool_call_reply("write_file", {"thought": "Write it.", "path": "file_1.py"}, "call_bad"),  # no content
        tool_call_reply("write_file", {"thought": "Write it.", "path": "file_1.py", "content": "X = 1\n"}, "call_w"),
        tool_call_reply("exec_python", {"thought": "Run it.", "path": "file_1.py"}, "call_e"),
        tool_call_reply("Finish", {"thought": "Done.", "main_file": "file_1.py", "explanation": "Wrote it."}, "call_f"),
        clean_evaluation(1),
    ]
    script = first + successful_task("X = 1\n", "file_2.py") + [clean_evaluation(1)]
    pm = ScriptedChatModel(_with_usage([_spec_reply(), _tasks_reply([_task_draft(1), _task_draft(2)])]), model_name="model-a")
    coder = ScriptedChatModel(_with_usage(script), model_name="model-a")

    run(REQUIREMENT, pm_model=pm, coder_model=coder, qa_review=FakeQA({}), telemetry=telemetry)

    task_1, task_2 = [meta(s) for s in tracer.spans() if meta(s)["node"] == "coder"]
    assert (task_1["tool_calls"], task_1["tool_errors"]) == (3, 1)
    assert task_1["tool_calls_by_name"] == {"write_file": 2, "exec_python": 1}
    assert "tool_errors" not in task_2


@pytest.mark.timeout(120)
def test_ac_4_1_14_spans_match_report(isolated_run, tmp_path):
    tracer, telemetry = traced(_looping_run, isolated_run, tmp_path)

    report = _read(tmp_path / "cost_reports", telemetry.run_id)
    assert isinstance(report, CostReport)
    assert sum(meta(s)["token_count"] for s in tracer.spans()) == report.total.total_tokens > 0


@pytest.mark.timeout(120)
def test_ac_4_1_16_run_id_is_root_id(isolated_run, tmp_path):
    ids = []
    for _ in range(2):
        tracer, telemetry = traced(_two_task_run, isolated_run, tmp_path)
        [root] = tracer.roots()
        assert str(root.id) == telemetry.run_id
        assert uuid.UUID(telemetry.run_id).version == 4
        assert _read(tmp_path / "cost_reports", telemetry.run_id).run_id == telemetry.run_id
        ids.append(telemetry.run_id)
    assert ids[0] != ids[1]


@pytest.mark.timeout(120)
def test_ac_4_1_24_closing_span_status(isolated_run, tmp_path, monkeypatch):
    tracer, _ = traced(_looping_run, isolated_run, tmp_path)

    qa = [meta(s) for s in tracer.spans() if meta(s)["node"] == "qa"]
    assert [(m["task_id"], m["review_n"], m.get("task_status")) for m in qa] == [
        ("task_1", 1, None), ("task_1", 2, "done"), ("task_2", 1, "done")]
    assert all("task_status" not in meta(s) for s in tracer.spans() if meta(s)["node"] != "qa")

    monkeypatch.setenv("QA_MAX_ITERATIONS", "2")
    telemetry = RunTelemetry(RATES)
    failed = MemoryTracer()
    telemetry.callbacks.append(failed)
    passes = []
    for task in (1, 1, 2):
        passes += successful_task("X = 1\n", f"file_{task}.py") + [clean_evaluation(1)]
    pm = ScriptedChatModel(_with_usage([_spec_reply(), _tasks_reply([_task_draft(1), _task_draft(2)])]), model_name="model-a")
    coder = ScriptedChatModel(_with_usage(passes), model_name="model-a")
    final = run(REQUIREMENT, pm_model=pm, coder_model=coder,
                qa_review=FakeQA({"task_1": [failing], "task_2": [approved]}), telemetry=telemetry)

    qa = [meta(s) for s in failed.spans() if meta(s)["node"] == "qa"]
    assert [m.get("task_status") for m in qa[:2]] == [None, "failed"]
    assert qa[1]["closed_reason"] == final.tasks[0].closed_reason != ""


def _agent_span_of(tracer: MemoryTracer, run: Run) -> Run | None:
    """Returns the agent span a run descends from, if any.

    Args:
        tracer: The tracer that holds the run.
        run: A finished run.

    Returns:
        The nearest ancestor that is an agent span.
    """
    return next((s for s in tracer.spans() if tracer.descends_from(run, s)), None)


@pytest.mark.timeout(120)
def test_ac_4_1_13_qa_tool_calls(isolated_run, tmp_path):
    tracer, _ = traced(_looping_run, isolated_run, tmp_path)

    qa = [meta(s) for s in tracer.spans() if meta(s)["node"] == "qa"]
    assert [m["tool_calls"] for m in qa] == [2, 2, 0]
    assert [m.get("tool_calls_by_name") for m in qa] == [{"read_file": 1, "run_pytest": 1}] * 2 + [None]
    assert all("tool_errors" not in m for m in qa)


@pytest.mark.timeout(120)
def test_ac_4_1_15_qa_not_orphaned(isolated_run, tmp_path):
    tracer, telemetry = traced(_looping_run, isolated_run, tmp_path)

    assert len(tracer.roots()) == 1
    under_qa = [r for r in tracer.runs if r.run_type in ("llm", "tool") and (s := _agent_span_of(tracer, r)) and meta(s)["node"] == "qa"]
    assert sum(r.run_type == "llm" for r in under_qa) == sum(r.node == "qa" for r in telemetry.recorder.records) > 0
    assert sum(r.run_type == "tool" for r in under_qa) > 0
    assert all(_agent_span_of(tracer, r) is not None for r in tracer.runs if r.run_type in ("llm", "tool"))


@pytest.mark.timeout(120)
def test_ac_4_1_29_qa_tool_spans(isolated_run, tmp_path):
    tracer, _ = traced(_looping_run, isolated_run, tmp_path)

    tools = [r for r in tracer.runs if r.run_type == "tool" and meta(_agent_span_of(tracer, r))["node"] == "qa"]
    assert {r.name for r in tools} == {"read_file", "run_pytest"}
    assert all(r.outputs and r.inputs for r in tools)
    assert next(r for r in tools if r.name == "read_file").inputs["path"] == "linked_list.py"
    assert "passed" in next(r for r in tools if r.name == "run_pytest").outputs["output"]
    for span in (s for s in tracer.spans() if meta(s)["node"] == "qa"):
        assert sum(tracer.descends_from(r, span) for r in tools) == meta(span)["tool_calls"]
    assert len(tracer.roots()) == 1


def test_ac_4_1_29_traced_tool_marks_errors_and_never_breaks(isolated_run):
    from orchestration.usage import NodeStats, current_stats

    stats = NodeStats()
    token = current_stats.set(stats)
    try:
        with traced_tool("read_file", {"path": "a.py"}) as call:  # no tracer: only counts
            call.output = "ERROR: a.py: missing"
            call.error = True
        with pytest.raises(ValueError):
            with traced_tool("run_pytest", {"path": "t.py"}):
                raise ValueError("boom")
        with traced_tool("read_file", {"path": "b.py"}) as call:
            call.output = "content"
    finally:
        current_stats.reset(token)

    assert dict(stats.tools) == {"read_file": 2, "run_pytest": 1}
    assert stats.tool_errors == 2


def _llm_runs(tracer: MemoryTracer) -> list[Run]:
    """Returns the chat model runs of a traced run, in start order.

    Args:
        tracer: The tracer that holds the run.

    Returns:
        The runs of type ``llm``.
    """
    return sorted((r for r in tracer.runs if r.run_type == "llm"), key=lambda r: r.start_time)


@pytest.mark.timeout(120)
def test_ac_4_3_14_llm_runs_carry_agent(isolated_run, tmp_path):
    tracer, telemetry = traced(_looping_run, isolated_run, tmp_path)

    runs = _llm_runs(tracer)
    assert len(runs) == len(telemetry.recorder.records) > 10
    assert {meta(r)["agent_name"] for r in runs} == AGENTS
    for r in runs:
        assert meta(r)["agent_name"] == AGENT_OF_NODE[node_of(meta(r))]
    assert {meta(r)["agent_name"] for r in runs if node_of(meta(r)) == "reflect"} == {"coder"}


@pytest.mark.timeout(120)
def test_ac_4_3_15_llm_runs_carry_step(isolated_run, tmp_path):
    tracer, telemetry = traced(_looping_run, isolated_run, tmp_path)

    runs = _llm_runs(tracer)
    steps = {agent: {meta(r)["step"] for r in runs if meta(r)["agent_name"] == agent} for agent in AGENTS}
    assert steps == {"pm": {"spec", "tasks"}, "coder": {"plan", "react", "reflect"}, "qa": {"review_1", "review_2"}}
    assert {meta(r)["step"] for r in runs if node_of(meta(r)) == "reflect"} == {"reflect"}
    records = telemetry.recorder.records
    assert Counter((r.agent_name, r.step) for r in records) == Counter(
        (meta(r)["agent_name"], meta(r)["step"]) for r in runs
    )


SUMMARY_KEYS = ("usage_by_agent", "tokens_by_step", "qa_rounds", "rounds_by_task")


@pytest.mark.timeout(120)
def test_ac_4_3_16_spend_summaries(isolated_run, tmp_path):
    tracer, telemetry = traced(_looping_run, isolated_run, tmp_path)

    [root] = tracer.roots()
    report = _read(tmp_path / "cost_reports", telemetry.run_id)
    [finished] = [line for line in read_log(tmp_path / "run_logs" / f"{telemetry.run_id}.jsonl")
                  if isinstance(line, RunFinishedLine)]
    in_report = report.model_dump(mode="json")
    in_line = finished.model_dump(mode="json")
    for key in SUMMARY_KEYS:
        assert meta(root)[key] == in_report[key] == in_line[key], key

    by_agent = report.usage_by_agent
    assert set(by_agent) == AGENTS
    for agent, usage in by_agent.items():
        totals = report.agents[agent]
        assert (usage.prompt_tokens, usage.completion_tokens) == (totals.prompt_tokens, totals.completion_tokens)
        assert (usage.llm_calls, usage.response_cache_hits) == (totals.calls, totals.response_cache_hits)
        assert usage.cost_usd == totals.cost_usd
        spans = [meta(s) for s in tracer.spans() if meta(s)["agent_name"] == agent]
        assert usage.tool_calls == sum(m["tool_calls"] for m in spans)
    assert by_agent["coder"].tool_calls > 0 and by_agent["qa"].tool_calls > 0
    assert sum(report.tokens_by_step.values()) == report.total.total_tokens
    assert report.rounds_by_task == {t.task_id: t.reviews for t in report.tasks}
    assert report.rounds_by_task["task_1"] == 2
    assert report.qa_rounds == sum(report.rounds_by_task.values())
    assert (meta(root)["token_count"], meta(root)["cost_usd"]) == (report.total.total_tokens, report.total.cost_usd)


ENV_EXAMPLE = Path(__file__).resolve().parent.parent / ".env.example"
REAL_LANGSMITH_KEY = r"lsv2_(pt|sk)_[0-9a-f]{32}"
BST_REQUIREMENT = (
    "Implement a Python module that contains a binary search tree class with insert, "
    "search and in-order traversal methods. All methods must be covered by tests."
)


def test_ac_4_1_22_env_example():
    import re

    values = dotenv_values(ENV_EXAMPLE)

    for name in (
        "LANGSMITH_TRACING", "LANGSMITH_API_KEY", "LANGSMITH_PROJECT", "LANGSMITH_ENDPOINT",
        "RATES_FILE", "COST_REPORT_DIR", "RUN_LOG_DIR",
    ):
        assert values.get(name), f"{name} is missing or empty in .env.example"
    assert not re.search(REAL_LANGSMITH_KEY, values["LANGSMITH_API_KEY"])
    assert "your" in values["LANGSMITH_API_KEY"].lower()
    assert values["LANGSMITH_ENDPOINT"].startswith("https://")


def _wait_for_trace(client: Client, project: str, run_id: str, timeout: float = 180.0) -> list:
    """Returns the runs of a trace once LangSmith has all of them, polling until then.

    LangSmith receives the spans in the background, so the trace is complete
    when its root has ended and the number of runs stops growing.

    Args:
        client: LangSmith client.
        project: Project the run was sent to.
        run_id: Id of the run, which is the id of the root trace.
        timeout: Seconds to wait.

    Returns:
        Every run of the trace.
    """
    deadline = time.monotonic() + timeout
    previous, runs = -1, []
    while time.monotonic() < deadline:
        runs = list(client.list_runs(project_name=project, trace_id=run_id))
        root = next((r for r in runs if r.parent_run_id is None), None)
        if root is not None and root.end_time is not None and len(runs) == previous:
            return runs
        previous = len(runs)
        time.sleep(10)
    return runs


@pytest.mark.llm
@pytest.mark.timeout(2400)
def test_ac_4_1_23_live_single_trace(isolated_run, tmp_path, monkeypatch):
    if not os.getenv("LANGSMITH_API_KEY"):
        pytest.fail("this test needs LANGSMITH_API_KEY in the environment or .env")
    project = os.getenv("LANGSMITH_PROJECT") or "multi-agent-dev-team"
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_PROJECT", project)
    monkeypatch.setenv("QA_WORKSPACE_DIR", str(tmp_path / "workspace_qa"))

    final = run(BST_REQUIREMENT)

    report = _read(tmp_path / "cost_reports")
    print(f"\nrun_id={report.run_id} project={project} outcome={final.outcome}")
    runs = _wait_for_trace(Client(), project, report.run_id)
    roots = [r for r in runs if r.parent_run_id is None]
    assert len(roots) == 1 and str(roots[0].id) == report.run_id
    spans = [r for r in runs if "node" in ((r.extra or {}).get("metadata") or {})]
    assert {(r.extra["metadata"]["agent_name"]) for r in spans} == AGENTS
    for span in spans:
        meta = span.extra["metadata"]
        for field in ("agent_name", "token_count", "tool_calls", "duration_ms"):
            assert meta.get(field) is not None, (span.name, field)
    assert sum(r.extra["metadata"]["token_count"] for r in spans) == report.total.total_tokens


@pytest.mark.timeout(120)
def test_ac_4_3_13_hits_in_the_pm_span(isolated_run, tmp_path):
    cache = ResponseCache(tmp_path / "llm_cache", ttl=3600)
    _two_task_run(isolated_run, tmp_path, pm_cache=cache)
    telemetry = RunTelemetry(RATES)
    tracer = MemoryTracer()
    telemetry.callbacks.append(tracer)

    _two_task_run(isolated_run, tmp_path, telemetry, pm_cache=cache)

    hits = {meta(span)["node"]: meta(span)["response_cache_hits"] for span in tracer.spans()}
    assert hits.pop("pm") == 2
    assert set(hits.values()) == {0}
