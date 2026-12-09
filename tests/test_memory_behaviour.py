"""Mocked tests of the two-tier memory's rules (C1.2, Lab 4.4, DEC-274).

The memory uses an in-memory Chroma collection with deterministic
embeddings (DEC-006); the Coder runs with a fake model.
"""

import uuid

import chromadb
import openai
import pytest

import memory
from agents.coder_agent import run_agent
from memory import SlidingWindowBuffer, build_context, store_memory
from orchestration.error_handling import StructuredError
from tests.conftest import HashEmbedding
from tests.fakes import ScriptedChatModel
from tests.resilience_helpers import status_error


@pytest.fixture
def collection():
    """Returns an empty in-memory collection with deterministic embeddings.

    Returns:
        A Chroma collection of its own for the test.
    """
    return chromadb.EphemeralClient().get_or_create_collection(
        f"test-{uuid.uuid4().hex}", embedding_function=HashEmbedding()
    )


def _window(*tasks: str) -> SlidingWindowBuffer:
    """Returns a window with one finished turn per task.

    Args:
        *tasks: The tasks, oldest first.

    Returns:
        The window.
    """
    window = SlidingWindowBuffer()
    for task in tasks:
        window.add_turn([{"role": "user", "content": task}, {"role": "assistant", "content": f"done: {task}"}])
    return window


def test_ac_4_4_4_current_input_not_retrieved(collection):
    past = "Write a function that parses dates in ISO format."
    current = "Write a CLI that prints the weather for a city."
    past_id = store_memory(past, collection)
    current_id = store_memory(current, collection)  # run_agent stores it first (DEC-019)
    window = _window("Write hello world.")

    messages = build_context(current, window, collection)

    system = messages[0]["content"]
    assert past in system
    assert current not in system
    assert [m["content"] for m in messages].count(current) == 1
    assert messages[-1] == {"role": "user", "content": current}
    assert messages[1:-1] == window.get_messages()
    assert memory._memory_id(current) == current_id != past_id


def test_ac_4_4_5_failed_turn_window_intact(isolated_run):
    window = _window("Write hello world.", "Add a greeting argument.")
    before = window.get_messages()
    model = ScriptedChatModel([status_error(openai.AuthenticationError, 401)])
    task = "Write a function that reverses a string."

    with pytest.raises(StructuredError) as raised:
        run_agent(task, window, model)

    assert raised.value.error_class == "permanent_config"
    assert len(model.calls) == 1  # a permanent error is not retried
    assert window.get_messages() == before
    assert len(window) == 2
    stored = memory._collection.get(ids=[memory._memory_id(task)])
    assert stored["documents"] == [task]


def test_ac_4_4_6_exact_duplicate_updates(collection):
    text = "Write a function that parses dates in ISO format."
    first = store_memory(text, collection)
    created = collection.get(ids=[first])["metadatas"][0]["created_at"]

    again = store_memory("  write a function that parses   dates in ISO format. ", collection)
    assert again == first
    assert collection.count() == 1
    assert collection.get(ids=[first])["metadatas"][0]["created_at"] == created

    paraphrase = store_memory("Create a function to parse ISO dates.", collection)
    assert paraphrase != first
    assert collection.count() == 2
