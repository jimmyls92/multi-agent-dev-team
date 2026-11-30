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
import uuid
from collections.abc import Mapping
from pathlib import Path

from langchain_core.callbacks import BaseCallbackHandler

from orchestration.cost_report import build_report, write_report
from orchestration.pricing import RateTable, RatesError, load_rates
from orchestration.state import ProjectState
from orchestration.usage import UsageCallback, UsageRecorder
from orchestration.workspace import REPO_ROOT

logger = logging.getLogger(__name__)

DEFAULT_RATES_FILE = "docs/rates.json"
DEFAULT_REPORT_DIR = "docs/cost_reports"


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
        """Writes the cost report of the finished run (DEC-218).

        A failure to write is logged as a WARNING and never changes the
        run's result (DEC-211).

        Args:
            state: Final state of the run.
        """
        folder = _in_repo(os.environ.get("COST_REPORT_DIR") or DEFAULT_REPORT_DIR)
        try:
            path = write_report(build_report(self.run_id, state, self.recorder.records, self.rates), folder)
        except Exception as exc:  # telemetry never breaks a run
            logger.warning("Cost report not written to %s: %s: %s", folder, type(exc).__name__, exc)
            return
        logger.info("Cost report: %s", path)
