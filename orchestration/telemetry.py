"""Telemetry of one run: the object that holds what is measured (DEC-219).

``run()`` creates one ``RunTelemetry`` when a run starts and closes it when
the run ends; everything else (the usage recorder now, the cost report, the
run log and the trace in later tasks) hangs from it, so the run's own logic
does not grow with each of them.

Typical usage example:

    telemetry = RunTelemetry.start(os.environ)
    graph.invoke(state, config={"callbacks": [telemetry.callback]})
"""

from collections.abc import Mapping
from pathlib import Path

from orchestration.pricing import RateTable, load_rates
from orchestration.usage import UsageCallback, UsageRecorder
from orchestration.workspace import REPO_ROOT

DEFAULT_RATES_FILE = "docs/rates.json"


class RunTelemetry:
    """The recorder of a run and the callback that feeds it.

    Attributes:
        rates: The run's rate table.
        recorder: Records of every LLM call of the run.
        callback: LangChain callback to hand the graph in its config.
    """

    def __init__(self, rates: RateTable):
        """Creates the run's recorder and its callback.

        Args:
            rates: The run's rate table.
        """
        self.rates = rates
        self.recorder = UsageRecorder(rates)
        self.callback = UsageCallback(self.recorder)

    @classmethod
    def start(cls, env: Mapping[str, str]) -> "RunTelemetry":
        """Returns the telemetry of a run that starts now.

        Args:
            env: Environment variables; ``RATES_FILE`` names the rate file
                (default ``docs/rates.json`` in the repository).

        Returns:
            The telemetry, with the rates loaded.

        Raises:
            RatesError: If the rate file is missing or invalid; the run ends
                with an ``error`` before any model is invoked (DEC-212).
        """
        path = Path(env.get("RATES_FILE") or DEFAULT_RATES_FILE)
        return cls(load_rates(path if path.is_absolute() else REPO_ROOT / path))
