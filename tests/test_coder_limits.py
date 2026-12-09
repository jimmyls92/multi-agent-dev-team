"""Tests for the Coder's iteration limit, its tool validation and its result.

The first three run the whole Coder (``run_agent``) with a scripted model
in an isolated workspace; the last builds the result from invented message
lists, with the files written on disk (DEC-274).
"""

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from agents.coder_agent import MAX_ITERATIONS, Finish, result_from_messages, run_agent
from memory import SlidingWindowBuffer
from tests.fakes import ScriptedChatModel, tool_call_reply
from tools.code_executor import ExecutionResult

SPARE = 3
"""Replies scripted past the limit: left unused, they show the limit stopped the run."""


def _plan() -> AIMessage:
    """Returns the scripted reply of the planning call, which is not an iteration (DEC-070)."""
    return tool_call_reply("Plan", {"steps": ["Do it"]}, "call_plan")


def _finish(main_file: str | None = None, call_id: str = "call_f") -> AIMessage:
    """Returns a scripted Finish call.

    Args:
        main_file: Declared main file, or None for a text answer.
        call_id: ID of the tool call.

    Returns:
        The AI message calling ``Finish``.
    """
    args = {"thought": "Done.", "explanation": "Done.", "main_file": main_file}
    return tool_call_reply("Finish", args, call_id)


def _loop_calls(model: ScriptedChatModel) -> int:
    """Returns the model calls of the tool loop: every call but the plan's.

    Args:
        model: The scripted model after the run.

    Returns:
        The number of loop calls.
    """
    return len(model.calls) - 1


# --- AC-4.4-13, AC-4.4-14 ---------------------------------------------------


def test_ac_4_4_13_text_only_stops_at_10(isolated_run):
    replies = [AIMessage(f"Thinking {k}...") for k in range(MAX_ITERATIONS + SPARE)]
    model = ScriptedChatModel([_plan(), *replies])

    result = run_agent("Think about it.", SlidingWindowBuffer(max_turns=5), model)

    assert _loop_calls(model) == MAX_ITERATIONS == 10
    assert len(model.replies) == SPARE
    assert (result.status, result.iterations) == ("max_iterations", MAX_ITERATIONS)


def test_ac_4_4_14_endless_tools_stop_at_10(isolated_run):
    (isolated_run / "tick.py").write_text("print('tick')\n", encoding="utf-8")
    replies = [
        tool_call_reply("exec_python", {"thought": "Run it again.", "path": "tick.py"}, f"call_{k}")
        for k in range(MAX_ITERATIONS + SPARE)
    ]
    model = ScriptedChatModel([_plan(), *replies])

    result = run_agent("Run tick.py.", SlidingWindowBuffer(max_turns=5), model)

    assert _loop_calls(model) == MAX_ITERATIONS
    assert len(model.replies) == SPARE
    assert (result.status, result.iterations) == ("max_iterations", MAX_ITERATIONS)
    assert [s.action for s in result.steps] == ["exec_python"] * MAX_ITERATIONS


# --- AC-4.4-15 --------------------------------------------------------------

MARKER_SCRIPT = "from pathlib import Path\nPath('ran.txt').write_text('ran')\n"
"""Script that leaves ``ran.txt`` next to it when it runs."""


@pytest.mark.parametrize("name, args, prefix", [
    ("write_file", {"thought": "Write it.", "path": "new.py"}, "Error: invalid arguments"),
    ("exec_python", {"thought": "Run it.", "path": "marker.py", "timeout": "soon"},
     "Error: invalid arguments"),
    ("delete_file", {"thought": "Remove it.", "path": "marker.py"}, "Error"),
], ids=["missing-field", "wrong-type", "unknown-tool"])
def test_ac_4_4_15_invalid_args_not_run(isolated_run, name, args, prefix):
    (isolated_run / "marker.py").write_text(MARKER_SCRIPT, encoding="utf-8")
    before = sorted(p.name for p in isolated_run.iterdir())
    model = ScriptedChatModel([_plan(), tool_call_reply(name, args, "call_bad"), _finish()])

    result = run_agent("Do the task.", SlidingWindowBuffer(max_turns=5), model)

    assert sorted(p.name for p in isolated_run.iterdir()) == before
    # The model sees the rebuilt OpenAI-format messages (DEC-077), which carry
    # no status: the rejection shows in the text it reads and in the step.
    reply = next(m for m in model.calls[-1] if isinstance(m, ToolMessage) and m.tool_call_id == "call_bad")
    assert reply.content.startswith(prefix)
    assert result.steps[0].rejected
    assert result.status == "answered"


# --- AC-4.4-16 --------------------------------------------------------------


def _write(path: str, content: str, call_id: str) -> list:
    """Returns a write_file call and its reply.

    Args:
        path: Path written.
        content: Content written.
        call_id: ID of the tool call.

    Returns:
        The AI message and the ToolMessage that answers it.
    """
    call = tool_call_reply("write_file", {"thought": "Write.", "path": path, "content": content}, call_id)
    return [call, ToolMessage(f"Wrote {path}", tool_call_id=call_id, name="write_file")]


def _exec(path: str, output: str, call_id: str) -> list:
    """Returns an exec_python call and its reply, with the execution as artifact.

    Args:
        path: Script run.
        output: Output of the run, which ended with exit code 0.
        call_id: ID of the tool call.

    Returns:
        The AI message and the ToolMessage that answers it.
    """
    call = tool_call_reply("exec_python", {"thought": "Run.", "path": path}, call_id)
    execution = ExecutionResult(output=output, exit_code=0)
    return [call, ToolMessage(output, tool_call_id=call_id, name="exec_python", artifact=execution)]


def _finished(path: str) -> list:
    """Returns a Finish call that declares a main file and the message ToolStrategy adds.

    Args:
        path: Declared main file.

    Returns:
        The AI message and its ToolMessage.
    """
    return [_finish(path), ToolMessage("Finished", tool_call_id="call_f", name="Finish")]


CODE = "print('v1')\n"
"""Content of the script on disk in every case."""


@pytest.mark.parametrize("turn, finished, expected", [
    (_write("app.py", CODE, "w1") + _exec("app.py", "v1\n", "e1") + _finished("app.py"),
     True, ("success", CODE, "v1\n", ["write_file", "exec_python", "Finish"])),
    (_exec("app.py", "v0\n", "e1") + _write("app.py", CODE, "w1") + _finished("app.py"),
     True, ("unverified", CODE, "", ["exec_python", "write_file", "Finish"])),
    (_write("app.py", CODE, "w1") + _exec("app.py", "v1\n", "e1"),
     False, ("max_iterations", "", "", ["write_file", "exec_python"])),
], ids=["write-exec-finish", "exec-then-write", "no-finish"])
def test_ac_4_4_16_result_from_messages(isolated_run, turn, finished, expected):
    (isolated_run / "app.py").write_text(CODE, encoding="utf-8")
    finish = Finish(thought="Done.", explanation="Done.", main_file="app.py") if finished else None

    result = result_from_messages([HumanMessage("Write app.py."), *turn], finish, "1. Do it")

    status, code, output, actions = expected
    assert (result.status, result.code, result.result) == (status, code, output)
    assert [s.action for s in result.steps] == actions
    assert result.iterations == len(actions)
    last_observation = None if finished else "v1\n"
    assert result.steps[-1].observation == last_observation
