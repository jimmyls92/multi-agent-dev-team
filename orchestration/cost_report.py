"""Cost report of a run: tokens and USD per agent and per task (DEC-212, DEC-213, DEC-218, DEC-263).

Every number is added up from the list of LLM calls the report carries, so
an assessor can reconcile the file alone: each agent's tokens and cost are
the sum of its calls, each task's likewise, and the agents (and the tasks
plus the PM's calls that belong to no task) add up to the total. The spend
summary (``SpendSummary``) is built once from the same calls and goes to the
report, the ``run_finished`` line and the root span alike.

Typical usage example:

    report = build_report(run_id, state, recorder.records, rates)
    path = write_report(report, Path("docs/cost_reports"))
"""

import math
from collections.abc import Iterable, Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from orchestration.pricing import ModelRate, RateTable
from orchestration.state import ProjectState
from orchestration.usage import UsageRecord


class Totals(BaseModel):
    """Tokens and cost of a group of LLM calls.

    Attributes:
        calls: Number of model calls that answered, response cache hits
            included, as LangSmith shows them (DEC-262).
        response_cache_hits: How many of them our response cache answered,
            at no cost; not the provider's KV cache (``cached_tokens``).
        prompt_tokens: Prompt tokens, cached ones included.
        cached_tokens: Prompt tokens served from the provider's cache.
        completion_tokens: Completion tokens.
        total_tokens: Prompt plus completion tokens.
        cost_usd: Cost from the configured rates.
        provider_cost_usd: Sum of the costs the provider reported; None when
            no call of the group carried one (a cross-check only, DEC-212).
    """
    model_config = ConfigDict(extra="forbid")

    calls: int = 0
    response_cache_hits: int = 0
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    provider_cost_usd: float | None = None


class AgentUsage(BaseModel):
    """What one agent spent in a run (DEC-230, DEC-263).

    Attributes:
        prompt_tokens: Prompt tokens of its LLM calls.
        completion_tokens: Completion tokens of its LLM calls.
        llm_calls: Its LLM calls, response cache hits included.
        tool_calls: Tool calls of its nodes, as their spans count them.
        response_cache_hits: Its LLM calls answered by our response cache
            (DEC-262).
        cost_usd: Cost of its LLM calls.
    """
    model_config = ConfigDict(extra="forbid")

    prompt_tokens: int = 0
    completion_tokens: int = 0
    llm_calls: int = 0
    tool_calls: int = 0
    response_cache_hits: int = 0
    cost_usd: float = 0.0


class SpendSummary(BaseModel):
    """Where a run's spend went: per agent, per step and per QA round (DEC-230, DEC-263).

    The same summary goes to the root span, the ``run_finished`` line and
    the cost report.

    Attributes:
        usage_by_agent: What each agent (``pm``, ``coder``, ``qa``) spent.
        tokens_by_step: Prompt plus completion tokens per step (``spec``,
            ``tasks``, ``plan``, ``react``, ``reflect``, ``review_n``), in
            the order the steps first ran; ``unknown`` for calls without one.
        qa_rounds: QA reviews of the whole run.
        rounds_by_task: QA reviews of each task, in task order.
    """
    model_config = ConfigDict(extra="forbid")

    usage_by_agent: dict[str, AgentUsage]
    tokens_by_step: dict[str, int]
    qa_rounds: int
    rounds_by_task: dict[str, int]


# The fields of a SpendSummary, as they appear in the report and the run log.
SPEND_FIELDS = tuple(SpendSummary.model_fields)


class TaskCost(BaseModel):
    """Tokens and cost of one task, with how it ended.

    Attributes:
        task_id: The task.
        status: Final status of the task.
        closed_reason: Why it closed unapproved; empty when it did not.
        reviews: QA reviews the task had.
        prompt_tokens: Prompt tokens of the calls made for the task.
        completion_tokens: Completion tokens of those calls.
        total_tokens: Prompt plus completion tokens.
        cost_usd: Cost of those calls.
    """
    model_config = ConfigDict(extra="forbid")

    task_id: str
    status: str
    closed_reason: str = ""
    verification: str = "none"
    reviews: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0


class CostReport(BaseModel):
    """The report written at the end of every run.

    Attributes:
        run_id: Id of the run; the file is named after it.
        result: ``success``, ``partially_completed`` or ``error``, as
            ``main.py`` prints (DEC-228).
        reason: Why the run ended that way; empty on success.
        usage_by_agent: Spend of each agent, tool calls included (DEC-263).
        tokens_by_step: Tokens per step of the agents (DEC-263).
        qa_rounds: QA reviews of the whole run.
        rounds_by_task: QA reviews of each task.
        agents: Totals per agent (``pm``, ``coder``, ``qa``).
        total: Totals of the whole run.
        tasks: Cost of each task, in order.
        no_task: Cost of the calls that belong to no task (the PM's).
        rates: Rates of the models that made a call.
        unpriced_calls: Positions in ``records`` of calls with no rate.
        usage_missing_calls: Positions in ``records`` of calls without usage.
        records: Every LLM call, in order.
    """
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    result: str
    reason: str = ""
    usage_by_agent: dict[str, AgentUsage]
    tokens_by_step: dict[str, int]
    qa_rounds: int
    rounds_by_task: dict[str, int]
    agents: dict[str, Totals]
    total: Totals
    tasks: list[TaskCost]
    no_task: Totals
    rates: dict[str, ModelRate]
    unpriced_calls: list[int]
    usage_missing_calls: list[int]
    records: list[UsageRecord]


def _totals(records: Iterable[UsageRecord]) -> Totals:
    """Returns the totals of some calls.

    Args:
        records: The calls to add up.

    Returns:
        Their tokens and costs.
    """
    records = list(records)
    prompt = sum(r.prompt_tokens for r in records)
    completion = sum(r.completion_tokens for r in records)
    provider = [r.provider_cost_usd for r in records if r.provider_cost_usd is not None]
    return Totals(
        calls=len(records),
        response_cache_hits=sum(r.response_cache_hit for r in records),
        prompt_tokens=prompt,
        cached_tokens=sum(r.cached_tokens for r in records),
        completion_tokens=completion,
        total_tokens=prompt + completion,
        cost_usd=math.fsum(r.cost_usd for r in records),  # exact sum: the parts add up to the total
        provider_cost_usd=math.fsum(provider) if provider else None,
    )


def build_summary(
    records: Iterable[UsageRecord], state: ProjectState, tool_calls: Mapping[str, int]
) -> SpendSummary:
    """Returns the spend summary of a run (DEC-230, DEC-263).

    Args:
        records: Every LLM call of the run, in order.
        state: State of the run; gives each task's QA reviews.
        tool_calls: Tool calls per agent, as the agents' spans count them.

    Returns:
        The summary; an agent appears once it made an LLM or a tool call.
    """
    records = list(records)
    by_agent = {}
    for agent in sorted({r.agent_name for r in records} | {a for a, n in tool_calls.items() if n}):
        totals = _totals(r for r in records if r.agent_name == agent)
        by_agent[agent] = AgentUsage(
            prompt_tokens=totals.prompt_tokens, completion_tokens=totals.completion_tokens,
            llm_calls=totals.calls, tool_calls=tool_calls.get(agent, 0),
            response_cache_hits=totals.response_cache_hits, cost_usd=totals.cost_usd,
        )
    by_step: dict[str, int] = {}
    for r in records:
        step = r.step or "unknown"
        by_step[step] = by_step.get(step, 0) + r.prompt_tokens + r.completion_tokens
    rounds = {task.task_id: task.reviews for task in state.tasks}
    return SpendSummary(
        usage_by_agent=by_agent, tokens_by_step=by_step, qa_rounds=sum(rounds.values()), rounds_by_task=rounds,
    )


def build_report(
    run_id: str, state: ProjectState, records: list[UsageRecord], rates: RateTable | None,
    tool_calls: Mapping[str, int] | None = None,
) -> CostReport:
    """Returns the report of a run from its final state and its LLM calls.

    Args:
        run_id: Id of the run.
        state: Final state; gives the result and the tasks' outcome.
        records: Every LLM call of the run, in order.
        rates: The rate table; None when it could not be loaded.
        tool_calls: Tool calls per agent, for the spend summary; None when
            none were counted.

    Returns:
        The report, with every total computed from ``records``.
    """
    result, reason = state.verdict()
    tasks = []
    for task in state.tasks:
        mine = _totals(r for r in records if r.task_id == task.task_id)
        tasks.append(TaskCost(
            task_id=task.task_id, status=task.status, closed_reason=task.closed_reason,
            verification=task.verification, reviews=task.reviews,
            prompt_tokens=mine.prompt_tokens, completion_tokens=mine.completion_tokens,
            total_tokens=mine.total_tokens, cost_usd=mine.cost_usd,
        ))
    used = {r.model for r in records}
    return CostReport(
        run_id=run_id, result=result, reason=reason,
        **build_summary(records, state, tool_calls or {}).model_dump(),
        agents={name: _totals(r for r in records if r.agent_name == name)
                for name in sorted({r.agent_name for r in records})},
        total=_totals(records),
        tasks=tasks,
        no_task=_totals(r for r in records if r.task_id is None),
        rates={model: rate for model, rate in (rates.models if rates else {}).items() if model in used},
        unpriced_calls=[i for i, r in enumerate(records) if not r.priced],
        usage_missing_calls=[i for i, r in enumerate(records) if r.usage_missing],
        records=records,
    )


def write_report(report: CostReport, folder: Path) -> Path:
    """Writes the report as ``<run_id>.json`` in a folder, creating it.

    Args:
        report: The report.
        folder: Destination folder.

    Returns:
        The file written.

    Raises:
        OSError: If the folder or the file cannot be written.
    """
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{report.run_id}.json"
    path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    return path
