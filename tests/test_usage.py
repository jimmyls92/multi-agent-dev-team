"""Tests of the usage recorder and the rate table (Lab 4.1, T1).

Covers spec `lab_4_1_tracing` AC-4.1-1 .. AC-4.1-6 (DEC-209, DEC-212, DEC-214,
DEC-215, DEC-216): the callback records each LLM call as it ends, no call of
the team graph escapes it, the cost comes from the configured rates, and an
invalid table stops the run. The first two run the whole team graph with
fake models; the rest feed the callback one response at a time.
"""

import json
import logging
import uuid

import pytest
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult

from agents.pm_agent import DEFAULT_PM_MODEL
from agents.qa_agent import DEFAULT_QA_MODEL, QASettings, run_qa
from orchestration.cost_report import CostReport, Totals
from orchestration.graph import run
from orchestration.llm_cache import ResponseCache
from orchestration.run_log import NodeLine
from orchestration.tracing import SpanMetadata
from orchestration.pricing import ModelRate, RateTable, RatesError, load_rates
from orchestration.telemetry import DEFAULT_RATES_FILE, RunTelemetry
from orchestration.workspace import REPO_ROOT
from orchestration.usage import UsageCallback, UsageRecorder
from tests.coder_helpers import approve_all, clean_evaluation, successful_task
from tests.fakes import ScriptedChatModel
from tests.test_integration_loop import _task_draft
from tests.test_pm_agent import REQUIREMENT, _spec_reply, _tasks_reply
from tests.test_qa_agent import LINKED_LIST, TAIL_APPEND, VALID_DRAFT, _draft_reply, _review_reply

FIX = "In insert, use self.items.insert(0, value) so new values go to the head."
RATES = RateTable(
    models={
        "model-a": ModelRate(prompt=2.0, cached_prompt=0.5, completion=8.0),
        "model-b": ModelRate(prompt=2.0, completion=8.0),
    },
    source="rates.json",
)


def _usage(prompt: int, completion: int, cached: int | None = None) -> dict:
    """Returns the ``usage_metadata`` of a response.

    Args:
        prompt: Prompt tokens, cached ones included.
        completion: Completion tokens.
        cached: Cached prompt tokens; None leaves the details out.

    Returns:
        The dict LangChain puts in ``AIMessage.usage_metadata``.
    """
    usage = {"input_tokens": prompt, "output_tokens": completion, "total_tokens": prompt + completion}
    if cached is not None:
        usage["input_token_details"] = {"cache_read": cached}
    return usage


def _call(callback: UsageCallback, model: str, usage, provider_cost=None, node: str = "qa") -> None:
    """Feeds the callback one finished model call.

    Args:
        callback: The callback under test.
        model: Model id the call reports (``ls_model_name``).
        usage: ``usage_metadata`` of the response, or None.
        provider_cost: Cost the provider reports, if any.
        node: Graph node the call runs under.
    """
    run_id = uuid.uuid4()
    callback.on_chat_model_start(
        {}, [[]], run_id=run_id,
        metadata={"langgraph_checkpoint_ns": f"{node}:abc|model:def", "ls_model_name": model},
    )
    meta = {"token_usage": {"cost": provider_cost}} if provider_cost is not None else {}
    message = AIMessage("ok", response_metadata=meta)
    message.usage_metadata = usage
    callback.on_llm_end(LLMResult(generations=[[ChatGeneration(message=message)]]), run_id=run_id)


@pytest.fixture
def callback() -> UsageCallback:
    """Returns a callback over a fresh recorder with the test rates."""
    return UsageCallback(UsageRecorder(RATES))


class ProbeModel(ScriptedChatModel):
    """Fake model that notes how many records exist each time it is called.

    Attributes:
        telemetry: The run's telemetry, read at every call.
        seen: Records held at the start of each call.
    """
    telemetry: RunTelemetry | None = None
    seen: list[int] = []

    def _generate(self, messages, *args, **kwargs):
        """Notes the record count and replays the next scripted reply.

        Args:
            messages: Messages sent to the model.
            *args: Passed on.
            **kwargs: Passed on.

        Returns:
            The chat result of the next scripted reply.
        """
        self.seen.append(len(self.telemetry.recorder.records))
        return super()._generate(messages, *args, **kwargs)


def _with_usage(replies: list[AIMessage]) -> list[AIMessage]:
    """Gives every scripted reply the same token counts, so each call is priced.

    Args:
        replies: Scripted replies.

    Returns:
        The same replies with ``usage_metadata``.
    """
    for reply in replies:
        reply.usage_metadata = _usage(100, 10)
    return replies


def _linked_list_draft() -> dict:
    """Returns the PM's draft of the linked-list task, as in the Lab 3.3 loop test."""
    return {
        "title": "Implement a linked list",
        "description": "Create linked_list.py with a LinkedList class: insert at the head, search and to_list.",
        "acceptance_criteria": [
            {"given": "an empty list", "when": "insert(5)", "then": "search(5) is True"},
            {"given": "a list built with insert(1) then insert(2)", "when": "insert(3)",
             "then": "to_list() is [3, 2, 1]"},
        ],
        "covers": ["REQ-1", "REQ-2", "REQ-3"],
        "files": ["linked_list.py"],
    }


def _team_run(
    isolated_run, tmp_path, qa_script: list[AIMessage], coder_script: list[AIMessage],
    telemetry: RunTelemetry | None = None, pm_cache: ResponseCache | None = None,
):
    """Runs the whole team on two tasks with fake models and a real QA for the first.

    Args:
        isolated_run: Temporary Coder workspace.
        tmp_path: Pytest's temporary directory.
        qa_script: Replies of the QA's test-writing model.
        coder_script: Replies of the Coder's model (ReACT and evaluation).
        telemetry: The run's telemetry; None makes one with the test rates.
        pm_cache: A response cache for the PM's model; None runs it without.

    Returns:
        The telemetry of the run and the models used (PM, Coder, QA).
    """
    telemetry = telemetry or RunTelemetry(RATES)

    def probe(replies, cache=None):
        """Returns a probe model that reads this run's telemetry."""
        return ProbeModel(_with_usage(replies), telemetry=telemetry, seen=[], model_name="model-a", cache=cache)

    pm = probe([_spec_reply(), _tasks_reply([_linked_list_draft(), _task_draft(2)])], pm_cache)
    coder = probe(coder_script)
    qa_model = probe(qa_script)
    settings = QASettings(workspace_dir=tmp_path / "workspace_qa", model="fake", max_attempts=2, test_timeout=2)
    log = (tmp_path / "server.log").open("w")

    def review(task):
        """Runs the real QA on the first task and approves the second."""
        if task.task_id != "task_1":
            return approve_all(task)
        return run_qa(task, model=qa_model, settings=settings, coder_dir=isolated_run, errlog=log)

    run(REQUIREMENT, pm_model=pm, coder_model=coder, qa_review=review, telemetry=telemetry)
    log.close()
    return telemetry, (pm, coder, qa_model)


def _two_task_run(isolated_run, tmp_path, telemetry=None, pm_cache=None):
    """Returns a run where both tasks are approved at the first review."""
    coder = successful_task(LINKED_LIST, "linked_list.py") + [clean_evaluation(2)]
    coder += successful_task("X = 1\n", "file_2.py") + [clean_evaluation(1)]
    return _team_run(isolated_run, tmp_path, [_draft_reply(VALID_DRAFT)], coder, telemetry, pm_cache)


def _looping_run(isolated_run, tmp_path, telemetry=None):
    """Returns a run where the QA sends the first task back once and then approves."""
    coder = successful_task(TAIL_APPEND, "linked_list.py") + [clean_evaluation(2)]
    coder += successful_task(LINKED_LIST, "linked_list.py") + [clean_evaluation(2)]
    coder += successful_task("X = 1\n", "file_2.py") + [clean_evaluation(1)]
    qa = [_draft_reply(VALID_DRAFT, "draft_1"), _review_reply({"fixes": [{"failure": 0, "fix": FIX}]}),
          _draft_reply(VALID_DRAFT, "draft_2")]
    return _team_run(isolated_run, tmp_path, qa, coder, telemetry)


@pytest.mark.timeout(120)
def test_ac_4_1_1_record_after_each_call(isolated_run, tmp_path):
    telemetry, models = _two_task_run(isolated_run, tmp_path)

    seen = sorted(n for model in models for n in model.seen)
    assert seen == list(range(len(telemetry.recorder.records)))
    first = telemetry.recorder.records[0]
    assert (first.agent_name, first.node, first.task_id, first.model) == ("pm", "pm", None, "model-a")
    assert (first.prompt_tokens, first.cached_tokens, first.completion_tokens) == (100, 0, 10)
    assert first.cost_usd == pytest.approx((100 * 2.0 + 10 * 8.0) / 1e6)


@pytest.mark.timeout(120)
@pytest.mark.parametrize("scenario", [_two_task_run, _looping_run])
def test_ac_4_1_2_all_calls_recorded(isolated_run, tmp_path, scenario):
    telemetry, models = scenario(isolated_run, tmp_path)

    invoked = sum(len(model.calls) for model in models)
    records = telemetry.recorder.records
    assert len(records) == invoked > 10
    assert {r.agent_name for r in records} == {"pm", "coder", "qa"}
    assert {r.node for r in records} == {"pm", "coder", "reflect", "qa"}
    assert {r.task_id for r in records if r.agent_name == "pm"} == {None}
    assert {r.task_id for r in records if r.agent_name != "pm"} == {"task_1", "task_2"}


def test_ac_4_1_3_cost_from_rates(callback, caplog):
    caplog.set_level(logging.WARNING)

    _call(callback, "model-a", _usage(1000, 500))
    _call(callback, "model-a", _usage(1000, 500, cached=400))
    _call(callback, "model-a", _usage(300, 0, cached=500))
    _call(callback, "model-b", _usage(1000, 500, cached=400))

    records = callback.recorder.records
    assert [r.cost_usd for r in records] == pytest.approx([0.006, 0.0054, 0.00015, 0.006])
    assert [r.cached_tokens for r in records] == [0, 400, 300, 400]
    assert all(r.priced for r in records)
    assert sum("cached tokens exceed" in m for m in caplog.messages) == 1


def test_ac_4_1_4_unpriced_or_missing_usage(callback, caplog):
    caplog.set_level(logging.WARNING)

    _call(callback, "model-z", _usage(1000, 500))
    _call(callback, "model-a", None)
    _call(callback, "model-a", {"input_tokens": "many", "output_tokens": 5})

    unpriced, no_usage, bad_usage = callback.recorder.records
    assert (unpriced.prompt_tokens, unpriced.completion_tokens) == (1000, 500)
    assert (unpriced.cost_usd, unpriced.priced, unpriced.usage_missing) == (0.0, False, False)
    for record in (no_usage, bad_usage):
        assert (record.prompt_tokens, record.completion_tokens, record.usage_missing) == (0, 0, True)
    assert any("model-z" in m and "rates.json" in m and "up to date" in m for m in caplog.messages)
    assert sum("model-a" in m and "usage" in m for m in caplog.messages) == 2


@pytest.mark.parametrize("rates, fragment", [
    ('{"model-a": {"prompt": -1, "completion": 8}}', "model-a.prompt"),
    ('{"model-a": {"prompt": 2}}', "model-a.completion"),
    ("{not json", "not valid JSON"),
])
def test_ac_4_1_5_invalid_rates(isolated_run, tmp_path, monkeypatch, rates, fragment):
    file = tmp_path / "bad_rates.json"
    file.write_text(rates)
    monkeypatch.setenv("RATES_FILE", str(file))
    pm, coder = ScriptedChatModel([]), ScriptedChatModel([])

    final = run(REQUIREMENT, pm_model=pm, coder_model=coder)

    assert "bad_rates.json" in final.error and fragment in final.error
    assert pm.calls == [] and coder.calls == []
    with pytest.raises(RatesError):
        load_rates(file)


def test_ac_4_1_5_rates_not_utf8(isolated_run, tmp_path, monkeypatch):
    file = tmp_path / "bad_rates.json"
    file.write_bytes(b'{"model-a": ' + bytes([0xFF, 0xFE]) + b"}")
    monkeypatch.setenv("RATES_FILE", str(file))
    pm, coder = ScriptedChatModel([]), ScriptedChatModel([])

    final = run(REQUIREMENT, pm_model=pm, coder_model=coder)

    assert "bad_rates.json" in final.error and pm.calls == [] and coder.calls == []


def test_ac_4_1_6_provider_cost(callback):
    _call(callback, "model-a", _usage(1000, 500), provider_cost=0.0071)
    _call(callback, "model-a", _usage(1000, 500))

    with_cost, without = callback.recorder.records
    assert with_cost.provider_cost_usd == 0.0071
    assert without.provider_cost_usd is None
    assert with_cost.cost_usd == without.cost_usd == pytest.approx(0.006)


def test_the_default_rate_file_prices_the_default_models():
    rates = load_rates(REPO_ROOT / DEFAULT_RATES_FILE)

    for model in (DEFAULT_PM_MODEL, DEFAULT_QA_MODEL, "openai/gpt-4.1-mini"):
        assert rates.cost(model, 1000, 0, 1000) > 0


@pytest.mark.timeout(120)
def test_ac_4_3_13_hit_counted_apart(isolated_run, tmp_path):
    cache = ResponseCache(tmp_path / "llm_cache", ttl=3600)
    _two_task_run(isolated_run, tmp_path, pm_cache=cache)

    telemetry, (pm, _, _) = _two_task_run(isolated_run, tmp_path, pm_cache=cache)

    assert pm.calls == []
    records = telemetry.recorder.records
    hits = [r for r in records if r.agent_name == "pm"]
    assert len(hits) == 2
    for record in hits:
        assert record.response_cache_hit
        assert (record.prompt_tokens, record.cached_tokens, record.completion_tokens) == (0, 0, 0)
        assert record.cost_usd == 0 and record.provider_cost_usd is None
    assert not any(r.response_cache_hit for r in records if r.agent_name != "pm")
    report = CostReport.model_validate_json(telemetry.cost_report_path().read_text(encoding="utf-8"))
    assert (report.agents["pm"].calls, report.agents["pm"].response_cache_hits) == (2, 2)
    assert report.agents["coder"].response_cache_hits == report.agents["qa"].response_cache_hits == 0
    assert report.total.response_cache_hits == 2
    assert report.total.calls == len(records)
    assert report.total.cost_usd == pytest.approx(sum(r.cost_usd for r in records))
    assert report.total.prompt_tokens == sum(r.prompt_tokens for r in records)
    lines = [json.loads(line) for line in telemetry.log.path.read_text(encoding="utf-8").splitlines()]
    nodes = [line for line in lines if line["event"] == "node"]
    assert [line["response_cache_hits"] for line in nodes if line["agent_name"] == "pm"] == [2]
    assert all(line["response_cache_hits"] == 0 for line in nodes if line["agent_name"] != "pm")
    for model in (Totals, NodeLine, SpanMetadata):
        assert "response_cache_hits" in model.model_fields
        assert "cached" not in model.model_fields
