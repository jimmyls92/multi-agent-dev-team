"""Telemetry of one run: the object that holds what is measured (DEC-219).

``run()`` creates one ``RunTelemetry`` when a run starts and closes it when
the run ends, on any exit; everything else (the usage recorder, the cost
report, the run log and the trace in later tasks) hangs from it, so the run's
own logic does not grow with each of them.

Typical usage example:

    telemetry = RunTelemetry.start(os.environ)
    graph.invoke(state, config={"callbacks": [telemetry.callback]})
    telemetry.close(final_state)
"""

import logging
import os
import time
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from langchain_core.callbacks import BaseCallbackHandler
from langsmith import tracing_context

from orchestration.cost_report import build_report, write_report
from orchestration.pricing import RateTable, RatesError, load_rates
from orchestration.run_log import NodeLine, RunFinishedLine, RunLog, TaskClosedLine
from orchestration.state import ProjectState, TaskState
from orchestration.tracing import tracing_status
from orchestration.usage import UsageCallback, UsageRecorder
from orchestration.workspace import REPO_ROOT

logger = logging.getLogger(__name__)

DEFAULT_RATES_FILE = "docs/rates.json"
DEFAULT_REPORT_DIR = "docs/cost_reports"
DEFAULT_LOG_DIR = "docs/run_logs"

# The telemetry of the run in progress, set by ``run()`` so the node guard and
# the ``out_of_time`` node can write their log lines (DEC-213, DEC-219).
current_telemetry: ContextVar["RunTelemetry | None"] = ContextVar("current_telemetry", default=None)


def _in_repo(path: str) -> Path:
    """Returns a path from the environment, relative to the repository when it is.

    Args:
        path: Absolute or repository-relative path.

    Returns:
        The absolute path.
    """
    p = Path(path)
    return p if p.is_absolute() else REPO_ROOT / p


class RunTelemetry:
    """The recorder of a run, its report and the callback that feeds them.

    Attributes:
        run_id: Id of the run; names its report.
        rates: The run's rate table; None when it could not be loaded.
        rates_error: Why the table could not be loaded; empty when it could.
        recorder: Records of every LLM call of the run.
        callback: LangChain callback that records the LLM calls.
        callbacks: Every callback to hand the graph; tests add a tracer.
        log: The run's structured log.
    """

    def __init__(self, rates: RateTable | None, rates_error: str = ""):
        """Creates the run's id, recorder and callback.

        Args:
            rates: The run's rate table, or None if it is not valid.
            rates_error: Why it is not valid.
        """
        self.run_id = str(uuid.uuid4())
        self.rates = rates
        self.rates_error = rates_error
        self.recorder = UsageRecorder(rates or RateTable(models={}))
        self.callback = UsageCallback(self.recorder)
        self.callbacks: list[BaseCallbackHandler] = [self.callback]
        self.log = RunLog(_in_repo(os.environ.get("RUN_LOG_DIR") or DEFAULT_LOG_DIR) / f"{self.run_id}.jsonl")
        self._started = time.monotonic()
        self._task_tokens: dict[str, int] = {}
        self._task_started: dict[str, float] = {}
        self._closed: set[str] = set()

    @classmethod
    def start(cls, env: Mapping[str, str]) -> "RunTelemetry":
        """Returns the telemetry of a run that starts now; never raises.

        Args:
            env: Environment variables; ``RATES_FILE`` names the rate file
                (default ``docs/rates.json`` in the repository).

        Returns:
            The telemetry. If the rate file is missing or invalid it has no
            rates and ``rates_error`` says why: the run then ends with an
            ``error`` before any model is invoked, and still gets its report
            (DEC-212, DEC-218).
        """
        try:
            return cls(load_rates(_in_repo(env.get("RATES_FILE") or DEFAULT_RATES_FILE)))
        except RatesError as exc:
            return cls(None, str(exc))

    @contextmanager
    def activate(self) -> Iterator["RunTelemetry"]:
        """Makes this telemetry the one of the run in progress, for the guard and ``out_of_time``.

        Yields:
            This telemetry.
        """
        reason = tracing_status(os.environ)
        if reason:  # DEC-211: no LangSmith trace, no retries, no 401 noise; the run goes on
            logger.warning(
                "LangSmith tracing is off (%s): the run is not traced; "
                "the cost report and the run log are still written", reason,
            )
        token = current_telemetry.set(self)
        try:
            with tracing_context(enabled=False if reason else None):
                yield self
        finally:
            current_telemetry.reset(token)

    def record_node(self, metadata: dict, status: str, started: float) -> None:
        """Writes the log line of one execution of a node (DEC-213).

        Args:
            metadata: The span's metadata, so line and span agree.
            status: ``ok``, or ``error`` when the node raised.
            started: ``time.monotonic()`` when the node started.
        """
        fields = {k: v for k, v in metadata.items() if k != "task_status"}
        self.log.write(NodeLine(run_id=self.run_id, status=status, **fields))
        task_id = metadata.get("task_id")
        if task_id:
            self._task_tokens[task_id] = self._task_tokens.get(task_id, 0) + metadata["token_count"]
            self._task_started.setdefault(task_id, started)

    def task_closed(self, task: TaskState) -> None:
        """Writes the ``task_closed`` line of a task that has just closed, once (DEC-213, DEC-218).

        Args:
            task: The task as it closed: ``done`` or ``failed``.
        """
        if task.task_id in self._closed:
            return
        self._closed.add(task.task_id)
        started = self._task_started.get(task.task_id)
        self.log.write(TaskClosedLine(
            run_id=self.run_id, task_id=task.task_id, status=task.status, closed_reason=task.closed_reason,
            error_class=task.error_class,
            reviews=task.reviews, token_count=self._task_tokens.get(task.task_id, 0),
            duration_ms=(time.monotonic() - started) * 1000 if started is not None else 0.0,
        ))

    def graph_config(self, recursion_limit: int) -> dict:
        """Returns the config the graph runs with: its limit, callbacks and root id.

        The run's id is the id of the root trace (C4.1, DEC-207).

        Args:
            recursion_limit: Most graph steps the run may take.

        Returns:
            The LangGraph config.
        """
        return {
            "recursion_limit": recursion_limit,
            "callbacks": self.callbacks,
            "run_id": uuid.UUID(self.run_id),
        }

    def close(self, state: ProjectState) -> None:
        """Writes the cost report and the ``run_finished`` line of the finished run (DEC-218).

        A failure to write is logged as a WARNING and never changes the
        run's result (DEC-211).

        Args:
            state: Final state of the run.
        """
        folder = _in_repo(os.environ.get("COST_REPORT_DIR") or DEFAULT_REPORT_DIR)
        try:
            report = build_report(self.run_id, state, self.recorder.records, self.rates)
        except Exception as exc:  # telemetry never breaks a run
            logger.warning("Cost report not built: %s: %s", type(exc).__name__, exc)
            return
        try:
            logger.info("Cost report: %s", write_report(report, folder))
        except Exception as exc:
            logger.warning("Cost report not written to %s: %s: %s", folder, type(exc).__name__, exc)
        self.log.write(RunFinishedLine(
            run_id=self.run_id, result=report.result, reason=report.reason,
            tasks_done=sum(t.status == "done" for t in report.tasks),
            tasks_failed=sum(t.status == "failed" for t in report.tasks),
            token_count=report.total.total_tokens, cost_usd=report.total.cost_usd,
            duration_ms=(time.monotonic() - self._started) * 1000,
        ))
