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
    resilience.start_suspect(load_suspects(path))
    ...
    save_open_breakers(path, resilience)
"""

import json
import logging
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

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
    """
    model_config = ConfigDict(extra="forbid")

    saved_at: float
    open: list[str]


def memory_path(environ: Mapping[str, str]) -> Path:
    """Returns the file of the breakers' memory.

    Args:
        environ: Environment variables; reads ``BREAKER_STATE_FILE``.

    Returns:
        The absolute path; a relative one is taken from the repository root.
    """
    path = Path(environ.get("BREAKER_STATE_FILE") or DEFAULT_FILE)
    return path if path.is_absolute() else REPO_ROOT / path


def load_suspects(path: Path) -> list[str]:
    """Returns the keys a recent run left open, or none.

    Args:
        path: The memory file.

    Returns:
        The saved keys when the file exists, is valid and is at most
        ``MAX_AGE`` seconds old; an empty list otherwise. A file that cannot
        be read or validated logs one WARNING (DEC-254).
    """
    if not path.is_file():
        return []
    try:
        memory = BreakerMemory.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, ValidationError) as exc:
        logger.warning("Breaker memory %s ignored: cannot read it (%s)", path, type(exc).__name__)
        return []
    if wall_clock() - memory.saved_at > MAX_AGE:
        logger.info("Breaker memory %s ignored: older than %g s", path, MAX_AGE)
        return []
    return memory.open


def save_open_breakers(path: Path, resilience: RunResilience) -> None:
    """Writes the keys whose breaker the run leaves open or half-open (DEC-254).

    The file is always rewritten, so a run that ends with every breaker
    closed clears the memory. Never raises: a failure logs a WARNING.

    Args:
        path: The memory file.
        resilience: The run's context, with its breakers.
    """
    keys = sorted(key for key, breaker in resilience.breakers.items() if breaker.state in ("open", "half_open"))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(BreakerMemory(saved_at=wall_clock(), open=keys).model_dump()), encoding="utf-8")
    except OSError as exc:
        logger.warning("Breaker memory %s not saved: %s", path, exc)
