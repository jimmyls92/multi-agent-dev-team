"""Tests that the telemetry never changes the result of a run (Lab 4.1, T5).

Covers spec `lab_4_1_tracing` AC-4.1-19, AC-4.1-20 and AC-4.1-21 (DEC-211).
The same run is made with the telemetry and without it, or with its outputs
broken, and the final states are compared.
"""

import logging
import time

import pytest

import orchestration.node_guard as node_guard
from langsmith import utils as ls_utils
from langsmith.utils import tracing_is_enabled
from main import _verdict
from orchestration.graph import run
from orchestration.telemetry import RunTelemetry
from tests.fakes import ScriptedChatModel
from tests.test_integration_loop import FakeQA, _pm, _task_draft, approved, failing, loop  # noqa: F401
from tests.test_pm_agent import REQUIREMENT
from tests.test_tracing import MemoryTracer
from tests.test_usage import RATES

VOLATILE_NOTES = ("Workspace:", "Run: time limit")


def _summary(state) -> dict:
    """Returns what a run decided, without what depends on the clock or on random ids.

    Args:
        state: Final state of a run.

    Returns:
        The tasks' outcome, the result, the code, the progress notes that
        are not about the clock or the workspace, and the messages' route.
    """
    return {
        "tasks": [(t.task_id, t.status, t.reviews, t.closed_reason) for t in state.tasks],
        "verdict": state.verdict(),
        "code": state.code,
        "progress": [n for n in state.progress if not n.startswith(VOLATILE_NOTES)],
        "messages": [(m.sender, m.receiver, m.intent) for m in state.messages],
    }


def _approved(monkeypatch):
    """Two tasks, both approved at the first review."""
    return FakeQA({}), (_task_draft(1), _task_draft(2))


def _looping(monkeypatch):
    """The first task is sent back once and then approved."""
    return FakeQA({"task_1": [failing, approved]}), (_task_draft(1), _task_draft(2))


def _review_limit(monkeypatch):
    """The first task never gets approved, with a review limit of 2."""
    monkeypatch.setenv("QA_MAX_ITERATIONS", "2")
    return FakeQA({"task_1": [failing]}), (_task_draft(1), _task_draft(2))


def _run(scenario, monkeypatch, telemetry=None, tracing_seen=None):
    """Runs a scenario and returns its final state.

    Args:
        scenario: Builds the fake QA and the PM's task drafts.
        monkeypatch: Pytest's monkeypatch fixture.
        telemetry: The run's telemetry; None makes the run's own.
        tracing_seen: When given, gets whether LangSmith tracing is enabled
            each time the QA is asked, from inside the run.

    Returns:
        The final state.
    """
    qa, drafts = scenario(monkeypatch)
    if tracing_seen is not None:
        review = qa

        async def qa(task):
            """Notes whether tracing is enabled here, then reviews as the fake QA does."""
            tracing_seen.append(tracing_is_enabled())
            return await review(task)

    return run(REQUIREMENT, pm_model=_pm(*drafts), coder_model=ScriptedChatModel([]), qa_review=qa, telemetry=telemetry)


@pytest.fixture(autouse=True)
def _no_langsmith_key(monkeypatch):
    """Starts every test with no LangSmith key and no tracing, and leaves LangSmith's cache clean."""
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    monkeypatch.delenv("LANGSMITH_TRACING", raising=False)
    ls_utils.get_env_var.cache_clear()
    yield
    ls_utils.get_env_var.cache_clear()


@pytest.mark.parametrize("tracing", [None, "true"], ids=["unset", "on-without-key"])
def test_ac_4_1_19_no_tracing_key(loop, monkeypatch, caplog, tmp_path, tracing):
    traced = RunTelemetry(RATES)
    traced.callbacks.append(MemoryTracer())
    expected = _summary(_run(_approved, monkeypatch, traced))
    if tracing:
        monkeypatch.setenv("LANGSMITH_TRACING", tracing)
    ls_utils.get_env_var.cache_clear()  # LangSmith caches the environment it reads
    caplog.set_level(logging.WARNING)
    caplog.clear()  # the first run warned too
    started = time.monotonic()

    seen = []

    state = _run(_approved, monkeypatch, tracing_seen=seen)

    assert _summary(state) == expected
    assert seen and not any(seen)  # LangSmith is off inside the run: nothing is sent, nothing retried
    off = [r for r in caplog.records if "tracing is off" in r.getMessage()]
    assert len(off) == 1 and off[0].levelno == logging.WARNING
    assert not [r for r in caplog.records if r.name.startswith("langsmith")]
    assert time.monotonic() - started < 10
    assert len(list((tmp_path / "cost_reports").glob("*.json"))) == 2
    assert len(list((tmp_path / "run_logs").glob("*.jsonl"))) == 2


def test_ac_4_1_20_unwritable_outputs(loop, monkeypatch, caplog, tmp_path):
    expected = _summary(_run(_review_limit, monkeypatch))
    blocker = tmp_path / "a_file"
    blocker.write_text("not a folder")
    monkeypatch.setenv("COST_REPORT_DIR", str(blocker / "cost_reports"))
    monkeypatch.setenv("RUN_LOG_DIR", str(blocker / "run_logs"))
    caplog.set_level(logging.WARNING)

    state = _run(_review_limit, monkeypatch)

    assert _summary(state) == expected and state.outcome == "partially_completed"
    assert _verdict(state) == _verdict(_run(_review_limit, monkeypatch))
    messages = " ".join(r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)
    assert str(blocker / "cost_reports") in messages
    assert str(blocker / "run_logs") in messages


@pytest.mark.parametrize("broken", ["_span_metadata", "_log_node"])
def test_ac_4_1_20_guard_telemetry_errors(loop, monkeypatch, caplog, broken):
    expected = _summary(_run(_looping, monkeypatch))

    def boom(*args, **kwargs):
        """Raises, as a metadata or log line that does not validate would.

        Raises:
            ValueError: Always.
        """
        raise ValueError("bad telemetry")

    monkeypatch.setattr(node_guard, broken, boom)
    caplog.set_level(logging.WARNING)

    state = _run(_looping, monkeypatch)

    assert _summary(state) == expected and not state.error
    assert any("bad telemetry" in r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)


@pytest.mark.parametrize("scenario", [_approved, _looping, _review_limit], ids=["two-task", "looping", "review-limit"])
def test_ac_4_1_21_same_result_with_and_without(loop, monkeypatch, scenario):
    telemetry = RunTelemetry(RATES)
    telemetry.callbacks.append(MemoryTracer())
    with_telemetry = _run(scenario, monkeypatch, telemetry)
    assert telemetry.recorder.records  # the instrumentation was on
    monkeypatch.setattr(RunTelemetry, "graph_config", lambda self, limit: {"recursion_limit": limit})
    monkeypatch.setattr(node_guard, "set_node_metadata", lambda metadata: None)
    monkeypatch.setattr(node_guard, "_log_node", lambda *args: None)

    without = _run(scenario, monkeypatch)

    assert _summary(without) == _summary(with_telemetry)
    assert without.verdict() == with_telemetry.verdict()
