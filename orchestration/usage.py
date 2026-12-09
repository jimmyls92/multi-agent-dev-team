"""Usage recorder: tokens and cost of every LLM call of a run (DEC-209, DEC-212, DEC-214, DEC-215).

A LangChain callback is told about every model call of the run, whatever
agent makes it, and appends one ``UsageRecord`` as soon as the call ends.
The agent comes from the graph node the call runs under and the task from
the node guard (``current_task_id``). A response without usage is recorded
as such, never guessed, and telemetry never raises into the run (DEC-211).

Typical usage example:

    recorder = UsageRecorder(rates)
    graph.invoke(state, config={"callbacks": [UsageCallback(recorder)]})
    total = sum(r.cost_usd for r in recorder.records)
"""

import logging
import threading
from collections import Counter
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult
from pydantic import BaseModel, ConfigDict

from orchestration.pricing import RateTable

logger = logging.getLogger(__name__)

# Agent each graph node belongs to: reflect works for the Coder (DEC-208).
AGENT_OF_NODE = {"pm": "pm", "coder": "coder", "reflect": "coder", "qa": "qa"}
UNKNOWN = "unknown"

# The task the running node works on; set by the node guard (DEC-213).
current_task_id: ContextVar[str | None] = ContextVar("current_task_id", default=None)


@dataclass
class NodeStats:
    """What one execution of a graph node has used so far (DEC-213).

    The node guard opens one per execution; the usage recorder and the
    Coder's tool middleware fill it, so the span's counts and the cost
    report come from the same records.

    Attributes:
        tokens: Prompt plus completion tokens of the calls made so far.
        tools: Tool calls by tool name.
        tool_errors: Tool calls that returned an error.
        retries: Retries of LLM, tool and MCP calls (DEC-225).
        response_cache_hits: Model calls answered by our response cache
            (DEC-262); not the provider's KV cache (``cached_tokens``).
    """
    tokens: int = 0
    tools: Counter = field(default_factory=Counter)
    tool_errors: int = 0
    retries: int = 0
    response_cache_hits: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add_tokens(self, n: int) -> None:
        """Adds the tokens of one finished call.

        Args:
            n: Prompt plus completion tokens.
        """
        with self._lock:
            self.tokens += n

    def add_tool(self, name: str, error: bool) -> None:
        """Adds one tool call.

        Args:
            name: Tool name.
            error: Whether the call returned an error.
        """
        with self._lock:
            self.tools[name] += 1
            self.tool_errors += int(error)

    def add_retry(self) -> None:
        """Adds one retry."""
        with self._lock:
            self.retries += 1

    def add_response_cache_hit(self) -> None:
        """Adds one model call answered by the response cache (DEC-262)."""
        with self._lock:
            self.response_cache_hits += 1


# The node execution that is running; set by the node guard (DEC-213).
current_stats: ContextVar[NodeStats | None] = ContextVar("current_stats", default=None)


def count_tool(name: str, error: bool = False) -> None:
    """Counts one tool call in the node execution that is running, if any.

    Args:
        name: Tool name.
        error: Whether the call returned an error (an invalid argument, a
            timeout, a failed read), not a pytest run with failing tests.
    """
    stats = current_stats.get()
    if stats is not None:
        stats.add_tool(name, error)


def count_retry() -> None:
    """Counts one retry in the node execution that is running, if any (DEC-225)."""
    stats = current_stats.get()
    if stats is not None:
        stats.add_retry()


class UsageRecord(BaseModel):
    """One LLM call: who made it, with which model, how many tokens and what it cost.

    Attributes:
        agent_name: ``pm``, ``coder`` or ``qa`` (``reflect`` counts as ``coder``).
        node: Graph node the call ran under.
        task_id: Task the node worked on; None for the PM.
        model: Model id of the call.
        prompt_tokens: Prompt tokens, cached ones included.
        cached_tokens: Prompt tokens served from the provider's cache.
        completion_tokens: Completion tokens.
        cost_usd: Cost from the configured rates; 0 when not priced.
        provider_cost_usd: Cost the provider reported, only as a cross-check.
        priced: False when the model has no rate, so ``cost_usd`` is 0.
        usage_missing: True when the response carried no usable token counts.
        response_cache_hit: True when our response cache gave the answer: 0
            tokens and 0 cost (DEC-262).
        step: Step of the agent the call belongs to (``spec``, ``tasks``,
            ``plan``, ``react``, ``reflect``, ``review_n``); None when the
            call carried none (DEC-263).
    """
    model_config = ConfigDict(frozen=True)

    agent_name: str
    node: str
    task_id: str | None = None
    model: str
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    provider_cost_usd: float | None = None
    priced: bool = True
    usage_missing: bool = False
    response_cache_hit: bool = False
    step: str | None = None


class UsageRecorder:
    """Keeps the records of one run, in call order.

    Attributes:
        rates: The rate table that prices each call.
        records: Every call recorded so far.
    """

    def __init__(self, rates: RateTable):
        """Starts an empty recorder.

        Args:
            rates: Rate table of the run.
        """
        self.rates = rates
        self.records: list[UsageRecord] = []

    def add(
        self,
        node: str,
        model: str,
        usage: dict[str, Any] | None,
        provider_cost: Any = None,
        response_cache_hit: bool = False,
        step: str | None = None,
    ) -> UsageRecord:
        """Records one finished call and returns the record.

        Args:
            node: Graph node the call ran under.
            model: Model id of the call.
            usage: LangChain's ``usage_metadata`` of the response, or None.
            provider_cost: Cost reported by the provider, if any.
            response_cache_hit: Whether our response cache gave the answer.
            step: Step of the agent the call belongs to; None when unknown
                (DEC-263).

        Returns:
            The new record. A response without integer token counts gives a
            record with ``usage_missing`` and no tokens; a model without a
            rate gives ``priced == False`` and cost 0, each with a WARNING.
        """
        agent = AGENT_OF_NODE.get(node, UNKNOWN)
        task_id = current_task_id.get()
        tokens = _tokens(usage)
        extra = {"provider_cost_usd": float(provider_cost)} if _is_number(provider_cost) else {}
        extra.update(response_cache_hit=response_cache_hit, step=step)
        if tokens is None:
            logger.warning("%s: the response of %s carried no usable usage; not counted", node, model)
            record = UsageRecord(
                agent_name=agent, node=node, task_id=task_id, model=model, usage_missing=True, **extra
            )
        else:
            prompt, cached, completion = tokens
            cost = self.rates.cost(model, prompt, cached, completion)
            if cost is None:
                logger.warning(
                    "no rate for model %s: check that the rates in %s are up to date",
                    model, self.rates.source,
                )
            record = UsageRecord(
                agent_name=agent, node=node, task_id=task_id, model=model,
                prompt_tokens=prompt, cached_tokens=min(cached, prompt), completion_tokens=completion,
                cost_usd=cost or 0.0, priced=cost is not None, **extra,
            )
        self.records.append(record)
        stats = current_stats.get()
        if stats is not None:
            stats.add_tokens(record.prompt_tokens + record.completion_tokens)
            if record.response_cache_hit:
                stats.add_response_cache_hit()
        return record


def _is_number(value: Any) -> bool:
    """Returns whether a value is an int or a float (a bool is not).

    Args:
        value: Any value.

    Returns:
        True for a number.
    """
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _tokens(usage: dict[str, Any] | None) -> tuple[int, int, int] | None:
    """Returns prompt, cached and completion tokens from LangChain's usage, or None.

    Args:
        usage: ``usage_metadata`` of a response.

    Returns:
        The three counts; None when usage is missing or its counts are not
        non-negative integers.
    """
    if not usage:
        return None
    prompt, completion = usage.get("input_tokens"), usage.get("output_tokens")
    details = usage.get("input_token_details") or {}
    cached = details.get("cache_read") or 0
    values = (prompt, cached, completion)
    if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in values):
        return None
    return prompt, cached, completion


def node_of(metadata: dict[str, Any] | None) -> str:
    """Returns the graph node a model call runs under.

    A call made inside an agent's own graph (``create_agent``) reports the
    inner node (``model``), so the outer node is the first segment of the
    checkpoint namespace.

    Args:
        metadata: Metadata LangChain gives the callback at the call's start.

    Returns:
        The node name; ``unknown`` outside the team graph.
    """
    namespace = (metadata or {}).get("langgraph_checkpoint_ns") or ""
    return namespace.split("|", 1)[0].split(":", 1)[0] or UNKNOWN


class UsageCallback(BaseCallbackHandler):
    """LangChain callback that records every model call in a ``UsageRecorder``.

    Errors in the callback are logged by LangChain and never reach the run
    (``raise_error`` stays False, DEC-211).

    Attributes:
        recorder: Where each finished call is recorded.
    """

    def __init__(self, recorder: UsageRecorder):
        """Starts the callback.

        Args:
            recorder: Recorder of the run.
        """
        self.recorder = recorder
        self._started: dict[UUID, tuple[str, str, str | None]] = {}

    def on_chat_model_start(
        self, serialized: dict[str, Any], messages: list, *, run_id: UUID,
        metadata: dict[str, Any] | None = None, **kwargs: Any,
    ) -> None:
        """Remembers the node, the requested model and the step of a call that starts.

        Args:
            serialized: Serialized model; unused.
            messages: Messages of the call; unused.
            run_id: ID of the call.
            metadata: Call metadata: the graph position, ``ls_model_name``
                and the ``step`` the agent gave the call (DEC-263).
            **kwargs: Ignored.
        """
        metadata = metadata or {}
        model = metadata.get("ls_model_name") or UNKNOWN
        self._started[run_id] = (node_of(metadata), model, metadata.get("step"))

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        """Records the call that just ended.

        Args:
            response: The model's result.
            run_id: ID of the call.
            **kwargs: Ignored.
        """
        node, model, step = self._started.pop(run_id, (UNKNOWN, UNKNOWN, None))
        message = response.generations[0][0].message if response.generations and response.generations[0] else None
        meta = getattr(message, "response_metadata", None) or {}
        if model == UNKNOWN:
            model = meta.get("model_name") or UNKNOWN
        provider_cost = (meta.get("token_usage") or {}).get("cost")
        hit = meta.get("response_cache_hit") is True  # DEC-262
        self.recorder.add(node, model, getattr(message, "usage_metadata", None), provider_cost, hit, step)

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        """Forgets a call that failed: it returned no usage.

        Args:
            error: The failure; unused.
            run_id: ID of the call.
            **kwargs: Ignored.
        """
        self._started.pop(run_id, None)
