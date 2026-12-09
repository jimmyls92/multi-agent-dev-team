"""Shared LLM client (DEC-002, DEC-034, DEC-075).

Every agent gets its chat model from here, so the provider is configured
in one place. Calls go to OpenRouter through LangChain's ``ChatOpenAI``:
"OpenAI" is the API protocol OpenRouter exposes for every model, so the
model can be any OpenRouter model that supports tool calling.

Typical usage example:

    from llm_client import get_chat_model
    model = get_chat_model("openai/gpt-4.1-mini")
    reply = model.invoke("Hello")
"""

import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

from orchestration.llm_cache import ResponseCache
from orchestration.settings import load_cache_settings, load_llm_timeout
from orchestration.workspace import REPO_ROOT

load_dotenv()

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"


class MissingApiKeyError(EnvironmentError):
    """Raised when OPENROUTER_API_KEY is not set (DEC-239).

    A subclass, so ``classify_error`` can tell it from an ``OSError`` (of
    which ``EnvironmentError`` is an alias): a missing key is permanent,
    an ``OSError`` is transient.
    """


def _require_api_key() -> str:
    """Returns the OpenRouter API key from the environment.

    Returns:
        The value of OPENROUTER_API_KEY.

    Raises:
        MissingApiKeyError: If OPENROUTER_API_KEY is not set in the
            environment.
    """
    api_key = os.getenv("OPENROUTER_API_KEY")
    if not api_key:
        raise MissingApiKeyError(
            "OPENROUTER_API_KEY is not set.\n"
            "Copy .env.example to .env and add your OpenRouter key."
        )
    return api_key


def get_chat_model(model: str) -> ChatOpenAI:
    """Returns the shared LangChain chat model for an OpenRouter model id.

    Reads OPENROUTER_API_KEY (required), OPENROUTER_BASE_URL (optional) and
    LLM_TIMEOUT (seconds per request, default 60) from the environment. The
    timeout is read on every call, so a new value applies to the next run
    (DEC-166, DEC-190). The model is a parameter so each agent can use a
    different one (C4.5). The client makes no retries of its own: every
    call is retried by ``call_resilient`` (C4.2, DEC-234). The model
    consults the response cache with ``CACHE_TTL`` and ``CACHE_DIR``, read
    on every call too; a relative ``CACHE_DIR`` is under the repository
    root, and ``CACHE_TTL=0`` turns the cache off (C4.5, DEC-260).

    Args:
        model: OpenRouter model id, for example ``"openai/gpt-4.1-mini"``.

    Returns:
        The shared ``ChatOpenAI`` instance for that model and timeout.

    Raises:
        EnvironmentError: If OPENROUTER_API_KEY is not set in the environment.
        ValueError: If LLM_TIMEOUT is not an integer of at least 1, or
            CACHE_TTL not an integer of at least 0.
    """
    cache = load_cache_settings(os.environ)
    folder = cache.folder if cache.folder.is_absolute() else REPO_ROOT / cache.folder
    return _cached_model(model, load_llm_timeout(os.environ), cache.ttl, folder)


# DEC-190, DEC-260: one model object per model id, timeout and cache settings
@lru_cache(maxsize=None)
def _cached_model(model: str, timeout: int, cache_ttl: int, cache_folder: Path) -> ChatOpenAI:
    """Returns the chat model for a model id, a timeout and the cache settings, built once.

    Args:
        model: OpenRouter model id.
        timeout: Seconds each request may take.
        cache_ttl: Seconds a cached answer stays fresh; 0 turns the cache
            off (``cache=False``, so no global LangChain cache applies either).
        cache_folder: Absolute folder of the response cache.

    Returns:
        The ``ChatOpenAI`` instance.

    Raises:
        EnvironmentError: If OPENROUTER_API_KEY is not set in the environment.
    """
    return ChatOpenAI(
        model=model,
        base_url=os.getenv("OPENROUTER_BASE_URL", DEFAULT_BASE_URL),
        api_key=_require_api_key(),
        timeout=timeout,
        max_retries=0,  # DEC-234: call_resilient is the only retry layer
        cache=ResponseCache(cache_folder, cache_ttl) if cache_ttl else False,  # DEC-260
    )
