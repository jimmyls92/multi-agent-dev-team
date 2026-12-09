"""Response cache on disk with a TTL, consulted by LangChain before each model call.

``ResponseCache`` is a LangChain ``BaseCache``: a chat model that has it
looks the request up before calling the provider and stores the answer
after a call that ends well (DEC-224, DEC-260). The key is the one
LangChain builds: the messages, without their ids, and the model string
with its parameters and bound tools. Each entry is one JSON file, named
after a hash of the key, with the time it was saved. It is not the
provider's KV cache, which shows up only as ``cached_tokens`` (DEC-262).

With the breaker of a model open, ``cache_only`` lets a call be tried
against the cache alone: a miss raises ``CacheMiss`` before any request
leaves (DEC-261). ``count_hits`` tells the caller whether an answer came
from the cache, so the breaker learns nothing from it (DEC-264).

Typical usage example:

    settings = load_cache_settings(os.environ)
    model = ChatOpenAI(..., cache=ResponseCache(settings.folder, settings.ttl))

Attributes:
    wall_clock: Source of the current time; tests replace it.
"""

import hashlib
import json
import logging
import os
import tempfile
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from langchain_core.caches import BaseCache
from langchain_core.messages import AIMessage, message_to_dict, messages_from_dict
from langchain_core.outputs import ChatGeneration, Generation
from pydantic import BaseModel, ConfigDict, ValidationError

logger = logging.getLogger(__name__)

wall_clock = time.time

# DEC-261: set while a call may only be answered from the cache.
_cache_only: ContextVar[bool] = ContextVar("cache_only", default=False)
# DEC-269: a retry that wants a new answer reads nothing from the cache.
_fresh_answers: ContextVar[bool] = ContextVar("fresh_answers", default=False)
# DEC-264: the hit counter of the call in progress, if anyone counts.
_hits: ContextVar[list[int] | None] = ContextVar("cache_hits", default=None)


class CacheMiss(Exception):
    """Raised by ``lookup`` on a miss inside ``cache_only``, before any request leaves."""


@contextmanager
def cache_only() -> Iterator[None]:
    """Makes every cache miss inside the block raise ``CacheMiss`` (DEC-261).

    Yields:
        Nothing; the mode ends with the block.
    """
    token = _cache_only.set(True)
    try:
        yield
    finally:
        _cache_only.reset(token)


@contextmanager
def fresh_answers() -> Iterator[None]:
    """Makes every call inside the block skip the stored answers (DEC-269).

    The new answers are still stored, replacing the old entries. Used by a
    retry whose point is a different answer: the stored one was rejected,
    and replaying it would repeat the rejection.

    Yields:
        Nothing; the mode ends with the block.
    """
    token = _fresh_answers.set(True)
    try:
        yield
    finally:
        _fresh_answers.reset(token)


@contextmanager
def count_hits() -> Iterator[list[int]]:
    """Counts the cache hits of the calls made inside the block (DEC-264).

    Yields:
        A one-item list; ``[0]`` is the number of hits so far.
    """
    hits = [0]
    token = _hits.set(hits)
    try:
        yield hits
    finally:
        _hits.reset(token)


class StoredGeneration(BaseModel):
    """One answer of the model as it is kept on disk.

    Attributes:
        message: The AI message, as ``message_to_dict`` writes it.
        generation_info: Extra data of the generation, e.g. the finish reason.
    """
    model_config = ConfigDict(extra="forbid")

    message: dict[str, Any]
    generation_info: dict[str, Any] | None = None


class CacheEntry(BaseModel):
    """The content of one entry file, validated as external input (DEC-260).

    Attributes:
        saved_at: Wall-clock time the answer was stored.
        generations: The stored answers; LangChain asks for one.
    """
    model_config = ConfigDict(extra="forbid")

    saved_at: float
    generations: list[StoredGeneration]


class ResponseCache(BaseCache):
    """Answers of the model kept on disk for ``ttl`` seconds (C4.5, DEC-224).

    Attributes:
        folder: Folder of the entry files.
        ttl: Seconds an entry stays fresh; 0 turns the cache off.
    """

    def __init__(self, folder: Path | str, ttl: int):
        """Initialises the cache; the folder is created on the first write.

        Args:
            folder: Folder of the entry files.
            ttl: Seconds an entry stays fresh; 0 turns the cache off.
        """
        self.folder = Path(folder)
        self.ttl = ttl

    def _path(self, prompt: str, llm_string: str) -> Path:
        """Returns the entry file of a request.

        Args:
            prompt: The serialised messages, as LangChain gives them.
            llm_string: The model and its parameters, as LangChain gives them.

        Returns:
            ``<folder>/<sha256 of the key>.json``.
        """
        digest = hashlib.sha256(f"{llm_string}\0{prompt}".encode("utf-8")).hexdigest()
        return self.folder / f"{digest}.json"

    def lookup(self, prompt: str, llm_string: str) -> list[Generation] | None:
        """Returns the stored answer of a request while it is fresh.

        A hit is counted for ``count_hits``; a miss inside ``cache_only``
        raises instead of letting the call reach the provider. Inside
        ``fresh_answers`` every lookup is a miss (DEC-269).

        Args:
            prompt: The serialised messages.
            llm_string: The model and its parameters.

        Returns:
            The stored generations, or None on a miss.

        Raises:
            CacheMiss: On a miss inside ``cache_only`` (DEC-261).
        """
        found = None if _fresh_answers.get() else self._fresh(prompt, llm_string)
        if found is not None:
            hits = _hits.get()
            if hits is not None:
                hits[0] += 1
            return [_as_hit(generation) for generation in found]
        if _cache_only.get():
            raise CacheMiss("no fresh answer in the response cache")
        return None

    def _fresh(self, prompt: str, llm_string: str) -> list[Generation] | None:
        """Returns the stored answer of a request when its entry is fresh.

        An entry is fresh when its age is between 0 and ``ttl`` seconds; a
        save time in the future counts as expired. An expired entry is
        deleted, so the folder does not grow without end (DEC-271). A file
        that does not validate is a miss with one WARNING, never a failure
        (DEC-260).

        Args:
            prompt: The serialised messages.
            llm_string: The model and its parameters.

        Returns:
            The stored generations, or None on a miss.
        """
        if self.ttl == 0:
            return None
        path = self._path(prompt, llm_string)
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as error:
            logger.warning("Response cache entry %s unreadable, ignored: %s", path.name, error)
            return None
        try:
            entry = CacheEntry.model_validate_json(text)
            messages = messages_from_dict([stored.message for stored in entry.generations])
        except (ValidationError, ValueError, KeyError, TypeError) as error:
            logger.warning("Response cache entry %s is invalid, ignored: %s", path.name, error)
            return None
        if not 0 <= wall_clock() - entry.saved_at <= self.ttl:
            _remove_expired(path)
            return None
        return [
            ChatGeneration(message=message, generation_info=stored.generation_info)
            for message, stored in zip(messages, entry.generations)
        ]

    def update(self, prompt: str, llm_string: str, return_val: Sequence[Generation]) -> None:
        """Stores the answer of a request that ended well.

        LangChain calls it only after a successful call, so a failure stores
        nothing (DEC-258). Only AI messages are kept; anything else is not
        stored. The file is written whole or not at all.

        Args:
            prompt: The serialised messages.
            llm_string: The model and its parameters.
            return_val: The generations of the answer.
        """
        if self.ttl == 0:
            return
        if not return_val or not all(
            isinstance(gen, ChatGeneration) and isinstance(gen.message, AIMessage) for gen in return_val
        ):
            return
        entry = CacheEntry(
            saved_at=wall_clock(),
            generations=[
                StoredGeneration(message=message_to_dict(gen.message), generation_info=gen.generation_info)
                for gen in return_val
            ],
        )
        path = self._path(prompt, llm_string)
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            _write_atomic(path, entry.model_dump_json())
        except OSError as error:
            logger.warning("Response cache entry %s not written: %s", path.name, error)

    def clear(self, **kwargs: Any) -> None:
        """Removes every entry file and any half-written one; other files stay.

        A write cut between the temporary file and its rename leaves a
        ``.tmp`` file behind; it goes too (DEC-271).

        Args:
            **kwargs: Ignored; part of LangChain's interface.
        """
        if not self.folder.exists():
            return
        for pattern in ("*.json", "*.tmp"):
            for path in self.folder.glob(pattern):
                path.unlink(missing_ok=True)


def _as_hit(generation: ChatGeneration) -> ChatGeneration:
    """Returns a stored answer as a hit: no tokens, no provider cost, and marked (DEC-262).

    The file keeps the original counts; only the answer handed back changes,
    so the usage recorder, LangSmith and the cost report all see a call
    that cost nothing.

    Args:
        generation: The stored answer.

    Returns:
        A copy with 0 tokens, without ``token_usage`` and with
        ``response_cache_hit: true`` in its response metadata.
    """
    meta = {k: v for k, v in generation.message.response_metadata.items() if k != "token_usage"}
    message = generation.message.model_copy(update={
        "usage_metadata": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        "response_metadata": {**meta, "response_cache_hit": True},
    })
    return ChatGeneration(message=message, generation_info=generation.generation_info)


def _remove_expired(path: Path) -> None:
    """Deletes an expired entry, which nothing would read again (DEC-271).

    A file another process holds open cannot always be deleted on Windows;
    it stays until a later lookup, and the lookup is still a plain miss.

    Args:
        path: The expired entry file.
    """
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        logger.debug("Expired response cache entry %s not removed: %s", path.name, error)


def _write_atomic(path: Path, text: str) -> None:
    """Writes a file through a temporary one, so a cut never leaves half a file.

    Args:
        path: The file to write.
        text: Its content.

    Raises:
        OSError: If the file cannot be written.
    """
    handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(text)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
