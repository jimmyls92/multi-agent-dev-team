"""Memory of open circuit breakers from one run to the next (DEC-235, DEC-254).

At the end of a run the keys whose breaker is open (or half-open) are written
to a small JSON file outside git and the Docker image. The next run reads it:
a key found there, if the file is not older than ``MAX_AGE`` seconds, starts
``suspect``. Its first call keeps all its retries (C4.2); if it fails, the
breaker opens at once instead of after ``FAILURE_THRESHOLD`` calls; if it
succeeds, the breaker closes. A missing, old or broken file is ignored; this
memory never makes a run fail.

Typical usage example:

    path = memory_path(os.environ)
    suspects = load_suspects(path)
    resilience.start_suspect(list(suspects))
    ...
    save_open_breakers(path, resilience, suspects)
"""

import json
import logging
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from orchestration.error_handling import RunResilience

logger = logging.getLogger(__name__)

DEFAULT_FILE = "docs/run_logs/breaker_state.json"
"""Where the memory lives unless ``BREAKER_STATE_FILE`` says otherwise."""

MAX_AGE = 3600.0
"""Seconds after which a saved state says nothing about the provider (DEC-235)."""

REPO_ROOT = Path(__file__).resolve().parent.parent

wall_clock: Callable[[], float] = time.time
"""Seconds since the epoch; the monotonic clock does not survive a process. Tests replace it."""


class BreakerMemory(BaseModel):
    """What one run leaves for the next (DEC-254).

    Attributes:
        saved_at: ``wall_clock()`` when the run ended.
        open: Keys (model ids, ``mcp``) whose breaker was open or half-open.
        suspect_since: Keys a run started ``suspect`` and never called,
            with the ``saved_at`` of the run that left them open; they keep
            that time, so they expire as if never carried over.
    """
    model_config = ConfigDict(extra="forbid")

    saved_at: float
    open: list[str]
    suspect_since: dict[str, float] = Field(default_factory=dict)


def memory_path(environ: Mapping[str, str]) -> Path:
    """Returns the file of the breakers' memory.

    Args:
        environ: Environment variables; reads ``BREAKER_STATE_FILE``.

    Returns:
        The absolute path; a relative one is taken from the repository root.
    """
    path = Path(environ.get("BREAKER_STATE_FILE") or DEFAULT_FILE)
    return path if path.is_absolute() else REPO_ROOT / path


def load_suspects(path: Path) -> dict[str, float]:
    """Returns the keys a recent run left open, each with when it was left open.

    Args:
        path: The memory file.

    Returns:
        Each key not older than ``MAX_AGE`` seconds mapped to its time: the
        file's ``saved_at`` for ``open``, its own time for
        ``suspect_since``. Empty when the file is missing or cannot be read
        or validated (one WARNING, DEC-254). A time in the future (a clock
        that moved back, an edited file) counts as expired.
    """
    if not path.is_file():
        return {}
    try:
        memory = BreakerMemory.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, ValidationError) as exc:
        logger.warning("Breaker memory %s ignored: cannot read it (%s)", path, type(exc).__name__)
        return {}
    now = wall_clock()
    times = {**memory.suspect_since, **{key: memory.saved_at for key in memory.open}}
    fresh = {key: at for key, at in times.items() if 0 <= now - at <= MAX_AGE}
    if len(fresh) < len(times):
        logger.info("Breaker memory %s: %d key(s) ignored, older than %g s or dated in the future",
                    path, len(times) - len(fresh), MAX_AGE)
    return fresh


def save_open_breakers(path: Path, resilience: RunResilience, suspects: Mapping[str, float]) -> None:
    """Writes the keys whose breaker the run leaves open or half-open, and the untouched suspects (DEC-254).

    The file is always rewritten, so a run that ends with every breaker
    closed clears the memory. A key the run started ``suspect`` and never
    called keeps its original time. Never raises: a failure logs a WARNING.

    Args:
        path: The memory file.
        resilience: The run's context, with its breakers.
        suspects: What ``load_suspects`` returned at the start of the run.
    """
    states = {key: breaker.state for key, breaker in resilience.breakers.items()}
    keys = sorted(key for key, state in states.items() if state in ("open", "half_open"))
    untouched = {key: at for key, at in suspects.items() if states.get(key) == "suspect"}
    memory = BreakerMemory(saved_at=wall_clock(), open=keys, suspect_since=untouched)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(memory.model_dump()), encoding="utf-8")
    except OSError as exc:
        logger.warning("Breaker memory %s not saved: %s", path, exc)
