"""Settings of a run, read from the environment when it starts (DEC-180).

Every value is an integer, except the cache folder; timeouts and delays
are in seconds (DEC-190).
``int_setting`` is the shared reader, also used by the QA.

Typical usage example:

    settings = load_run_settings(os.environ)
    limit = settings.qa_max_iterations
"""

from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict

MAX_RETRIES = 3
"""Most retries a call may make; C4.2 allows no more than three."""


class RunSettings(BaseModel):
    """The validated settings of a run.

    Attributes:
        qa_max_iterations: QA reviews allowed per task (C3.3, DEC-163).
        run_timeout: Seconds a whole run may take, checked between steps
            (DEC-168).
        llm_timeout: Seconds each LLM request may take (DEC-166).
        reflection_max_rounds: Improvement passes per submission to the QA
            (DEC-172).
        retry_max: Retries a failing call may make, 0 to 3 (C4.2, DEC-220).
        retry_base_delay: Seconds before the first retry; doubled on each
            retry (DEC-221).
        retry_max_delay: Most seconds any wait between attempts may take
            (DEC-221, DEC-234).
        breaker_cooldown: Seconds an open circuit waits before it half-opens
            (C4.3, DEC-222).
    """
    model_config = ConfigDict(frozen=True)

    qa_max_iterations: int
    run_timeout: int
    llm_timeout: int
    reflection_max_rounds: int
    retry_max: int = MAX_RETRIES
    retry_base_delay: int = 1
    retry_max_delay: int = 8
    breaker_cooldown: int = 30


def int_setting(
    env: Mapping[str, str], name: str, default: int, minimum: int, maximum: int | None = None
) -> int:
    """Returns an integer setting, checked against its bounds.

    Args:
        env: Environment variables.
        name: Variable to read.
        default: Value when the variable is unset.
        minimum: Lowest value allowed.
        maximum: Highest value allowed; None for no upper bound.

    Returns:
        The variable's value as an integer, or ``default``.

    Raises:
        ValueError: If the value is not an integer or is outside its bounds;
            the message names the variable.
    """
    raw = env.get(name, str(default))
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from None
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} must be at most {maximum}, got {value}")
    return value


def load_llm_timeout(env: Mapping[str, str]) -> int:
    """Returns ``LLM_TIMEOUT``, the seconds each LLM request may take (DEC-166).

    Args:
        env: Environment variables, usually ``os.environ``.

    Returns:
        The timeout; 60 when unset.

    Raises:
        ValueError: If the value is not an integer of at least 1.
    """
    return int_setting(env, "LLM_TIMEOUT", default=60, minimum=1)


class CacheSettings(BaseModel):
    """Settings of the response cache (C4.5, DEC-224).

    Attributes:
        ttl: Seconds an answer stays fresh; 0 turns the cache off.
        folder: Folder of the entry files, outside git and the Docker image.
    """
    model_config = ConfigDict(frozen=True)

    ttl: int
    folder: Path


def load_cache_settings(env: Mapping[str, str]) -> CacheSettings:
    """Returns the response cache's settings from the environment.

    Kept apart from ``RunSettings`` because the chat models need them
    outside a run (DEC-260).

    Args:
        env: Environment variables, usually ``os.environ``.

    Returns:
        ``CACHE_TTL`` (default 3600, at least 0) and ``CACHE_DIR`` (default
        ``.llm_cache``).

    Raises:
        ValueError: If ``CACHE_TTL`` is not an integer of at least 0.
    """
    return CacheSettings(
        ttl=int_setting(env, "CACHE_TTL", default=3600, minimum=0),
        folder=Path(env.get("CACHE_DIR") or ".llm_cache"),
    )


def cache_note(settings: CacheSettings) -> str:
    """Returns the line that states the response cache at the start of a run (DEC-272).

    Args:
        settings: The response cache's settings.

    Returns:
        ``Response cache: off (CACHE_TTL=0).`` or ``Response cache: on,
        TTL <n> s, folder <folder>.``
    """
    if settings.ttl == 0:
        return "Response cache: off (CACHE_TTL=0)."
    return f"Response cache: on, TTL {settings.ttl} s, folder {settings.folder}."


# C4.5: larger model for the PM; an account limited to small models sets PM_MODEL (DEC-270).
DEFAULT_PM_MODEL = "openai/gpt-5.4"
DEFAULT_CODER_MODEL = "openai/gpt-5.4-mini"  # C4.5: small, fast model
DEFAULT_EVALUATION_MODEL = "openai/gpt-5.4-mini"  # C4.5: small model, measured in DEC-256 (DEC-268)
DEFAULT_QA_MODEL = "anthropic/claude-haiku-5.5"  # C4.5: small, fast model (DEC-150)


class RoleModels(BaseModel):
    """The model id of each role: the role-to-model allocation of C4.5.

    Attributes:
        pm: The PM's model (``PM_MODEL``).
        coder: The Coder's plan and tool loop (``LLM_MODEL``).
        evaluation: The Coder's self-evaluation before the QA
            (``EVALUATION_MODEL``).
        qa: The QA's test writing and review (``QA_MODEL``).
    """
    model_config = ConfigDict(frozen=True)

    pm: str
    coder: str
    evaluation: str
    qa: str


def load_role_models(env: Mapping[str, str]) -> RoleModels:
    """Returns the model id of each role, read on every call (C4.5, DEC-190).

    Args:
        env: Environment variables, usually ``os.environ``.

    Returns:
        Each role's variable, or its default when unset.

    Raises:
        ValueError: If a variable is set to an empty value; the message
            names it.
    """
    def model_id(name: str, default: str) -> str:
        """Returns one role's model id.

        Args:
            name: The variable.
            default: Its value when unset.

        Returns:
            The model id.

        Raises:
            ValueError: If the variable is set but blank.
        """
        value = env.get(name, default)
        if not value.strip():
            raise ValueError(f"{name} must not be empty")
        return value

    return RoleModels(
        pm=model_id("PM_MODEL", DEFAULT_PM_MODEL),
        coder=model_id("LLM_MODEL", DEFAULT_CODER_MODEL),
        evaluation=model_id("EVALUATION_MODEL", DEFAULT_EVALUATION_MODEL),
        qa=model_id("QA_MODEL", DEFAULT_QA_MODEL),
    )


def load_run_settings(env: Mapping[str, str]) -> RunSettings:
    """Returns the run's settings from the environment, with defaults.

    Args:
        env: Environment variables, usually ``os.environ``.

    Returns:
        The validated settings.

    Raises:
        ValueError: If any value is invalid; the message names its variable.
    """
    base_delay = int_setting(env, "RETRY_BASE_DELAY", default=1, minimum=1)
    max_delay = int_setting(env, "RETRY_MAX_DELAY", default=8, minimum=1)
    if max_delay < base_delay:
        raise ValueError(
            f"RETRY_MAX_DELAY must be at least RETRY_BASE_DELAY ({base_delay}), got {max_delay}"
        )
    return RunSettings(
        qa_max_iterations=int_setting(env, "QA_MAX_ITERATIONS", default=5, minimum=1),
        run_timeout=int_setting(env, "RUN_TIMEOUT", default=1800, minimum=1),
        llm_timeout=load_llm_timeout(env),
        reflection_max_rounds=int_setting(env, "REFLECTION_MAX_ROUNDS", default=1, minimum=1),
        retry_max=int_setting(env, "RETRY_MAX", default=MAX_RETRIES, minimum=0, maximum=MAX_RETRIES),
        retry_base_delay=base_delay,
        retry_max_delay=max_delay,
        breaker_cooldown=int_setting(env, "BREAKER_COOLDOWN", default=30, minimum=1),
    )


def timeout_warning(settings: RunSettings) -> str:
    """Returns a warning when one LLM call with its retries can outlast the run (DEC-236).

    The worst case of a call is every attempt reaching ``LLM_TIMEOUT`` plus
    the longest wait before each retry.

    Args:
        settings: The run's settings.

    Returns:
        The warning text, or an empty string when the worst case fits in
        ``RUN_TIMEOUT``.
    """
    attempts = settings.retry_max + 1
    worst = settings.llm_timeout * attempts + settings.retry_max_delay * settings.retry_max
    if worst <= settings.run_timeout:
        return ""
    return (
        f"One LLM call with its retries can take up to {worst} s "
        f"(LLM_TIMEOUT {settings.llm_timeout} s x {attempts} attempts + "
        f"RETRY_MAX_DELAY {settings.retry_max_delay} s x {settings.retry_max} waits), "
        f"more than RUN_TIMEOUT ({settings.run_timeout} s); the run may stop at its time limit."
    )
