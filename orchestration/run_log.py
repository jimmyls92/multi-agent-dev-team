"""Structured log of a run: one JSON line per event (DEC-210, DEC-213, DEC-214, DEC-218).

``docs/run_logs/<run_id>.jsonl`` lets an assessor follow a run from files,
with or without LangSmith: a ``node`` line for each execution of a node, a
``task_closed`` line when a task closes and a last ``run_finished`` line
with how the run ended. The lines are Pydantic models that reject a missing
or extra field, so the tests read the file back with the same models.

Typical usage example:

    log = RunLog(Path("docs/run_logs/<run_id>.jsonl"))
    log.write(RunFinishedLine(run_id=..., result="success", ...))
    lines = read_log(log.path)
"""

import logging
import threading
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from orchestration.cost_report import AgentUsage

logger = logging.getLogger(__name__)


class _Line(BaseModel):
    """Base of every log line: a model that rejects unknown fields."""
    model_config = ConfigDict(extra="forbid", frozen=True)


class NodeLine(_Line):
    """One execution of a node, with the same values as its span (DEC-213).

    Attributes:
        run_id: Id of the run.
        agent_name: ``pm``, ``coder`` or ``qa`` (``reflect`` is ``coder``).
        node: Graph node.
        task_id: Task the node worked on; absent for the PM.
        review_n: The k-th pass or review of the task; absent for the PM.
        duration_ms: Time the node took.
        token_count: Prompt plus completion tokens of its calls.
        tool_calls: Tool calls it made.
        retries: Retries of its LLM, tool and MCP calls (DEC-225).
        response_cache_hits: Its model calls answered by our response cache
            (DEC-262).
        status: ``error`` when the node raised and the guard stopped the run.
        tool_calls_by_name: Tool calls by name; absent when there were none.
        tool_errors: Tool calls that returned an error; absent when none did.
        error_class: Class of the node's failure; absent when it did not fail.
        degradation: ``stop_run``, ``close_task``, ``skip`` or
            ``to_review`` (DEC-228, DEC-253).
        closed_reason: Why the task this node closed ended ``failed``.
    """
    event: Literal["node"] = "node"
    run_id: str
    agent_name: str
    node: str
    task_id: str | None = None
    review_n: int | None = None
    duration_ms: float
    token_count: int
    tool_calls: int
    retries: int = 0
    response_cache_hits: int = 0
    status: Literal["ok", "error"]
    tool_calls_by_name: dict[str, int] | None = None
    tool_errors: int | None = None
    error_class: str | None = None
    degradation: str | None = None
    closed_reason: str | None = None


class TaskClosedLine(_Line):
    """A task closed, written where it closed (DEC-213, DEC-218).

    Attributes:
        run_id: Id of the run.
        task_id: The task.
        status: ``done`` or ``failed``.
        closed_reason: Why it closed ``failed``; empty when ``done``.
        error_class: Class of the failure that closed it; empty when none.
        verification: How its code was checked (DEC-232).
        reviews: QA reviews the task had.
        token_count: Tokens of all its node lines.
        duration_ms: Time from its first node to its closing; 0 if it never ran.
    """
    event: Literal["task_closed"] = "task_closed"
    run_id: str
    task_id: str
    status: Literal["done", "failed"]
    closed_reason: str = ""
    error_class: str = ""
    verification: str = "none"
    reviews: int
    token_count: int
    duration_ms: float


class RunFinishedLine(_Line):
    """The last line of every run (DEC-218).

    Attributes:
        run_id: Id of the run.
        result: ``success``, ``partially_completed`` or ``error``, as
            ``main.py`` prints (DEC-228).
        reason: Why it ended that way; empty on success.
        tasks_done: Tasks that ended ``done``.
        tasks_failed: Tasks that ended ``failed``.
        token_count: Tokens of the whole run, as in the cost report.
        cost_usd: Cost of the whole run, as in the cost report.
        duration_ms: Time the run took.
        usage_by_agent: Spend of each agent, as in the cost report (DEC-263).
        tokens_by_step: Tokens per step, as in the cost report.
        qa_rounds: QA reviews of the whole run.
        rounds_by_task: QA reviews of each task.
    """
    event: Literal["run_finished"] = "run_finished"
    run_id: str
    result: Literal["success", "partially_completed", "error"]
    reason: str = ""
    tasks_done: int
    tasks_failed: int
    token_count: int
    cost_usd: float
    duration_ms: float
    usage_by_agent: dict[str, AgentUsage]
    tokens_by_step: dict[str, int]
    qa_rounds: int
    rounds_by_task: dict[str, int]


LogLine = NodeLine | TaskClosedLine | RunFinishedLine
_LINE = TypeAdapter(Annotated[LogLine, Field(discriminator="event")])


def parse_line(text: str) -> LogLine:
    """Returns one log line read with its model.

    Args:
        text: A JSON line.

    Returns:
        The line, of the model its ``event`` names.

    Raises:
        ValidationError: If the line is not valid JSON, has an unknown
            event, or has a missing or extra field.
    """
    return _LINE.validate_json(text)


def read_log(path: Path) -> list[LogLine]:
    """Returns every line of a run log, read with its models.

    Args:
        path: The ``.jsonl`` file.

    Returns:
        The lines, in file order.

    Raises:
        ValidationError: If a line is not valid.
    """
    return [parse_line(text) for text in path.read_text(encoding="utf-8").splitlines() if text.strip()]


class RunLog:
    """Appends the lines of one run to its file; a failure to write never reaches the run (DEC-211).

    Attributes:
        path: The ``.jsonl`` file.
    """

    def __init__(self, path: Path):
        """Prepares the log; the file is created by the first line.

        Args:
            path: The ``.jsonl`` file.
        """
        self.path = path
        self._lock = threading.Lock()
        self._failed = False

    def write(self, line: LogLine) -> None:
        """Appends one line. After a failure it logs a WARNING once and stops writing.

        Args:
            line: The line to write.
        """
        if self._failed:
            return
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as file:
                    file.write(line.model_dump_json(exclude_none=True) + "\n")
        except OSError as exc:
            self._failed = True
            logger.warning("Run log not written to %s: %s: %s", self.path, type(exc).__name__, exc)
