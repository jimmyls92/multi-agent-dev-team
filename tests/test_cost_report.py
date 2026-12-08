"""Tests of the cost report written at the end of every run (Lab 4.1, T2).

Covers spec `lab_4_1_tracing` AC-4.1-7, AC-4.1-8, AC-4.1-9 and AC-4.1-27
(DEC-212, DEC-213, DEC-218, DEC-219). Runs use fake models whose replies carry
token counts, and the report is read back from its file with its own Pydantic
model, so a test fails if the file and the model disagree.
"""

import math
import time

import pytest

import agents.coder_agent as coder_agent
from orchestration import workspace
from orchestration.cost_report import CostReport, _totals
from orchestration.usage import UsageRecord
from orchestration.graph import run
from orchestration.telemetry import RunTelemetry
from tests.coder_helpers import clean_evaluation, successful_task
from tests.fakes import ScriptedChatModel, provider_down
from tests.test_integration_loop import FakeQA, _pm, _task_draft, approved, failing, loop  # noqa: F401
from tests.test_pm_agent import REQUIREMENT, _spec_reply, _tasks_reply
from tests.test_usage import RATES, _looping_run, _two_task_run, _with_usage

AGENT_FIELDS = ("calls", "prompt_tokens", "completion_tokens", "cached_tokens", "total_tokens", "cost_usd")


@pytest.fixture
def report_dir(tmp_path, monkeypatch):
    """Points the report at a temporary folder and returns it."""
    folder = tmp_path / "cost_reports"
    monkeypatch.setenv("COST_REPORT_DIR", str(folder))
    return folder


def _read(report_dir, run_id: str | None = None) -> CostReport:
    """Returns the report the run left in the folder, read with its model.

    Args:
        report_dir: Folder the run wrote to.
        run_id: Run to read; None reads the only report in the folder.

    Returns:
        The validated report.
    """
    files = [report_dir / f"{run_id}.json"] if run_id else list(report_dir.glob("*.json"))
    assert len(files) == 1 and files[0].exists()
    return CostReport.model_validate_json(files[0].read_text(encoding="utf-8"))


@pytest.mark.timeout(120)
def test_ac_4_1_7_cost_report_written(isolated_run, tmp_path, report_dir):
    telemetry, _ = _two_task_run(isolated_run, tmp_path)

    report = _read(report_dir, telemetry.run_id)

    assert report.run_id == telemetry.run_id
    assert set(report.agents) == {"pm", "coder", "qa"}
    for totals in [*report.agents.values(), report.total]:
        assert all(getattr(totals, field) >= 0 for field in AGENT_FIELDS)
        assert totals.provider_cost_usd is None
    assert (report.result, report.reason) == ("success", "")
    assert set(report.rates) == {"model-a"} and report.rates["model-a"].prompt == 2.0
    assert report.unpriced_calls == [] and report.usage_missing_calls == []
    assert len(report.records) == len(telemetry.recorder.records)
    first = report.records[0]
    assert (first.agent_name, first.node, first.task_id, first.model, first.priced) == ("pm", "pm", None, "model-a", True)


@pytest.mark.timeout(120)
def test_ac_4_1_9_totals_reconcile(isolated_run, tmp_path, report_dir):
    telemetry, models = _looping_run(isolated_run, tmp_path)

    report = _read(report_dir, telemetry.run_id)

    assert len(report.records) == sum(len(model.calls) for model in models)
    assert report.records == telemetry.recorder.records
    for name, totals in report.agents.items():
        mine = [r for r in report.records if r.agent_name == name]
        assert totals.calls == len(mine)
        assert totals.prompt_tokens == sum(r.prompt_tokens for r in mine)
        assert totals.cost_usd == pytest.approx(sum(r.cost_usd for r in mine))
    for field in ("calls", "prompt_tokens", "completion_tokens", "cached_tokens", "total_tokens"):
        assert getattr(report.total, field) == sum(getattr(t, field) for t in report.agents.values())
    assert report.total.cost_usd == pytest.approx(sum(t.cost_usd for t in report.agents.values()))
    for totals in [*report.agents.values(), report.total]:
        assert totals.total_tokens == totals.prompt_tokens + totals.completion_tokens


@pytest.mark.timeout(120)
def test_ac_4_1_27_report_per_task(isolated_run, report_dir, monkeypatch):
    monkeypatch.setenv("QA_MAX_ITERATIONS", "2")
    telemetry = RunTelemetry(RATES)
    drafts = [_task_draft(1), _task_draft(2)]
    pm = ScriptedChatModel(_with_usage([_spec_reply(), _tasks_reply(drafts)]), model_name="model-a")
    passes = []
    for task in (1, 1, 2, 2):
        passes += successful_task("X = 1\n", f"file_{task}.py") + [clean_evaluation(1)]
    coder = ScriptedChatModel(_with_usage(passes), model_name="model-a")
    qa = FakeQA({"task_1": [failing, approved], "task_2": [failing]})

    final = run(REQUIREMENT, pm_model=pm, coder_model=coder, qa_review=qa, telemetry=telemetry)

    report = _read(report_dir, telemetry.run_id)
    assert [(t.task_id, t.status, t.reviews) for t in report.tasks] == [("task_1", "done", 2), ("task_2", "failed", 2)]
    assert [t.closed_reason for t in report.tasks] == ["", final.tasks[1].closed_reason] and report.tasks[1].closed_reason
    for task in report.tasks:
        mine = [r for r in report.records if r.task_id == task.task_id]
        assert mine and task.prompt_tokens == sum(r.prompt_tokens for r in mine)
        assert task.completion_tokens == sum(r.completion_tokens for r in mine)
        assert task.total_tokens == task.prompt_tokens + task.completion_tokens
        assert task.cost_usd == pytest.approx(sum(r.cost_usd for r in mine))
    pm_records = [r for r in report.records if r.task_id is None]
    assert [r.agent_name for r in pm_records] == ["pm", "pm"]
    assert report.no_task.total_tokens == sum(r.prompt_tokens + r.completion_tokens for r in pm_records)
    parts = [*report.tasks, report.no_task]
    assert sum(p.total_tokens for p in parts) == report.total.total_tokens
    assert sum(p.cost_usd for p in parts) == pytest.approx(report.total.cost_usd)


def test_ac_4_1_9_costs_add_without_float_drift():
    records = [
        UsageRecord(agent_name=agent, node=agent, model="m", cost_usd=cost, provider_cost_usd=cost)
        for agent, cost in (("pm", 0.1), ("coder", 0.2), ("qa", 0.3))
    ]

    total = _totals(records)
    parts = [_totals([r]) for r in records]

    assert total.cost_usd == 0.6 and total.provider_cost_usd == 0.6
    assert math.fsum(p.cost_usd for p in parts) == total.cost_usd


def _review_limit(loop, monkeypatch):
    """Runs a task the QA never approves, with a review limit of 2."""
    monkeypatch.setenv("QA_MAX_ITERATIONS", "2")
    pm = _pm(_task_draft(1))
    return run(REQUIREMENT, pm_model=pm, coder_model=ScriptedChatModel([]), qa_review=FakeQA({"task_1": [failing]})), pm


def _out_of_time(loop, monkeypatch):
    """Runs a task whose first pass outlasts the run's time limit."""
    monkeypatch.setenv("RUN_TIMEOUT", "1")
    real_pass = loop.__call__

    def slow(prompt, window, model=None):
        """Runs the fake pass; the first one takes 2 s."""
        if not loop.prompts:
            time.sleep(2)
        return real_pass(prompt, window, model)

    monkeypatch.setattr(coder_agent, "run_agent", slow)
    pm = _pm(_task_draft(1), _task_draft(2))
    return run(REQUIREMENT, pm_model=pm, coder_model=ScriptedChatModel([]), qa_review=FakeQA({})), pm


def _pm_fails(loop, monkeypatch):
    """Runs a PM whose model raises."""
    pm = ScriptedChatModel(provider_down("PM down"))
    return run(REQUIREMENT, pm_model=pm, coder_model=ScriptedChatModel([]), qa_review=FakeQA({})), pm


def _invalid_settings(loop, monkeypatch):
    """Runs with a review limit that is not valid, so the run stops before the graph."""
    monkeypatch.setenv("QA_MAX_ITERATIONS", "0")
    pm = ScriptedChatModel([])
    return run(REQUIREMENT, pm_model=pm, coder_model=ScriptedChatModel([])), pm


def _invalid_rates(loop, monkeypatch):
    """Runs with a rate file that is not valid JSON."""
    path = loop.workspace.parent / "bad_rates.json"
    path.write_text("{not json")
    monkeypatch.setenv("RATES_FILE", str(path))
    pm = ScriptedChatModel([])
    return run(REQUIREMENT, pm_model=pm, coder_model=ScriptedChatModel([])), pm


def _unarchivable(loop, monkeypatch):
    """Runs when the previous files of the workspace cannot be archived."""
    def broken(*args, **kwargs):
        """Raises, as a read-only workspace would.

        Raises:
            OSError: Always.
        """
        raise OSError("read-only")

    monkeypatch.setattr(workspace, "archive_workspace", broken)
    pm = ScriptedChatModel([])
    return run(REQUIREMENT, pm_model=pm, coder_model=ScriptedChatModel([]), qa_review=FakeQA({})), pm


@pytest.mark.parametrize("scenario, result, fragment", [
    (_review_limit, "partially_completed", "task_1 not approved"),
    (_out_of_time, "partially_completed", "not approved"),
    (_pm_fails, "error", "PM down"),
    (_invalid_settings, "error", "QA_MAX_ITERATIONS"),
    (_invalid_rates, "error", "bad_rates.json"),
    (_unarchivable, "error", "cannot archive"),
], ids=["review-limit", "out-of-time", "pm-fails", "invalid-settings", "invalid-rates", "unarchivable"])
def test_ac_4_1_8_report_on_every_outcome(loop, report_dir, monkeypatch, scenario, result, fragment):
    final, pm = scenario(loop, monkeypatch)

    report = _read(report_dir)

    assert report.result == result and fragment in report.reason
    assert report.result == ("error" if final.error else final.outcome)
    assert len(report.records) == (len(pm.calls) if scenario in (_review_limit, _out_of_time) else 0)
    assert report.total.calls == len(report.records)
