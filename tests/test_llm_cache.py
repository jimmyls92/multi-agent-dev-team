"""Tests of the response cache on disk (Lab 4.3, DEC-224, DEC-258, DEC-260).

The cache lives in ``tmp_path`` and its clock is patched, so no test waits
or touches the real ``CACHE_DIR``.
"""

import json
import logging
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

from orchestration import llm_cache
from orchestration.error_handling import call_resilient
from orchestration.llm_cache import ResponseCache
from orchestration.settings import load_cache_settings
from tests.fakes import ScriptedChatModel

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
