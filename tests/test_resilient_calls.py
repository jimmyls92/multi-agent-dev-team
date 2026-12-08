"""Tests that every LLM, tool and MCP call goes through the retry wrapper (Lab 4.2, T3).

Covers spec `lab_4_2_resilience` AC-4.2-16 to AC-4.2-21 (DEC-220, DEC-225,
DEC-233, DEC-234, DEC-243..DEC-245). The team runs end to end with scripted
fake models; a fault is a transient error inserted in a model's script, so
the fake raises it where the real provider would.
"""

import http.server
import logging
import threading

import pytest
from mcp.shared.exceptions import McpError
from mcp.types import ErrorData

import agents.qa_agent
import llm_client
import tools.handlers
import tools.mcp_client
from agents.coder_agent import MAX_ITERATIONS, run_agent
from agents.qa_agent import QASettings, run_qa
from memory import SlidingWindowBuffer
from orchestration.error_handling import StructuredError, current_resilience
from orchestration.graph import run
from orchestration.run_log import NodeLine, read_log
from orchestration.telemetry import RunTelemetry
from tests.coder_helpers import approve_all, clean_evaluation, successful_task, unsuccessful_task
from tests.fakes import ScriptedChatModel
from tests.resilience_helpers import FakeTime, make_resilience, transient
from tests.test_pm_agent import REQUIREMENT, _spec_reply, _tasks_reply
from tests.test_qa_agent import (  # noqa: F401 (fixtures)
    LINKED_LIST, TAIL_APPEND, VALID_DRAFT, _draft_reply, _review_reply, _run_qa, coder_dir, settings, task,
)
from tests.test_tracing import MemoryTracer, meta
from tests.test_usage import FIX, RATES, _linked_list_draft, _usage
from tests.test_integration_loop import _task_draft


def _bug_evaluation() -> object:
    """Returns a self-evaluation of the linked list with one bug, so Reflect asks for an improvement."""
    reply = clean_evaluation(2, "call_eval_bug")
    reply.tool_calls[0]["args"]["E2"] = {
        "verdict": "bug",
        "evidence": "see bugs",
        "bugs": [{
            "kind": "logic_error",
            "location": "linked_list.py: LinkedList.insert",
            "evidence": "insert(1), insert(2) gives [1, 2]",
            "cause": "values go to the tail",
            "fix": "insert at index 0",
        }],
    }
    return reply


def _scripts() -> dict[str, list]:
    """Returns the scripts of a run that uses every LLM call site once at least.

    The first task is improved by Reflect, sent back once by the QA and
    approved at its second review; the second task is approved at once.

    Returns:
        The replies of the ``pm``, ``coder`` and ``qa`` models.
    """
    coder = successful_task(TAIL_APPEND, "linked_list.py")                              # 0-3: plan, ReACT
    coder += [_bug_evaluation()]                                                         # 4: evaluation
    coder += successful_task(TAIL_APPEND + "\n# checked\n", "linked_list.py")           # 5-8: improvement
    coder += [clean_evaluation(2, "call_eval_v1")]                                       # 9
    coder += successful_task(LINKED_LIST, "linked_list.py") + [clean_evaluation(2)]     # 10-14: correction
    coder += successful_task("X = 1\n", "file_2.py") + [clean_evaluation(1)]            # 15-19: task 2
    return {
        "pm": [_spec_reply(), _tasks_reply([_linked_list_draft(), _task_draft(2)])],
        "coder": coder,
        "qa": [_draft_reply(VALID_DRAFT, "draft_1"), _review_reply({"fixes": [{"failure": 0, "fix": FIX}]}),
               _draft_reply(VALID_DRAFT, "draft_2")],
    }


def _model(replies: list, faults: list[int]) -> ScriptedChatModel:
    """Returns a priced fake whose script has a transient error before each faulty position.

    Args:
        replies: The replies without faults.
        faults: Positions in ``replies`` that fail first; repeat one to fail it more times.

    Returns:
        The fake model.
    """
    script: list = []
    for k, reply in enumerate(replies):
        reply.usage_metadata = _usage(100, 10)
        script += [transient() for _ in range(faults.count(k))] + [reply]
    return ScriptedChatModel(script, model_name="model-a")


def _team(isolated_run, tmp_path, faults: dict[str, list[int]] | None = None):
    """Runs the whole team on the scripts of ``_scripts`` with some calls failing once.

    Args:
        isolated_run: Temporary Coder workspace.
        tmp_path: Pytest's temporary directory.
        faults: Model name to the script positions that fail first.

    Returns:
        The final state, the telemetry, the tracer and the models by name.
    """
    faults = faults or {}
    tmp_path.mkdir(parents=True, exist_ok=True)
    models ={name: _model(replies, faults.get(name, [])) for name, replies in _scripts().items()}
    telemetry = RunTelemetry(RATES)
    tracer = MemoryTracer()
    telemetry.callbacks.append(tracer)
    settings = QASettings(workspace_dir=tmp_path / "workspace_qa", model="fake", max_attempts=2, test_timeout=2)
    log = (tmp_path / "server.log").open("w")

    def review(task):
        """Runs the real QA on the first task and approves the second."""
        if task.task_id != "task_1":
            return approve_all(task)
        return run_qa(task, model=models["qa"], settings=settings, coder_dir=isolated_run, errlog=log)

    state = run(REQUIREMENT, pm_model=models["pm"], coder_model=models["coder"], qa_review=review,
                telemetry=telemetry)
    log.close()
    return state, telemetry, tracer, models


def _outcome(state) -> tuple:
    """Returns what a fault must not change: the error, each task's end and the code."""
    return state.error, [(t.task_id, t.status, t.reviews) for t in state.tasks], dict(state.code)


# --- AC-4.2-16 --------------------------------------------------------------


@pytest.mark.timeout(180)
@pytest.mark.parametrize("model, position, node", [
    ("pm", 0, "pm"), ("pm", 1, "pm"),
    ("coder", 0, "coder"), ("coder", 1, "coder"),
    ("coder", 4, "reflect"), ("coder", 6, "reflect"),
    ("qa", 0, "qa"), ("qa", 1, "qa"),
], ids=["pm-spec", "pm-tasks", "coder-plan", "coder-react", "reflect-evaluation", "reflect-improvement",
        "qa-tests", "qa-explanation"])
def test_ac_4_2_16_every_llm_call_retries(isolated_run, tmp_path, model, position, node):
    clean, _, _, clean_models = _team(isolated_run, tmp_path / "clean")

    state, _, tracer, models = _team(isolated_run, tmp_path / "faulty", {model: [position]})

    assert clean.error == ""
    assert _outcome(state) == _outcome(clean)
    assert len(models[model].calls) == len(clean_models[model].calls) + 1
    retried = [meta(span) for span in tracer.spans() if meta(span)["retries"]]
    assert [(m["node"], m["retries"]) for m in retried] == [(node, 1)]
    assert all("retries" in meta(span) for span in tracer.spans())


# --- AC-4.2-17 --------------------------------------------------------------


def test_ac_4_2_17_no_loop_replay(isolated_run, caplog):
    replies = successful_task('print("hello")\n', "app.py")
    clean = run_agent("Write app.py.", SlidingWindowBuffer(max_turns=5), ScriptedChatModel(list(replies)))
    model = ScriptedChatModel(replies[:3] + [transient(), transient()] + replies[3:])

    result = run_agent("Write app.py.", SlidingWindowBuffer(max_turns=5), model)

    assert result.status == clean.status == "success"
    assert result.iterations == clean.iterations == 3
    assert [s.model_dump() for s in result.steps] == [s.model_dump() for s in clean.steps]
    ids = [c["id"] for m in model.calls[-1] for c in getattr(m, "tool_calls", [])]
    assert len(ids) == len(set(ids)) == 2
    assert len(model.calls) == 1 + 3 + 2


def test_ac_4_2_17_limit_counts_answered_calls(isolated_run):
    replies = unsuccessful_task()
    script = replies[:1]
    for k, reply in enumerate(replies[1:]):
        script += [transient()] * (k % 3 == 0) + [reply]

    model = ScriptedChatModel(script)
    result = run_agent("Think.", SlidingWindowBuffer(max_turns=5), model)

    assert (result.status, result.iterations) == ("max_iterations", MAX_ITERATIONS)
    assert len(model.calls) == 1 + MAX_ITERATIONS + 4


# --- AC-4.2-18 --------------------------------------------------------------


class _Failing(http.server.BaseHTTPRequestHandler):
    """HTTP handler that answers 500 to every POST and counts the requests."""

    requests = 0

    def do_POST(self):  # noqa: N802 (the name is set by http.server)
        """Counts the request and answers 500."""
        type(self).requests += 1
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.send_response(500)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"error": {"message": "boom"}}')

    def log_message(self, *args):
        """Keeps the server quiet."""


def test_ac_4_2_18_client_has_no_own_retries(monkeypatch):
    server = http.server.HTTPServer(("127.0.0.1", 0), _Failing)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
    llm_client._cached_model.cache_clear()
    _Failing.requests = 0
    try:
        with pytest.raises(Exception):
            llm_client.get_chat_model("model-x").invoke("hi")
    finally:
        server.shutdown()
        llm_client._cached_model.cache_clear()

    assert _Failing.requests == 1


# --- AC-4.2-19 --------------------------------------------------------------


def test_ac_4_2_19_tool_retries(workspace, monkeypatch, caplog):
    real_write = tools.handlers.TOOL_HANDLERS["write_file"]
    failures = [OSError("disk busy"), OSError("disk busy")]

    def flaky_write(**kwargs):
        """Raises the scripted OSErrors, then writes for real."""
        if failures:
            raise failures.pop(0)
        return real_write(**kwargs)

    monkeypatch.setitem(tools.handlers.TOOL_HANDLERS, "write_file", flaky_write)
    runs = []
    real_run = tools.handlers.run_python
    monkeypatch.setattr(tools.handlers, "run_python", lambda **kw: runs.append(kw) or real_run(**kw))

    written = tools.handlers.dispatch_tool("write_file", {"path": "bad.py", "content": "raise SystemExit(3)\n"})
    executed = tools.handlers.dispatch_tool("exec_python", {"path": "bad.py"})

    assert "written successfully" in written.observation
    assert (workspace / "bad.py").exists()
    assert sum("write_file: retry" in m for m in caplog.messages) == 2
    assert len(runs) == 1
    assert executed.execution is not None and executed.execution.exit_code == 3
    assert "retry" not in " ".join(m for m in caplog.messages if "exec_python" in m)


def test_ac_4_2_19_tool_unexpected_error_retried(workspace, monkeypatch, caplog):
    calls = []

    def broken(**kwargs):
        """Fails with a generic exception on every call."""
        calls.append(kwargs)
        raise RuntimeError("forced failure")

    monkeypatch.setitem(tools.handlers.TOOL_HANDLERS, "read_file", broken)

    with caplog.at_level(logging.WARNING):
        outcome = tools.handlers.dispatch_tool("read_file", {"path": "x.py"})

    assert outcome.observation.startswith("Error: tool 'read_file' failed")
    assert "unknown" in outcome.observation
    assert len(calls) == 4
    assert sum("read_file: retry" in m for m in caplog.messages) == 3
    assert "read_file" not in current_resilience().breakers


async def test_ac_4_2_19_pytest_runs_once(task, settings, coder_dir, tmp_path, monkeypatch):
    (coder_dir / "linked_list.py").write_text(TAIL_APPEND)
    runs = []
    real = agents.qa_agent.run_pytest
    monkeypatch.setattr(agents.qa_agent, "run_pytest", lambda *a, **k: runs.append(a) or real(*a, **k))

    report = await _run_qa(task, ScriptedChatModel([_draft_reply(VALID_DRAFT)]), settings, coder_dir,
                           tmp_path / "server.log")

    assert report.approved is False and report.tests_failed > 0
    assert len(runs) == 1


# --- AC-4.2-20 --------------------------------------------------------------


def _mcp_down() -> McpError:
    """Returns the error of an MCP server that does not answer."""
    return McpError(ErrorData(code=-1, message="server did not answer"))


async def test_ac_4_2_20_mcp_read_retries(coder_dir, monkeypatch):
    real = tools.mcp_client._read_files
    attempts = []

    async def flaky(*args):
        """Fails the first attempt, then reads for real."""
        attempts.append(args)
        if len(attempts) == 1:
            raise _mcp_down()
        return await real(*args)

    monkeypatch.setattr(tools.mcp_client, "_read_files", flaky)
    fake = FakeTime()
    with make_resilience(fake).activate():
        files = await tools.mcp_client.read_multiple_files(["linked_list.py"], coder_dir)

    assert files.contents == {"linked_list.py": LINKED_LIST}
    assert len(attempts) == 2 and len(fake.sleeps) == 1


async def test_ac_4_2_20_mcp_breaker_opens(task, settings, coder_dir, tmp_path, monkeypatch):
    async def down(*args):
        """Always fails like a dead server."""
        raise _mcp_down()

    monkeypatch.setattr(tools.mcp_client, "_read_files", down)
    classes = []
    with make_resilience(FakeTime()).activate() as context:
        context.breaker("model-a")
        for k in range(4):
            with pytest.raises(StructuredError) as raised:  # DEC-246: the guard decides, not a QA issue
                await _run_qa(task, ScriptedChatModel([]), settings, coder_dir, tmp_path / f"s{k}.log")
            classes.append(raised.value.error_class)

    assert context.breaker("mcp").state == "open"
    assert context.breaker("model-a").state == "closed"
    assert classes == ["transient"] * 3 + ["circuit_open"]


# --- AC-4.2-21 --------------------------------------------------------------


@pytest.mark.timeout(120)
def test_ac_4_2_21_retries_visible(isolated_run, tmp_path):
    state, telemetry, tracer, models = _team(isolated_run, tmp_path, {"coder": [1, 1], "qa": [0]})

    spans = [meta(span) for span in tracer.spans()]
    retries = [(m["node"], m["retries"]) for m in spans if m["retries"]]
    assert retries == [("coder", 2), ("qa", 1)]
    lines = [line for line in read_log(tmp_path / "run_logs" / f"{telemetry.run_id}.jsonl")
             if isinstance(line, NodeLine)]
    assert [(line.node, line.retries) for line in lines] == [(m["node"], m["retries"]) for m in spans]
    answered = sum(len(m.calls) for m in models.values()) - 3
    assert len(telemetry.recorder.records) == answered
    assert state.error == ""
