"""Tests of the response cache on disk (Lab 4.3, DEC-224, DEC-258, DEC-260).

The cache lives in ``tmp_path`` and its clock is patched, so no test waits
or touches the real ``CACHE_DIR``.
"""

import asyncio
import json
import logging
import os
import uuid
from pathlib import Path

import chromadb
import pytest
from langchain_core.messages import AIMessage
from pydantic import BaseModel

import agents.coder_agent
import agents.coder_reflection
import agents.pm_agent
import llm_client
import memory
from agents.coder_agent import make_plan, run_agent
from agents.llm_helpers import structured_call
from agents.qa_agent import load_qa_settings
from memory import SlidingWindowBuffer
from orchestration import llm_cache
from orchestration.error_handling import (
    FAILURE_THRESHOLD,
    StructuredError,
    call_model,
    call_resilient,
    current_resilience,
)
from orchestration.llm_cache import ResponseCache
from orchestration.settings import RoleModels, load_cache_settings, load_role_models
from orchestration.state import ProjectState
from orchestration.workspace import REPO_ROOT
from tests.coder_helpers import successful_task
from tests.conftest import HashEmbedding
from tests.fakes import ScriptedChatModel, tool_call_reply
from tests.test_integration_loop import loop  # noqa: F401 (fixture)

TOOL = {"type": "function", "function": {"name": "write_file", "parameters": {"type": "object"}}}


@pytest.fixture
def clock(monkeypatch):
    """Returns a settable wall clock that the cache reads.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.

    Returns:
        A one-item list; ``clock[0]`` is the current time in seconds.
    """
    now = [1000.0]
    monkeypatch.setattr(llm_cache, "wall_clock", lambda: now[0])
    return now


def _entries(folder: Path) -> list[Path]:
    """Returns the entry files of a cache folder.

    Args:
        folder: The cache folder.

    Returns:
        The ``.json`` files in it, sorted; empty when the folder is missing.
    """
    return sorted(folder.glob("*.json")) if folder.exists() else []


def _model(cache: ResponseCache, replies: list, model_name: str = "fake-model") -> ScriptedChatModel:
    """Returns a scripted fake that consults the cache.

    Args:
        cache: The cache under test.
        replies: The fake's scripted replies.
        model_name: Model id, part of the cache key.

    Returns:
        The fake model.
    """
    return ScriptedChatModel(replies, cache=cache, model_name=model_name)


@pytest.mark.parametrize("age", [59, 60])
def test_ac_4_3_1_hit_within_ttl(tmp_path, clock, age):
    cache = ResponseCache(tmp_path / "cache", ttl=60)
    model = _model(cache, [AIMessage("first")])
    assert model.invoke("hi").content == "first"
    clock[0] += age

    again = model.invoke("hi")

    assert again.content == "first"
    assert len(model.calls) == 1
    assert len(_entries(tmp_path / "cache")) == 1


def test_ac_4_3_1_tool_calls_survive_the_disk(tmp_path, clock):
    cache = ResponseCache(tmp_path / "cache", ttl=60)
    call = {"name": "write_file", "args": {"path": "a.py", "content": "x = 1\n"}, "id": "call_1"}
    model = _model(cache, [AIMessage("", tool_calls=[call])])
    model.invoke("hi")

    again = ResponseCache(tmp_path / "cache", ttl=60)  # a new process reads the same folder
    reply = _model(again, []).invoke("hi")

    assert reply.tool_calls == [{**call, "type": "tool_call"}]


def test_ac_4_3_2_expired_entry_not_used(tmp_path, clock):
    cache = ResponseCache(tmp_path / "cache", ttl=60)
    model = _model(cache, [AIMessage("first"), AIMessage("second")])
    model.invoke("hi")
    clock[0] += 61

    again = model.invoke("hi")

    assert again.content == "second"
    assert len(model.calls) == 2
    [entry] = _entries(tmp_path / "cache")
    assert json.loads(entry.read_text(encoding="utf-8"))["saved_at"] == 1061.0


def test_ac_4_3_2_future_time_is_expired(tmp_path, clock):
    cache = ResponseCache(tmp_path / "cache", ttl=60)
    model = _model(cache, [AIMessage("first"), AIMessage("second")])
    model.invoke("hi")
    clock[0] -= 10

    assert model.invoke("hi").content == "second"


@pytest.mark.parametrize("change", ["message", "model", "tools"])
def test_ac_4_3_3_different_request_misses(tmp_path, clock, change):
    cache = ResponseCache(tmp_path / "cache", ttl=60)
    _model(cache, [AIMessage("first")]).invoke("hi")
    other = _model(cache, [AIMessage("second")], model_name="other-model" if change == "model" else "fake-model")

    if change == "message":
        reply = other.invoke("bye")
    elif change == "tools":
        reply = other.bind(tools=[TOOL]).invoke("hi")
    else:
        reply = other.invoke("hi")

    assert reply.content == "second"
    assert len(other.calls) == 1


def test_ac_4_3_4_ttl_zero_turns_cache_off(tmp_path, clock):
    settings = load_cache_settings({"CACHE_TTL": "0", "CACHE_DIR": str(tmp_path / "cache")})
    cache = ResponseCache(settings.folder, ttl=settings.ttl)
    model = _model(cache, [AIMessage("first"), AIMessage("second")])

    model.invoke("hi")
    again = model.invoke("hi")

    assert again.content == "second"
    assert _entries(tmp_path / "cache") == []


def test_ac_4_3_4_ttl_setting_default_and_folder():
    settings = load_cache_settings({})

    assert settings.ttl == 3600
    assert settings.folder == Path(".llm_cache")


@pytest.mark.parametrize("raw", ["-1", "abc"])
def test_ac_4_3_4_bad_ttl_stops_the_start(raw):
    with pytest.raises(ValueError, match="CACHE_TTL"):
        load_cache_settings({"CACHE_TTL": raw})


@pytest.mark.parametrize("raw", ["-1", "abc"])
def test_ac_4_3_4_bad_ttl_stops_the_run_before_any_call(loop, monkeypatch, raw):
    from orchestration.graph import run
    from tests.test_pm_agent import REQUIREMENT

    monkeypatch.setenv("CACHE_TTL", raw)
    pm = ScriptedChatModel([])

    final = run(REQUIREMENT, pm_model=pm, coder_model=ScriptedChatModel([]))

    assert final.error.startswith("Settings:")
    assert "CACHE_TTL" in final.error
    assert pm.calls == []
    assert final.tasks == []


@pytest.mark.parametrize("broken", ["{not json", '{"saved_at": 1000.0}'])
def test_ac_4_3_5_broken_entry(tmp_path, clock, caplog, broken):
    cache = ResponseCache(tmp_path / "cache", ttl=60)
    model = _model(cache, [AIMessage("first"), AIMessage("second")])
    model.invoke("hi")
    [entry] = _entries(tmp_path / "cache")
    entry.write_text(broken, encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="orchestration.llm_cache"):
        reply = model.invoke("hi")

    assert reply.content == "second"
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert entry.name in warnings[0].getMessage()
    assert json.loads(entry.read_text(encoding="utf-8"))["saved_at"] == 1000.0
    assert _model(cache, []).invoke("hi").content == "second"


def test_ac_4_3_6_failure_not_stored(tmp_path, clock):
    cache = ResponseCache(tmp_path / "cache", ttl=60)
    model = _model(cache, [RuntimeError("boom"), AIMessage("answer")])

    reply = call_resilient("fake-model", lambda: model.invoke("hi"))

    assert reply.content == "answer"
    assert len(_entries(tmp_path / "cache")) == 1
    assert model.invoke("hi").content == "answer"
    assert len(model.calls) == 2


def test_clear_removes_entries_only(tmp_path, clock):
    folder = tmp_path / "cache"
    cache = ResponseCache(folder, ttl=60)
    _model(cache, [AIMessage("first")]).invoke("hi")
    (folder / "notes.txt").write_text("keep", encoding="utf-8")

    cache.clear()

    assert _entries(folder) == []
    assert (folder / "notes.txt").exists()


class Answer(BaseModel):
    """Small schema for a structured call through the cache."""
    value: int


def test_ac_4_3_7_hit_replays_structured_call(tmp_path, clock):
    cache = ResponseCache(tmp_path / "cache", ttl=60)
    first = _model(cache, [tool_call_reply("Answer", {"value": 7})])
    assert structured_call(first, Answer, "Answer.", "What is the value?", step="test") == Answer(value=7)

    again = _model(cache, [])
    result = structured_call(again, Answer, "Answer.", "What is the value?", step="test")

    assert result == Answer(value=7)
    assert again.calls == []


def test_ac_4_3_7_hit_still_runs_the_tools(isolated_run, tmp_path, clock, monkeypatch):
    cache = ResponseCache(tmp_path / "cache", ttl=60)
    task = "Create app.py that prints hello."
    first = _model(cache, successful_task())
    assert run_agent(task, SlidingWindowBuffer(), first).status == "success"
    script = isolated_run / "app.py"
    script.unlink()
    # The same requirement in a fresh session: no memories, an empty window.
    monkeypatch.setattr(memory, "_collection", chromadb.EphemeralClient().get_or_create_collection(
        f"test-{uuid.uuid4().hex}", embedding_function=HashEmbedding()
    ))

    again = _model(cache, [])
    result = run_agent(task, SlidingWindowBuffer(), again)

    assert again.calls == []
    assert result.status == "success"
    assert script.read_text(encoding="utf-8") == 'print("hello")\n'
    assert "hello" in result.result


def test_ac_4_3_8_configured_models_use_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test-not-a-real-key")
    monkeypatch.setenv("CACHE_TTL", "60")
    monkeypatch.setenv("CACHE_DIR", str(tmp_path / "cache"))
    roles = load_role_models({})

    for model_id in (roles.pm, roles.coder, roles.evaluation, roles.qa):
        model = llm_client.get_chat_model(model_id)
        assert isinstance(model.cache, ResponseCache)
        assert model.cache.ttl == 60
        assert model.cache.folder == tmp_path / "cache"

    monkeypatch.setenv("CACHE_TTL", "120")
    assert llm_client.get_chat_model(roles.pm).cache.ttl == 120
    monkeypatch.setenv("CACHE_DIR", "my_cache")
    assert llm_client.get_chat_model(roles.pm).cache.folder == REPO_ROOT / "my_cache"
    monkeypatch.setenv("CACHE_TTL", "0")
    assert llm_client.get_chat_model(roles.pm).cache is False


def test_ac_4_3_8_tests_run_with_the_cache_off():
    assert load_cache_settings(os.environ).ttl == 0


def test_ac_4_3_9_role_models_defaults():
    roles = load_role_models({})

    assert roles == RoleModels(
        pm="openai/gpt-5.4",
        coder="openai/gpt-5.4-mini",
        evaluation="openai/gpt-5.4-mini",
        qa="anthropic/claude-haiku-5.5",
    )
    rates = json.loads(Path("docs/rates.json").read_text(encoding="utf-8"))
    price = {role: rates[getattr(roles, role)]["prompt"] for role in ("pm", "coder", "evaluation", "qa")}
    assert price["pm"] > max(price["coder"], price["evaluation"], price["qa"])
    example = Path(".env.example").read_text(encoding="utf-8")
    for variable, model_id in (("PM_MODEL", roles.pm), ("LLM_MODEL", roles.coder),
                               ("EVALUATION_MODEL", roles.evaluation), ("QA_MODEL", roles.qa)):
        assert f"{variable}={model_id}\n" in example


@pytest.mark.parametrize("variable, field", [
    ("PM_MODEL", "pm"), ("LLM_MODEL", "coder"), ("EVALUATION_MODEL", "evaluation"), ("QA_MODEL", "qa"),
])
def test_ac_4_3_9_each_variable_overrides_its_role_only(variable, field):
    defaults = load_role_models({})

    roles = load_role_models({variable: "vendor/other-model"})

    assert getattr(roles, field) == "vendor/other-model"
    assert roles.model_copy(update={field: getattr(defaults, field)}) == defaults
    with pytest.raises(ValueError, match=variable):
        load_role_models({variable: "  "})


def test_ac_4_3_9_agents_ask_for_their_role_model(isolated_run, monkeypatch):
    monkeypatch.setenv("PM_MODEL", "vendor/pm")
    monkeypatch.setenv("LLM_MODEL", "vendor/coder")
    monkeypatch.setenv("EVALUATION_MODEL", "vendor/evaluation")
    asked = []

    def record(model_id):
        """Records the model id asked for and stops the agent there."""
        asked.append(model_id)
        raise RuntimeError("stop here")

    monkeypatch.setattr(agents.pm_agent, "get_chat_model", record)
    monkeypatch.setattr(agents.coder_agent, "get_chat_model", record)
    agents.pm_agent.make_pm_node()(ProjectState(requirement="Print hello."))
    with pytest.raises(RuntimeError):
        make_plan("Print hello.", SlidingWindowBuffer())
    with pytest.raises(RuntimeError):
        agents.coder_reflection.evaluation_model()
    qa = load_qa_settings({"QA_MODEL": "vendor/qa"}, exec_timeout=10, coder_dir=isolated_run)

    assert asked == ["vendor/pm", "vendor/coder", "vendor/evaluation"]
    assert qa.model == "vendor/qa"


def _open_breaker(key: str = "fake-model"):
    """Opens the breaker of a key in the default run context and returns it.

    Args:
        key: The model id.

    Returns:
        The breaker, open, with its cool-down just started.
    """
    breaker = current_resilience().breaker(key)
    for _ in range(FAILURE_THRESHOLD):
        breaker.record_failure("transient", "provider down")
    assert breaker.state == "open"
    return breaker


def test_ac_4_3_11_open_breaker_returns_cache(tmp_path, clock, caplog):
    cache = ResponseCache(tmp_path / "cache", ttl=60)
    structured_call(_model(cache, [tool_call_reply("Answer", {"value": 7})]), Answer, "Answer.", "Value?", step="test")
    breaker = _open_breaker()
    again = _model(cache, [])

    with caplog.at_level(logging.WARNING):
        result = structured_call(again, Answer, "Answer.", "Value?", step="test")

    assert result == Answer(value=7)
    assert again.calls == []
    assert breaker.state == "open"
    assert breaker.failures == 0
    assert any("answered from the response cache" in r.getMessage() for r in caplog.records)


def test_ac_4_3_11_open_breaker_plan_from_cache(isolated_run, tmp_path, clock):
    cache = ResponseCache(tmp_path / "cache", ttl=60)
    plan = make_plan("Print hello.", SlidingWindowBuffer(), _model(cache, successful_task()[:1]))
    _open_breaker()
    again = _model(cache, [])

    assert make_plan("Print hello.", SlidingWindowBuffer(), again) == plan
    assert again.calls == []


@pytest.mark.parametrize("entry", ["none", "expired"])
def test_ac_4_3_12_open_breaker_without_entry(tmp_path, clock, entry):
    cache = ResponseCache(tmp_path / "cache", ttl=60)
    if entry == "expired":
        structured_call(_model(cache, [tool_call_reply("Answer", {"value": 7})]), Answer, "Answer.", "Value?", step="test")
        clock[0] += 61
    _open_breaker()
    again = _model(cache, [])

    with pytest.raises(StructuredError) as raised:
        structured_call(again, Answer, "Answer.", "Value?", step="test")

    assert raised.value.error_class == "circuit_open"
    assert again.calls == []
    assert _entries(tmp_path / "cache") == []  # nothing stored; an expired entry is removed (DEC-271)


def test_ac_4_3_12_open_breaker_plan_without_entry(isolated_run, tmp_path, clock):
    _open_breaker()
    model = _model(ResponseCache(tmp_path / "cache", ttl=60), [])

    with pytest.raises(StructuredError) as raised:
        make_plan("Print hello.", SlidingWindowBuffer(), model)

    assert raised.value.error_class == "circuit_open"
    assert model.calls == []


def test_ac_4_3_12_cache_off_never_tries(tmp_path, clock):
    _open_breaker()
    model = _model(False, [AIMessage("from the network")])

    with pytest.raises(StructuredError):
        call_model(model, lambda: model.invoke("hi"))

    assert model.calls == []


def test_dec_264_hit_tells_the_breaker_nothing(tmp_path, clock):
    cache = ResponseCache(tmp_path / "cache", ttl=60)
    model = _model(cache, [AIMessage("first")])
    call_model(model, lambda: model.invoke("hi"))
    breaker = current_resilience().breaker("fake-model")
    breaker.record_failure("transient", "provider down")
    breaker.record_failure("transient", "provider down")

    call_model(model, lambda: model.invoke("hi"))
    assert breaker.failures == 2

    breaker.record_failure("transient", "provider down")
    breaker.clock = lambda: breaker.opened_at + breaker.cooldown  # the cool-down is over
    call_model(model, lambda: model.invoke("hi"))
    assert breaker.state == "half_open"
    assert len(model.calls) == 1


def test_ac_4_3_21_fresh_answers_skip_and_replace_the_entry(tmp_path, clock):
    cache = ResponseCache(tmp_path / "cache", ttl=60)
    model = _model(cache, [AIMessage("rejected"), AIMessage("better")])
    assert model.invoke("hi").content == "rejected"

    with llm_cache.fresh_answers():
        again = model.invoke("hi")

    assert again.content == "better"
    assert len(model.calls) == 2
    assert model.invoke("hi").content == "better"
    assert len(model.calls) == 2


def test_ac_4_3_21_qa_retry_asks_the_model_again(loop, tmp_path, clock):
    from orchestration.graph import run
    from tests.test_integration_loop import _pm, _task_draft, approved, qa_broken
    from tests.test_pm_agent import REQUIREMENT

    cache = ResponseCache(tmp_path / "cache", ttl=60)
    model = _model(cache, [AIMessage("broken"), AIMessage("good")])

    async def review(task):
        """Asks the cached model about task_1 from a worker thread, as ``run_qa`` does.

        A ``broken`` answer is a QA failure.
        """
        if task.task_id != "task_1":
            return approved(task.task_id)
        answer = (await asyncio.to_thread(model.invoke, f"Review {task.task_id}")).content
        return approved(task.task_id) if answer == "good" else qa_broken(task.task_id)

    final = run(REQUIREMENT, pm_model=_pm(_task_draft(1)), coder_model=ScriptedChatModel([]), qa_review=review)

    assert len(model.calls) == 2
    assert (final.tasks[0].status, final.tasks[0].reviews) == ("done", 1)


def test_ac_4_3_22_expired_entry_removed_on_lookup(tmp_path, clock):
    cache = ResponseCache(tmp_path / "cache", ttl=60)
    model = _model(cache, [AIMessage("old"), AIMessage("other")])
    model.invoke("hi")
    [expired] = _entries(tmp_path / "cache")
    clock[0] += 30
    model.invoke("other question")
    [fresh] = [entry for entry in _entries(tmp_path / "cache") if entry != expired]
    clock[0] += 31

    with llm_cache.cache_only(), pytest.raises(llm_cache.CacheMiss):
        model.invoke("hi")

    assert not expired.exists()
    assert fresh.exists()
    assert _model(cache, []).invoke("other question").content == "other"


def test_ac_4_3_22_clear_removes_leftover_temporary_files(tmp_path, clock):
    cache = ResponseCache(tmp_path / "cache", ttl=60)
    _model(cache, [AIMessage("first")]).invoke("hi")
    leftover = tmp_path / "cache" / "abc123.tmp"
    leftover.write_text("half", encoding="utf-8")
    other = tmp_path / "cache" / "notes.txt"
    other.write_text("keep", encoding="utf-8")

    cache.clear()

    assert _entries(tmp_path / "cache") == []
    assert not leftover.exists()
    assert other.exists()


@pytest.mark.parametrize("env, note", [
    ({"CACHE_TTL": "0"}, "Response cache: off (CACHE_TTL=0)."),
    ({"CACHE_TTL": "120", "CACHE_DIR": "my_cache"}, "Response cache: on, TTL 120 s, folder my_cache."),
])
def test_ac_4_3_23_run_states_the_cache_at_start(loop, monkeypatch, caplog, env, note):
    from orchestration.graph import run
    from tests.test_pm_agent import REQUIREMENT

    for name, value in env.items():
        monkeypatch.setenv(name, value)

    with caplog.at_level(logging.INFO, logger="orchestration.graph"):
        final = run(REQUIREMENT, pm_model=ScriptedChatModel([]), coder_model=ScriptedChatModel([]))

    assert note in final.progress
    assert note in [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
