"""Unit tests of the Coder node with a fake model (spec `lab_2_2_coder_node`).

Covers AC-2.2-2 to AC-2.2-10. The node tests run in ``isolated_run``: the
scripted scripts are really written and executed in a temporary workspace,
so ``result`` comes from a real run.
"""

import logging

import pytest
from langgraph.graph import END
from langgraph.runtime import Runtime

from agents.coder_agent import CoderRunContext, make_coder_node
from orchestration.graph import CODER_NODE, route_after_coder
from orchestration.state import ProjectState
from tests.coder_helpers import (
    all_text,
    state_data,
    successful_task,
    task_message,
    two_task_state,
    unsuccessful_task,
    with_statuses,
)
from tests.fakes import ScriptedChatModel, provider_down, tool_call_reply


def _run_node(state: ProjectState, model: ScriptedChatModel) -> tuple[dict, ProjectState]:
    """Runs the Coder node once and applies its update to the state.

    Args:
        state: State before the node.
        model: Fake model of the Coder.

    Returns:
        The node's update and the state with the update applied (progress
        appended, as its reducer does).
    """
    update = make_coder_node(model)(state, Runtime(context=CoderRunContext()))
    merged = {**state.model_dump(), **update}
    merged["progress"] = state.progress + update.get("progress", [])
    return update, ProjectState.model_validate(merged)


def test_ac_2_2_2_runs_first_pending_task(isolated_run):
    model = ScriptedChatModel(successful_task())

    _, state = _run_node(two_task_state(), model)

    task_1, task_2 = state.tasks
    on_disk = (isolated_run / "app.py").read_text()
    assert task_1.status == "done"
    assert task_1.result.status == "success"
    assert task_1.result.plan
    assert "hello" in task_1.result.result
    assert task_1.result.code == on_disk
    assert state.code == {"app.py": on_disk}
    assert task_2.status == "pending"
    assert task_2.result is None
    assert state.error == ""


def test_ac_2_2_3_skips_finished_tasks(isolated_run):
    model = ScriptedChatModel(successful_task())
    before = with_statuses("done", "pending")

    _, state = _run_node(before, model)

    assert state.tasks[0] == before.tasks[0]
    assert state.tasks[1].status == "done"
    for call in model.calls:
        message = task_message(call)
        assert "Extend app.py so it also prints a farewell." in message
        assert "Create app.py that prints a greeting." not in message


def test_ac_2_2_4_task_prompt_context(isolated_run):
    model = ScriptedChatModel(successful_task())
    before = with_statuses("done", "pending", code={"app.py": 'print("hello")\n'})

    _run_node(before, model)

    text = all_text(model.calls[0])
    task_2 = before.tasks[1]
    assert "Greeter" in text
    assert "A Python script that greets the user and says goodbye." in text
    assert task_2.description in text
    for criterion in task_2.acceptance_criteria:
        assert criterion.given in text
        assert criterion.when in text
        assert criterion.then in text
    message = task_message(model.calls[0])
    assert "Planned files: app.py" in message
    assert "Files already written in this run: app.py" in message


def test_ac_2_2_5_unsuccessful_task_failed(isolated_run):
    model = ScriptedChatModel(unsuccessful_task())

    _, state = _run_node(two_task_state(), model)

    task_1, task_2 = state.tasks
    assert task_1.status == "failed"
    assert task_1.result.status == "max_iterations"
    assert task_2.status == "pending"
    assert state.error == ""


@pytest.mark.parametrize(
    ("replies", "expected"),
    [
        (
            [
                tool_call_reply(
                    "write_file",
                    {"thought": "Write.", "path": "app.py", "content": "raise SystemExit(1)\n"},
                    "call_w",
                ),
                tool_call_reply("exec_python", {"thought": "Run it.", "path": "app.py"}, "call_e"),
                tool_call_reply(
                    "Finish", {"thought": "Done.", "main_file": "app.py", "explanation": "Wrote it."}, "call_f"
                ),
            ],
            "failed_execution",
        ),
        (
            [
                tool_call_reply(
                    "write_file",
                    {"thought": "Write.", "path": "app.py", "content": 'print("hello")\n'},
                    "call_w",
                ),
                tool_call_reply(
                    "Finish", {"thought": "Done.", "main_file": "app.py", "explanation": "Wrote it."}, "call_f"
                ),
            ],
            "unverified",
        ),
        (
            [
                tool_call_reply(
                    "Finish", {"thought": "Done.", "main_file": None, "explanation": "Just an answer."}, "call_f"
                ),
            ],
            "answered",
        ),
    ],
    ids=["failed_execution", "unverified", "answered"],
)
def test_ac_2_2_16_only_success_is_done(isolated_run, replies, expected):
    model = ScriptedChatModel([tool_call_reply("Plan", {"steps": ["Do it"]}, "call_plan"), *replies])

    _, state = _run_node(two_task_state(), model)

    assert state.tasks[0].result.status == expected
    assert state.tasks[0].status == "failed"
    assert state.tasks[1].status == "pending"
    assert state.error == ""


def test_ac_2_2_6_code_from_written_files(isolated_run):
    model = ScriptedChatModel([
        tool_call_reply("Plan", {"steps": ["Write the files", "Run app.py"]}, "call_plan"),
        tool_call_reply(
            "write_file",
            {"thought": "Escape.", "path": "../outside.py", "content": "x = 1\n"},
            "call_bad",
        ),
        tool_call_reply(
            "write_file",
            {"thought": "Helper.", "path": "helpers.py", "content": "GREETING = 'hi'\n"},
            "call_h",
        ),
        tool_call_reply(
            "write_file",
            {"thought": "App.", "path": "app.py", "content": "from helpers import GREETING\nprint(GREETING)\n"},
            "call_a",
        ),
        tool_call_reply("exec_python", {"thought": "Run it.", "path": "app.py"}, "call_e"),
        tool_call_reply(
            "Finish", {"thought": "It runs.", "main_file": "app.py", "explanation": "Done."}, "call_f"
        ),
    ])
    before = two_task_state(code={"old.py": "OLD = True\n", "app.py": "stale\n"})

    _, state = _run_node(before, model)

    assert state.code == {
        "old.py": "OLD = True\n",
        "app.py": (isolated_run / "app.py").read_text(),
        "helpers.py": (isolated_run / "helpers.py").read_text(),
    }
    assert not (isolated_run.parent / "outside.py").exists()


def test_ac_2_2_7_fatal_error_in_state(isolated_run, caplog):
    model = ScriptedChatModel(provider_down("API down"))

    with caplog.at_level(logging.ERROR):
        update, state = _run_node(two_task_state(), model)

    task_1, task_2 = state.tasks
    assert task_1.status == "failed"
    assert task_1.result is None
    assert task_2.status == "pending"
    # DEC-228: a call that failed for good closes only its task; the run goes on.
    assert state.error == ""
    assert "API down" in task_1.closed_reason and task_1.error_class == "unknown"
    assert any("API down" in note for note in update["progress"])
    assert any(
        record.levelno == logging.ERROR and "API down" in record.getMessage()
        for record in caplog.records
    )


def test_ac_2_2_8_progress_notes(isolated_run):
    model = ScriptedChatModel(successful_task())

    update, _ = _run_node(two_task_state(), model)

    first, second = update["progress"]
    assert "task_1" in first and "Create the greeting script" in first
    assert "task_1" in second and "done" in second


def test_ac_2_2_9_no_pending_task(isolated_run):
    model = ScriptedChatModel([])
    before = with_statuses("done", "failed")

    _, state = _run_node(before, model)

    assert model.calls == []
    assert state.tasks == before.tasks
    assert "no pending task" in state.error


def test_ac_2_2_10_router():
    assert route_after_coder(with_statuses("done", "pending")) == CODER_NODE
    assert route_after_coder(with_statuses("done", "failed")) == END
    assert route_after_coder(with_statuses("failed", "pending", error="RuntimeError: API down")) == END


def test_ac_2_2_17_unreadable_file_skipped(isolated_run, caplog):
    corrupt = 'open("data.txt", "wb").write(bytes([0xff, 0xfe, 0x00]))\nprint("ok")\n'
    model = ScriptedChatModel([
        tool_call_reply("Plan", {"steps": ["Write", "Run"]}, "call_plan"),
        tool_call_reply("write_file", {"thought": "Data.", "path": "data.txt", "content": "text\n"}, "call_d"),
        tool_call_reply("write_file", {"thought": "App.", "path": "app.py", "content": corrupt}, "call_a"),
        tool_call_reply("exec_python", {"thought": "Run it.", "path": "app.py"}, "call_e"),
        tool_call_reply(
            "Finish", {"thought": "It runs.", "main_file": "app.py", "explanation": "Done."}, "call_f"
        ),
    ])

    with caplog.at_level(logging.WARNING):
        _, state = _run_node(two_task_state(), model)

    assert state.tasks[0].status == "done"
    assert "data.txt" not in state.code
    assert state.code["app.py"] == (isolated_run / "app.py").read_text()
    assert any(
        record.levelno == logging.WARNING and "data.txt" in record.getMessage()
        for record in caplog.records
    )


def test_ac_2_2_18_rejected_write_not_in_code(isolated_run):
    (isolated_run / "old_lib.py").write_text("OLD = True\n")
    model = ScriptedChatModel([
        tool_call_reply("Plan", {"steps": ["Write", "Run"]}, "call_plan"),
        tool_call_reply("write_file", {"thought": "No content.", "path": "old_lib.py"}, "call_bad"),
        *successful_task()[1:],
    ])

    _, state = _run_node(two_task_state(), model)

    rejected = [s for s in state.tasks[0].result.steps if s.action_input == {"path": "old_lib.py"}]
    assert [s.rejected for s in rejected] == [True]
    assert "old_lib.py" not in state.code
    assert "app.py" in state.code


def test_ac_2_2_19_missing_run_context(isolated_run):
    model = ScriptedChatModel([])
    before = two_task_state()

    update = make_coder_node(model)(before, Runtime())

    assert model.calls == []
    assert "tasks" not in update
    assert "context" in update["error"]


def test_ac_2_3_20_lowest_priority_first(isolated_run):
    data = state_data()
    data["tasks"] = list(reversed(data["tasks"]))
    model = ScriptedChatModel(successful_task())

    _, state = _run_node(ProjectState.model_validate(data), model)

    by_id = {t.task_id: t for t in state.tasks}
    assert [t.task_id for t in state.tasks] == ["task_2", "task_1"]
    assert by_id["task_1"].status == "done"
    assert by_id["task_2"].status == "pending"
    assert "Task task_1:" in all_text(model.calls[0])
