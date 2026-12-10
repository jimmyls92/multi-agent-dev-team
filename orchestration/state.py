"""Shared project state of the agent team graph (C2.2, DEC-089, DEC-090).

The PM writes the specification and the task list; the Coder reads the
tasks, updates their status and accumulates the code; the QA returns a
report per task (DEC-153). Every model is
Pydantic, so the same schema validates values at run time and serialises
the handoff to JSON (C2.3).

Typical usage example:

    state = ProjectState(requirement="Build a REST API with /health")
    payload = state.model_dump_json()
"""

import operator
from typing import Annotated, Literal

from pydantic import BaseModel, Field, computed_field

from orchestration.a2a import A2AMessage
# DEC-188: the report models live in qa_report.py; re-exported for existing imports.
from orchestration.qa_report import Issue, NonEmptyStr, QAReport, Severity

__all__ = [
    "KIND_SEVERITY",
    "Bug",
    "CoderResult",
    "DefectKind",
    "FailedTest",
    "Issue",
    "NonEmptyStr",
    "ProjectSpec",
    "ProjectState",
    "QAReport",
    "Reflection",
    "ReviewRecord",
    "Severity",
    "SpecCriterion",
    "StepRecord",
    "TaskCriterion",
    "TaskSpec",
    "TaskState",
    "TaskStatus",
]

TaskStatus = Literal["pending", "in_progress", "done", "failed"]
# DEC-232: how the task's code was checked; the routers read only ``status``.
Verification = Literal["approved", "rejected", "unverified", "none"]
# DEC-228: the run's result; ``unresolved`` stays only as an A2A intent.
RunResult = Literal["success", "partially_completed", "error"]


class SpecCriterion(BaseModel):
    """One acceptance criterion of the specification (DEC-083).

    Attributes:
        id: Criterion ID that tasks refer to in ``covers``, e.g. ``"REQ-1"``.
        text: What must hold for the requirement to be met.
    """
    id: NonEmptyStr
    text: NonEmptyStr


class TaskCriterion(BaseModel):
    """One acceptance check of a task, in Given/When/Then form (DEC-095).

    Attributes:
        given: The starting situation, e.g. "the app is running".
        when: The action, e.g. "a client sends GET /health".
        then: The observable result, e.g. "it returns 200 with
            {'status': 'ok'}".
    """
    given: NonEmptyStr
    when: NonEmptyStr
    then: NonEmptyStr


class TaskSpec(BaseModel):
    """One task as planned by the PM: the handoff the Coder consumes (C2.3).

    Attributes:
        task_id: Task ID assigned by code, ``task_1``, ``task_2``... (DEC-090).
        title: Short imperative title.
        description: Self-contained instructions for the Coder.
        acceptance_criteria: Given/When/Then checks the task's code must
            pass (DEC-095).
        covers: IDs of the spec criteria this task covers (DEC-083).
        files: Files the task creates or edits; tasks may share files
            (DEC-084).
        priority: Position in the execution order, 1 runs first (DEC-085).
        merged_from: Original task IDs when the task results from
            consolidation; empty otherwise (DEC-082).
    """
    task_id: NonEmptyStr
    title: NonEmptyStr
    description: NonEmptyStr
    acceptance_criteria: list[TaskCriterion] = Field(min_length=1)
    covers: list[NonEmptyStr] = Field(min_length=1)
    files: list[NonEmptyStr] = Field(min_length=1)
    priority: int = Field(ge=1)
    merged_from: list[NonEmptyStr] = Field(default_factory=list)


class ProjectSpec(BaseModel):
    """The technical specification written by the PM (C2.1, DEC-083).

    It records what the PM decided and is not changed afterwards; execution
    progress lives in ``ProjectState.tasks`` (DEC-090).

    Attributes:
        name: Short name of the project.
        description: What the project does, in one or two sentences.
        details: Markdown with Overview, Functional Requirements,
            Non-Functional Requirements, File Structure and Constraints &
            Assumptions.
        acceptance_criteria: Criteria of the whole requirement, with IDs.
        tasks: The tasks in execution order.
    """
    name: NonEmptyStr
    description: NonEmptyStr
    details: NonEmptyStr
    acceptance_criteria: list[SpecCriterion] = Field(min_length=1)
    tasks: list[TaskSpec]


# --- Coder output (C1.4, C1.5, DEC-065, DEC-078, DEC-107) ------------------


class StepRecord(BaseModel):
    """Record of one action of the loop (C1.4, DEC-065, DEC-078).

    Attributes:
        iteration: Model call that produced the action, starting at 1.
        thought: The ``thought`` argument of the tool call (DEC-072); None
            when the model answered without a tool.
        action: Tool called, ``Finish`` included; None when the model
            answered without a tool.
        action_input: Arguments of the call without ``thought``.
        observation: Text sent back to the model: the tool's result, an
            error, or the nudge (DEC-073). None for the accepted Finish and
            for a text answer at the limit.
        rejected: True when validation rejected the tool call, so the tool
            did not run (DEC-076, DEC-106).
    """
    iteration: int
    thought: str | None = None
    action: str | None = None
    action_input: dict | None = None
    observation: str | None = None
    rejected: bool = False


class CoderResult(BaseModel):
    """Output of one whole task (C1.5, DEC-065).

    Attributes:
        status: How the task ended (DEC-055, DEC-056).
        plan: The plan from the planning step (DEC-071), as a numbered list.
        code: Content of main_file read from disk (DEC-052); empty without one.
        explanation: Explanation from Finish; empty without one.
        result: Output of the last valid execution (DEC-055, DEC-063);
            empty without one.
        main_file: Main file declared in Finish, if any.
        iterations: Model calls made in the tool loop (DEC-070).
        steps: Record of every action.
    """
    status: Literal["success", "failed_execution", "unverified", "max_iterations", "answered"]
    plan: str = ""
    code: str = ""
    explanation: str = ""
    result: str = ""
    main_file: str | None = None
    iterations: int = 0
    steps: list[StepRecord] = Field(default_factory=list)


DefectKind = Literal[
    "logic_error",
    "crash",
    "security",
    "missing_edge_case",
    "unclear_error",
    "missing_type_annotation",
    "style",
    "naming",
    "docstring",
]

# DEC-182: the model picks a kind from definitions; the code fixes its severity.
KIND_SEVERITY: dict[str, Severity] = {
    "logic_error": "High",
    "crash": "High",
    "security": "High",
    "missing_edge_case": "Medium",
    "unclear_error": "Medium",
    "missing_type_annotation": "Low",
    "style": "Low",
    "naming": "Low",
    "docstring": "Low",
}


class Bug(BaseModel):
    """One defect found by the self-evaluation, with its diagnosis (DEC-183, DEC-196).

    Attributes:
        kind: Defect kind; the code maps it to a severity (DEC-182).
        location: File and function.
        evidence: A concrete input and the wrong result it gives.
        cause: Why the code fails.
        fix: The smallest change that fixes it.
    """
    kind: DefectKind
    location: NonEmptyStr
    evidence: NonEmptyStr
    cause: NonEmptyStr
    fix: NonEmptyStr

    @property
    def severity(self) -> Severity:
        """Returns the severity of the bug's kind."""
        return KIND_SEVERITY[self.kind]


class Reflection(BaseModel):
    """The version the reflect node sent to the QA and its evaluation (DEC-172, DEC-196).

    Attributes:
        version: Index of the version sent; 0 is the first pass's.
        high: High bugs of the version sent; None when its evaluation was
            unavailable (DEC-171).
        medium: Medium bugs, as ``high``.
        low: Low bugs, as ``high``.
        bugs: The bugs of the version sent, pending for the correction
            pass (DEC-187); empty when unavailable.
        improvements: Improvement passes run.
    """
    version: int = Field(default=0, ge=0)
    high: int | None = Field(default=None, ge=0)
    medium: int | None = Field(default=None, ge=0)
    low: int | None = Field(default=None, ge=0)
    bugs: list[Bug] = Field(default_factory=list)
    improvements: int = Field(default=0, ge=0)


class FailedTest(BaseModel):
    """A test of the QA that failed in one review (DEC-184).

    Attributes:
        name: The test's name, e.g. ``test_reverse_single``.
        criterion: The acceptance criterion the test checks; empty if
            unknown.
    """
    name: NonEmptyStr
    criterion: str = ""


class ReviewRecord(BaseModel):
    """What happened in one QA review of a task (DEC-184, DEC-194).

    Attributes:
        review: Review number n, starting at 1.
        explanation: The ``explanation`` of the version sent to the QA.
        high: High bugs of the sent version by the self-evaluation; None
            when the evaluation was unavailable (DEC-171).
        medium: Medium bugs, as ``high``.
        low: Low bugs, as ``high``.
        version: Index of the version sent, 0 for the pass before any
            improvement (DEC-172).
        tests_passed: Tests of the QA that passed.
        tests_failed: Tests of the QA that failed.
        failed_tests: Each failed test with its criterion.
    """
    review: int = Field(ge=1)
    explanation: str = ""
    high: int | None = Field(default=None, ge=0)
    medium: int | None = Field(default=None, ge=0)
    low: int | None = Field(default=None, ge=0)
    version: int = Field(default=0, ge=0)
    tests_passed: int = Field(default=0, ge=0)
    tests_failed: int = Field(default=0, ge=0)
    failed_tests: list[FailedTest] = Field(default_factory=list)


class TaskState(TaskSpec):
    """A task plus its execution status and result, updated by the Coder (C2.2).

    Attributes:
        status: Where the task stands in the execution.
        result: The Coder's output for the task; None until the Coder runs
            it, or after a fatal error (DEC-102, DEC-107).
        history: One record per QA review of the task, oldest first
            (DEC-184).
        reflection: What the reflect node sent in the current review;
            None before it runs (DEC-196).
        reviews: QA reviews of the task so far, n (DEC-163, DEC-178).
        qa_report: The QA's report of the last review; None before the
            first (DEC-178).
        closed_reason: Why the task closed unapproved, e.g. "review limit
            reached" or "out of time"; empty while open or once done
            (DEC-198).
        error_class: Class of the failure that closed the task (e.g.
            ``transient``, ``circuit_open``); empty when no call failed
            (DEC-228, DEC-248).
        verification: The QA's last verdict on the code: ``approved``
            (its tests pass), ``rejected`` (they ran and failed),
            ``unverified`` (the QA could not review it) or ``none`` (never
            reviewed) (DEC-232, DEC-250).
        coder_failure: The class of the last Coder pass that failed after
            writing files, whose files went to the QA as they were; empty
            when no pass did (DEC-231, DEC-253).
    """
    status: TaskStatus = "pending"
    result: CoderResult | None = None
    history: list[ReviewRecord] = Field(default_factory=list)
    reflection: Reflection | None = None
    reviews: int = Field(default=0, ge=0)
    qa_report: QAReport | None = None
    closed_reason: str = ""
    error_class: str = ""
    verification: Verification = "none"
    coder_failure: str = ""


class RunFiles(BaseModel):
    """Where a run left its records, for the final report (DEC-251).

    Attributes:
        run_id: Id of the run; also the id of its root trace (DEC-207).
        run_log: Path of the run log.
        cost_report: Path of the cost report.
        tracing_off: Why the run has no LangSmith trace, or None when it
            is traced (DEC-288).
    """
    run_id: str
    run_log: str
    cost_report: str
    tracing_off: str | None = None


class ProjectState(BaseModel):
    """State shared by every node of the graph (C2.2, DEC-090).

    Nodes return partial updates; ``progress`` and ``messages`` are appended
    through their reducer and every other field is replaced.

    Attributes:
        requirement: The user's original requirement; never changed.
        spec: The PM's specification; None until the PM succeeds.
        tasks: The handoff task list with each task's status.
        code: Accumulated code output, file path to content.
        progress: Chronological progress notes of every node.
        messages: A2A messages between the agents, in send order; nodes
            append through ``orchestration.a2a.send`` only (DEC-175).
        error: Empty on success; the failure message otherwise (DEC-087).
        deadline: ``time.monotonic()`` value at which the run is out of
            time; None without a time limit. The routers check only this
            (DEC-168, DEC-198).
        deadline_at: The same moment as a local ISO time, for people only.
        run_files: Where the run's log and cost report are; set when the
            run ends (DEC-251).
        outcome: Computed: the run's result, as ``verdict`` (DEC-181,
            DEC-228).
    """
    requirement: NonEmptyStr
    spec: ProjectSpec | None = None
    tasks: list[TaskState] = Field(default_factory=list)
    code: dict[str, str] = Field(default_factory=dict)
    progress: Annotated[list[str], operator.add] = Field(default_factory=list)
    messages: Annotated[list[A2AMessage], operator.add] = Field(default_factory=list)
    error: str = ""
    deadline: float | None = None
    deadline_at: str = ""
    run_files: RunFiles | None = None

    @computed_field
    @property
    def outcome(self) -> RunResult:
        """Returns the run's result: ``success`` only when the QA approved every task (DEC-165, DEC-228)."""
        return self.verdict()[0]

    def verdict(self) -> tuple[RunResult, str]:
        """Returns the run's result and why, the words ``main.py`` prints (DEC-218, DEC-228).

        Returns:
            ``("error", the error)`` when the system could not do its work;
            ``("success", "")`` when the QA approved every task; otherwise
            ``("partially_completed", reason)`` naming the tasks not
            approved, or saying no task was planned. C3.3: a task that is
            not ``done`` is never a success.
        """
        if self.error:
            return "error", self.error
        if self.tasks and all(task.status == "done" for task in self.tasks):
            return "success", ""
        if not self.tasks:
            return "partially_completed", "no tasks were planned"
        open_tasks = [task.task_id for task in self.tasks if task.status != "done"]
        return "partially_completed", f"{', '.join(open_tasks)} not approved"

    def final_report(self) -> str:
        """Returns what the run built and what is missing (DEC-165, DEC-181, DEC-228).

        Returns:
            The result; one row per task (done; failed with its class and
            reason, the review it stopped at and its blocking issues; not
            attempted); each file with "approved by the QA" or "not
            verified", from its task's ``verification`` (DEC-232); and
            where the run log, the cost report and the trace are, or that
            tracing was off (DEC-288).
        """
        result, reason = self.verdict()
        lines = [f"Result: {result}" + (f" — {reason}" if reason else "")]
        if self.tasks:
            lines.append("Tasks:")
        for task in self.tasks:
            lines += _task_rows(task)
        if self.code:
            approved = {name for task in self.tasks if task.verification == "approved" for name in task.files}
            lines.append("Files:")
            lines += [f"  {name} — {'approved by the QA' if name in approved else 'not verified'}"
                      for name in self.code]
        if self.run_files is not None:
            # DEC-288: never point at a trace that was not recorded.
            trace = (f"off ({self.run_files.tracing_off})" if self.run_files.tracing_off
                     else f"trace {self.run_files.run_id}")
            lines += [f"Run log: {self.run_files.run_log}", f"Cost report: {self.run_files.cost_report}",
                      f"LangSmith: {trace}"]
        return "\n".join(lines)


def _task_rows(task: TaskState) -> list[str]:
    """Returns the rows of one task in the final report.

    Args:
        task: A task of the final state.

    Returns:
        Its line and, for a failed task that was reviewed, its blocking
        issues (or "no issue reported").
    """
    if task.status == "done":
        if task.coder_failure:  # DEC-231: the QA's tests approved files of a pass that failed
            return [f"  {task.task_id} — done (approved after a Coder failure: {task.coder_failure})"]
        return [f"  {task.task_id} — done (approved by the QA)"]
    if task.status == "pending":
        return [f"  {task.task_id} — not attempted"]
    kind = f" ({task.error_class})" if task.error_class else ""
    reason = task.closed_reason or task.status
    rows = [f"  {task.task_id} — {task.status}{kind}: {reason}; "
            f"verification {task.verification}; stopped at review {task.reviews}"]
    issues = task.qa_report.issues if task.qa_report else []
    rows += [f"      [{i.severity}] {i.location}: {i.description}" for i in issues]
    if not issues:
        rows.append("      no issue reported" if task.reviews else "      not reviewed by the QA")
    return rows
