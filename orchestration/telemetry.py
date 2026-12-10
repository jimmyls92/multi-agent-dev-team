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
import math
import os
import time
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.tracers.base import BaseTracer
from langchain_core.tracers.schemas import Run
from langsmith import tracing_context

from orchestration.cost_report import SPEND_FIELDS, build_report, build_summary, write_report
from orchestration.pricing import RateTable, RatesError, load_rates
from orchestration.run_log import NodeLine, RunFinishedLine, RunLog, TaskClosedLine
from orchestration.state import ProjectState, RunFiles, TaskState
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
        self._tool_calls: dict[str, int] = {}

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
        fields = {k: v for k, v in metadata.items() if k not in ("task_status", "verification")}
        self.log.write(NodeLine(run_id=self.run_id, status=status, **fields))
        task_id = metadata.get("task_id")
        if task_id:
            self._task_tokens[task_id] = self._task_tokens.get(task_id, 0) + metadata["token_count"]
            self._task_started.setdefault(task_id, started)
        agent = metadata["agent_name"]  # DEC-263: tools per agent, as the spans count them
        self._tool_calls[agent] = self._tool_calls.get(agent, 0) + metadata["tool_calls"]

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
            error_class=task.error_class, verification=task.verification,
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

    def cost_report_path(self) -> Path:
        """Returns where the cost report of this run is written.

        Returns:
            ``<COST_REPORT_DIR>/<run_id>.json``.
        """
        return _in_repo(os.environ.get("COST_REPORT_DIR") or DEFAULT_REPORT_DIR) / f"{self.run_id}.json"

    def run_files(self) -> RunFiles:
        """Returns where this run leaves its records, for the final report (DEC-251).

        Returns:
            The run id (also the root trace's id), the run log, the cost
            report and, when the run is not traced, why (DEC-288).
        """
        return RunFiles(run_id=self.run_id, run_log=str(self.log.path), cost_report=str(self.cost_report_path()),
                        tracing_off=tracing_status(os.environ) or None)

    def _root_runs(self) -> list[Run]:
        """Returns the root run of this run in every tracer that holds it open.

        Returns:
            One run per tracer (LangSmith's, a test's); empty without tracers.
        """
        return [run for handler in self.callbacks if isinstance(handler, BaseTracer)
                if (run := handler.run_map.get(self.run_id)) is not None]

    def annotate_root(self, state: ProjectState) -> None:
        """Writes the run's result on the root span while it is open (IMP-029, DEC-249).

        Called after every step, so the last call leaves the final result:
        ``result``, ``reason``, ``tasks_done`` and ``tasks_failed`` in the
        metadata and a ``result:<value>`` tag to filter traces. The spend
        summary and the run's ``token_count`` and ``cost_usd`` go with them,
        from the same records as the cost report (DEC-263). A failure is
        logged and never changes the run (DEC-211).

        Args:
            state: The state after the step.
        """
        try:
            result, reason = state.verdict()
            metadata = {
                "result": result, "reason": reason,
                "tasks_done": sum(t.status == "done" for t in state.tasks),
                "tasks_failed": sum(t.status == "failed" for t in state.tasks),
            }
            records = self.recorder.records
            metadata.update(build_summary(records, state, self._tool_calls).model_dump(mode="json"))
            metadata.update(
                token_count=sum(r.prompt_tokens + r.completion_tokens for r in records),
                cost_usd=math.fsum(r.cost_usd for r in records),  # as the report adds it (DEC-212)
            )
            for run in self._root_runs():
                run.extra.setdefault("metadata", {}).update(metadata)
                run.tags = [t for t in (run.tags or []) if not t.startswith("result:")] + [f"result:{result}"]
        except Exception as exc:
            logger.warning("Result not written on the root span: %s: %s", type(exc).__name__, exc)

    def close(self, state: ProjectState) -> None:
        """Writes the cost report and the ``run_finished`` line of the finished run (DEC-218).

        A failure to write is logged as a WARNING and never changes the
        run's result (DEC-211).

        Args:
            state: Final state of the run.
        """
        folder = self.cost_report_path().parent
        try:
            report = build_report(self.run_id, state, self.recorder.records, self.rates, self._tool_calls)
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
            **report.model_dump(include=set(SPEND_FIELDS)),
        ))
