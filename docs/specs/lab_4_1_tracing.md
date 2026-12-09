# Spec: Lab 4.1 — Tracing, token tracking and cost report

- **Status:** approved (2026-11-30)
- **Sources:** lab handout `docs/labs/lab_4_1_tracing.md`, project guide
  (Module 4, `docs/course_reference.txt` Part A4, instructions 22, 24 and 28),
  rubric C4.1 and C4.4; regressions of C2.3, C3.3, C3.5, C3.6
- **Decisions:** DEC-207..DEC-219 (the why lives there; do not repeat it
  here); also DEC-104, DEC-166, DEC-180 (run context, limits)

## Goal

Every run of the team graph produces one root trace in LangSmith with each
PM, Coder (ReACT pass and `reflect`) and QA invocation as a child span,
carrying `agent_name`, `token_count`, `tool_calls` and `duration_ms`. Every
LLM call is recorded as it happens, with its tokens and USD cost per agent,
and each run writes `docs/cost_reports/<run_id>.json` and a per-run
structured log whose totals match the spans. Every agent span and log line
of a task carries its `task_id` and `review_n`, the end of each task and of
the run are log events, and the report breaks the cost down per task.

This spec covers C4.1 and C4.4 together: the span's `token_count` and the
cost report come from the same recorder (DEC-209). There is no later lab
for the rest of Module 4; C4.2, C4.3, C4.5, C4.6, C4.7, C4.8 and C4.9 get
their own specs.

## Lab vs project

| Lab says | Project requires | What we do |
|---|---|---|
| Only `pm_node` and `coder_node` are traced; the QA runs inside the Coder | C4.1: every PM, Coder and QA invocation is a child span | One span per execution of `pm`, `coder`, `reflect`, `qa`; `reflect` is `agent_name="coder"` (DEC-208) |
| `@traceable` wrappers around the original nodes | C4.1: one root, no unrelated traces | No wrappers: LangGraph already traces each node under the graph run; the metadata is attached to those spans (DEC-207) |
| `LANGCHAIN_TRACING_V2`, `LANGCHAIN_PROJECT` | LangSmith's current variables | `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`, `LANGSMITH_ENDPOINT`, placeholders in `.env.example` |
| Metadata `agent_name`, `token_count`, `tool_calls` | C4.1 also requires `duration_ms` | Adds `duration_ms`, and `node` |
| `token_count` taken "from the node's return value"; nothing counts tokens | C4.4: prompt and completion tokens and USD cost recorded after every LLM call | A usage recorder fed after each call (DEC-209, DEC-212) |
| `TracedPipelineState` with `run_id` and `token_log` | C2.2: typed shared state | State unchanged; the recorder lives in the run context (DEC-209) |
| `run_id` set in the state, propagated "into the child span" | C4.1: one root trace | `run_id` is the root run's id, passed in the graph config; it appears in the log, the report and the trace |
| No cost report | C4.4: JSON in `docs/cost_reports/` after every run, totals consistent | `docs/cost_reports/<run_id>.json` written at the end of every run (DEC-212) |
| No structured logs | C4.1: structured logs let an assessor follow the run | JSON line per node invocation in `docs/run_logs/<run_id>.jsonl` (DEC-210) |
| Mocked tests of the helpers and of calls to the originals; live tests with `--run-llm` | Tests must check behavior | Tests read the real run tree and the real recorder through an in-memory tracer and fake models; one live check |
| `TRACE_FINDINGS` dict in `tracing.py` | — | Findings go in `docs/evidence/c4_1/lab_4_1_trace_findings.md` (slowest span, highest-token span) |
| `make_span_metadata` returns a dict; `token_log` entries are dicts | Typed data; tests must check the real shape | `UsageRecord`, the log line (`node`, `task_closed`, `run_finished`) and `CostReport` are Pydantic models, read back with their model in the tests (DEC-214) |
| No notion of a task: spans are only `pm_node` and `coder_node` | Our loop runs `coder → reflect → qa` many times per task and closes tasks inside the QA node (no node for the end of a task) | `task_id` and `review_n` on every agent span and log line; the QA span that closes a task carries `task_status`; `task_closed` and `run_finished` are log events, not spans; the report has a per-task breakdown (DEC-213) |
| Helpers `configure_tracing`, `make_span_metadata`, `new_run_id` | — | `make_span_metadata` and `new_run_id` kept in `orchestration/tracing.py`; `configure_tracing` becomes `tracing_status`, which says why tracing is off (the environment is not touched) |
| `instrumented_pipeline.py` with traced wrappers and its own pipeline | One graph, one root | Not created: the node guard instruments the nodes; `run()` creates and closes a `RunTelemetry` (`orchestration/telemetry.py`) that holds the recorder, the log and the report (DEC-219) |

## Acceptance criteria

`Origin`: `C<x>.<y>` (rubric), `lab` or `ours`.
`Verify`: `unit` (fake model), `integration`, `llm` (real key, `--run-llm`)
or `manual`.

"Fake models" = `tests/fakes.py::ScriptedChatModel` for the PM, the Coder
and the QA, replaying fixed replies that include `usage_metadata`.
"In-memory tracer" = a callback tracer in the test that records every run
(id, parent id, name, metadata, start and end) instead of sending it to
LangSmith. "Two-task run" = the PM returns two tasks; both are approved at
the first review. "Looping run" = one task, the QA sends it back once, then
approves.

### Usage and cost (DEC-209, DEC-212)

Tests in `tests/test_usage.py` and `tests/test_cost_report.py`.

#### AC-4.1-1 — Every LLM call is recorded when it happens

- **Origin:** C4.4
- **Verify:** unit — `test_ac_4_1_1_record_after_each_call`
- **Given** a fake model that, on each call, reads how many records the
  recorder holds before replying
- **When** a run makes several LLM calls
- **Then** that count grows by exactly one per call, so each record exists
  before the next call starts (not summed at the end of the run), and each
  holds `agent_name`, `node`, `task_id` (null for the PM), `model`,
  `prompt_tokens`, `cached_tokens`, `completion_tokens` and `cost_usd`

#### AC-4.1-2 — No LLM call escapes the recorder

- **Origin:** C4.4
- **Verify:** integration — `test_ac_4_1_2_all_calls_recorded`
- **Given** a two-task run and a looping run with fake models that count
  their own invocations (PM, Coder ReACT, `reflect`'s evaluation and
  improvement, QA draft and explanation, and any corrective retry of a
  structured output)
- **When** the run ends
- **Then** the recorder holds exactly as many records as the fake models
  were invoked, and the agents present are `pm`, `coder` and `qa`

#### AC-4.1-3 — Cost is tokens times the configured rates, cached tokens at their own rate

- **Origin:** C4.4, ours (DEC-216)
- **Verify:** unit — `test_ac_4_1_3_cost_from_rates`
- **Given** a rate table with `model-a` at 2.0 USD per million prompt
  tokens, 0.5 per million cached prompt tokens and 8.0 per million
  completion tokens, and `model-b` with no cached rate (2.0 and 8.0)
- **When** `model-a` reports 1000 prompt tokens, 500 completion tokens and
  no cached tokens; then 1000 prompt, 400 of them cached, and 500
  completion; then 300 prompt with 500 cached and no completion tokens; and `model-b` reports 1000
  prompt, 400 of them cached, and 500 completion
- **Then** the records have `cost_usd` 0.006, 0.0054 (600 at 2.0, 400 at
  0.5, 500 at 8.0), 0.00015 (cached tokens capped at the prompt's 300, with
  a WARNING) and 0.006 (no cached rate: cached tokens at the prompt rate),
  all with `priced == true` and each with its `cached_tokens`

#### AC-4.1-4 — A model without a rate, or a response without usage, is flagged, not guessed

- **Origin:** C4.4, ours (DEC-212, DEC-214)
- **Verify:** unit — `test_ac_4_1_4_unpriced_or_missing_usage`
- **Given** a call to a model that is not in the rate table, and a call
  whose response has no `usage_metadata` (or tokens that are not integers)
- **When** both calls are recorded
- **Then** the first record keeps its tokens with `cost_usd == 0` and
  `priced == false`; the second has tokens 0 and `usage_missing == true`;
  the WARNING of the first names the model and the rate file and tells to
  check it ("no rate for model Y: check that the rates in <rate file> are
  up to date"), the WARNING of the second names the model, the run does
  not fail, and the report lists both kinds of call (AC-4.1-7)

#### AC-4.1-5 — An invalid rate table stops the run before any LLM call

- **Origin:** ours (DEC-212, as DEC-180 for the loop settings)
- **Verify:** unit — `test_ac_4_1_5_invalid_rates`
- **Given** a rate table with a negative rate, a missing field or a file
  that is not valid JSON
- **When** `run()` starts
- **Then** the final state has `error` naming the file and the model or
  field, no model was invoked, and the run still writes its report (no
  calls, no rates) and its `run_finished` line with `result == "error"`
  (AC-4.1-8)

#### AC-4.1-6 — The provider's cost is kept as a cross-check

- **Origin:** ours (DEC-212)
- **Verify:** unit — `test_ac_4_1_6_provider_cost`
- **Given** one fake response that carries the provider's cost and one that
  does not
- **When** both calls are recorded
- **Then** the first record has `provider_cost_usd` set and the second has
  it null; neither changes `cost_usd`

#### AC-4.1-7 — Each run writes its cost report

- **Origin:** C4.4
- **Verify:** integration — `test_ac_4_1_7_cost_report_written`
- **Given** a two-task run, with `docs/cost_reports/` pointed at a temp folder
- **When** the run ends, with no call by the test
- **Then** `<run_id>.json` exists and is valid JSON with, per agent
  (`pm`, `coder`, `qa`), `calls`, `prompt_tokens`, `completion_tokens`,
  `cached_tokens`, `total_tokens`, `cost_usd` and `provider_cost_usd`
  (null when no call of the agent carried one), plus the run's `total`
  with the same fields, the rates used, the run's `result` and `reason` (DEC-218), the lists of unpriced calls and of calls without
  usage, and `records`: one
  entry per LLM call, in order, with `agent_name`, `node`, `task_id`, `model`,
  `prompt_tokens`, `cached_tokens`, `completion_tokens`, `cost_usd`,
  `provider_cost_usd` and `priced`, and `tasks` (AC-4.1-27)

#### AC-4.1-8 — The report is written whatever the way the run ends

- **Origin:** C4.4, ours (DEC-218)
- **Verify:** integration — `test_ac_4_1_8_report_on_every_outcome`
- **Given** runs that end `unresolved` (review limit), `unresolved` out of
  time, with an `error` (the PM fails), and with an `error` before the
  graph starts (invalid loop settings, a workspace that cannot be archived)
- **When** each ends
- **Then** each has its report, with the `result` and `reason` it ended
  with and the calls made up to that point (none for the last one)

#### AC-4.1-9 — The totals reconcile with the recorded calls

- **Origin:** C4.4
- **Verify:** integration — `test_ac_4_1_9_totals_reconcile`
- **Given** a looping run and its report, with fake models that count
  their own invocations
- **When** the report's totals are checked against its own `records` list,
  and that list against the recorder's records
- **Then** the report has one `records` entry per model invocation, each
  agent's tokens and cost equal the sum of its entries, the agents' sums
  equal `total`, and `total_tokens == prompt_tokens + completion_tokens`
  everywhere, so an assessor can reconcile the report from the file alone

#### AC-4.1-27 — The report breaks the cost down per task

- **Origin:** C4.4, ours (DEC-213)
- **Verify:** integration — `test_ac_4_1_27_report_per_task`
- **Given** a two-task run (one approved after a review sent it back, one
  `failed` at the review limit)
- **When** the report is read
- **Then** `tasks` has one entry per task with `task_id`, `status`,
  `closed_reason`, `reviews`, `prompt_tokens`, `completion_tokens`,
  `total_tokens` and `cost_usd`, each equal to the sum of the `records`
  with that `task_id`; the PM's records (no task) appear as `no_task`; the
  tasks plus `no_task` add up to `total`

### Tracing (DEC-207, DEC-208, DEC-213)

Tests in `tests/test_tracing.py` with the in-memory tracer.

#### AC-4.1-10 — One root trace per run

- **Origin:** C4.1
- **Verify:** integration — `test_ac_4_1_10_single_root`
- **Given** a looping run
- **When** the tracer's runs are collected
- **Then** exactly one run has no parent, and every other run descends from
  it through parent ids

#### AC-4.1-11 — Every invocation of PM, Coder and QA is a child span

- **Origin:** C4.1
- **Verify:** integration — `test_ac_4_1_11_span_per_invocation`
- **Given** a two-task run and a looping run
- **When** the run ends
- **Then** the spans carrying an `agent_name` are, per node, exactly the
  executions that the progress log shows (two-task run: 1 `pm`, 2 `coder`,
  2 `reflect`, 2 `qa`; looping run: 1 `pm`, 3 `coder`, 3 `reflect`, 3
  `qa`, because it has two tasks and one task is reviewed twice), each a child of the root

#### AC-4.1-12 — Each agent span has the required fields and its task

- **Origin:** C4.1
- **Verify:** integration — `test_ac_4_1_12_span_metadata_fields`
- **Given** the spans of a looping run
- **When** the metadata of each agent span is read
- **Then** it has `agent_name` in `pm`, `coder`, `qa`, `node`,
  `token_count` (integer ≥ 0), `tool_calls` (integer ≥ 0) and `duration_ms`
  (number > 0); `reflect` spans have `agent_name == "coder"` and
  `node == "reflect"`; the `coder`, `reflect` and `qa` spans also have
  `task_id` and `review_n` (the k-th pass and the k-th review of a task share
  `k`), and the `pm` span has neither, so the spans of each task can be
  grouped in the dashboard; a node that made tool calls also has
  `tool_calls_by_name` (tool name → count) and, if any call failed,
  `tool_errors` (integer ≥ 1); both are left out when there is nothing to
  count, to keep the span short

#### AC-4.1-13 — The metadata values are the real ones

- **Origin:** C4.1, C4.4
- **Verify:** integration — `test_ac_4_1_13_span_values_match_calls`
- **Given** fake models with known token counts per call, and a Coder that
  makes a known number of tool calls
- **When** the run ends
- **Then** each span's `token_count` equals the prompt plus completion
  tokens of the records made inside it, and `tool_calls` equals the tool
  calls its node made (the Coder's ReACT tools; the tools of the
  improvement passes that `reflect` runs, 0 when none runs; the QA's MCP
  reads and test runs; 0 for the PM); `tool_calls_by_name` adds up to
  `tool_calls`; and `tool_errors` equals the calls that returned an error
  (an invalid argument, a timeout, a failed read), not the pytest runs
  that finished with failing tests

#### AC-4.1-14 — Spans and cost report agree

- **Origin:** C4.1, C4.4
- **Verify:** integration — `test_ac_4_1_14_spans_match_report`
- **Given** a looping run
- **When** the `token_count` of all agent spans is summed
- **Then** it equals the report's `total.total_tokens`

#### AC-4.1-15 — The QA stays inside the trace

- **Origin:** C4.1
- **Verify:** integration — `test_ac_4_1_15_qa_not_orphaned`
- **Given** a run that uses the real `run_qa` path (its thread and event
  loop, DEC-170) with a fake model
- **When** the tracer's runs are collected
- **Then** the QA's LLM calls and tool runs are descendants of the `qa`
  span; no second root appears

#### AC-4.1-16 — The root trace has the run's id

- **Origin:** C4.1, lab
- **Verify:** integration — `test_ac_4_1_16_run_id_is_root_id`
- **Given** a run
- **When** it ends
- **Then** the root run's id equals the `run_id` in the report and in every
  line of the run log, and it is a valid UUID4 different on each run

#### AC-4.1-24 — The QA span that closes a task says how it ended

- **Origin:** ours (DEC-213)
- **Verify:** integration — `test_ac_4_1_24_closing_span_status`
- **Given** a looping run (the first review sends the task back, the second
  approves it) and a run whose task ends `failed` at the review limit
- **When** the spans are read
- **Then** the QA span of the closing review has `task_status == "done"`
  (or `"failed"` with `closed_reason`), the QA span of the review that sent
  the task back has no `task_status`, and the other spans never have one

#### AC-4.1-29 — The QA's tools are tool spans under its span

- **Origin:** C4.1, ours (DEC-217)
- **Verify:** integration — `test_ac_4_1_29_qa_tool_spans`
- **Given** a run that uses the real `run_qa` path (its thread and event
  loop) with a fake model, so the QA reads the Coder's files by MCP and runs
  pytest
- **When** the tracer's runs are collected
- **Then** each MCP read and each pytest run is a run of type `tool` named
  after the call (`read_file`, `run_pytest`, ...), a descendant of the `qa`
  span, with its arguments as input and its result as output (truncated at
  the tool's own output limit); the count of these runs equals the QA
  span's `tool_calls`; and no second root appears

### Run log (DEC-210, DEC-213)

Tests in `tests/test_run_log.py`.

#### AC-4.1-17 — One structured line per invocation

- **Origin:** C4.1
- **Verify:** integration — `test_ac_4_1_17_run_log_lines`
- **Given** a looping run, with `docs/run_logs/` pointed at a temp folder
- **When** the run ends
- **Then** `<run_id>.jsonl` has one valid JSON line per agent span, in order,
  each with `event == "node"`, `run_id`, `agent_name`, `node`, `task_id`,
  `review_n`, `duration_ms`, `token_count`, `tool_calls` and `status`, and
  the values equal the span's; `tool_calls_by_name` and `tool_errors`
  appear only when the span has them, and the line holds no tool arguments
  or results

#### AC-4.1-18 — A failing node is logged as an error and the trace stays whole

- **Origin:** C4.1, ours
- **Verify:** integration — `test_ac_4_1_18_failed_node_logged`
- **Given** a run where the Coder's pass raises (the node guard turns it
  into `error`, DEC-148)
- **When** the run ends
- **Then** that invocation has a span and a log line with `status == "error"`,
  the later nodes have none, and there is still one root

#### AC-4.1-25 — Closing a task writes a `task_closed` event

- **Origin:** ours (DEC-213, DEC-218)
- **Verify:** integration — `test_ac_4_1_25_task_closed_event`
- **Given** a two-task run where the first task is approved and the second
  ends `failed`; a run out of time with a task in progress; and a run where
  the Coder's pass raises
- **When** each run ends
- **Then** the log has one line with `event == "task_closed"`, `run_id`,
  `task_id`, `status` (`done` or `failed`), `closed_reason` (for `failed`),
  `reviews`, `token_count` and `duration_ms` of the whole task for every
  task that closed, written where the task closes: right after the QA line
  when the QA closes it, by the `out_of_time` node for the tasks it closes,
  and by the node guard for the task of the node that raised; the task's
  `token_count` equals the sum of its agent lines; the line is not a span

#### AC-4.1-26 — The end of the run writes a `run_finished` event with its result

- **Origin:** ours (DEC-213), C3.3
- **Verify:** integration — `test_ac_4_1_26_run_finished_event`
- **Given** runs that end `success`, `unresolved` (review limit and out
  of time) and with an `error`, including one that fails before the graph
  starts
- **When** each ends
- **Then** its log ends with exactly one line with `event == "run_finished"`,
  `run_id`, `result` (`success`, `unresolved` or `error`, the same word as
  the `RESULT:` line of `main.py`), `reason`, `tasks_done`, `tasks_failed`,
  `token_count`, `cost_usd` and `duration_ms`, equal to the cost report's
  totals; an `unresolved` run is never written as `success`

#### AC-4.1-28 — The log and the report read back with their Pydantic models

- **Origin:** ours (DEC-214), C4.4
- **Verify:** integration — `test_ac_4_1_28_read_back_with_models`
- **Given** a two-task run with its `<run_id>.jsonl` and `<run_id>.json`
- **When** every log line is parsed with the log-line model and the report
  with `CostReport`
- **Then** all parse without error, each line is of its declared `event`
  (`node`, `task_closed` or `run_finished`), the report's totals are the
  ones computed from its `records`, and a line or report with a missing
  or extra field is rejected

### Tolerance and configuration (DEC-211)

Tests in `tests/test_telemetry_tolerance.py`; the live check
(`test_ac_4_1_23_live_single_trace`) and the `.env.example` check in
`tests/test_tracing.py`.

#### AC-4.1-19 — A run without tracing configured goes on

- **Origin:** ours (DEC-211)
- **Verify:** integration — `test_ac_4_1_19_no_tracing_key`
- **Given** `LANGSMITH_TRACING` unset (or tracing on with no API key)
- **When** a run executes
- **Then** its final state equals that of the same run with tracing, one
  WARNING says tracing is off, and the cost report and the run log are
  still written

#### AC-4.1-20 — A failure writing the report or the log does not change the run

- **Origin:** ours (DEC-211)
- **Verify:** unit — `test_ac_4_1_20_unwritable_outputs`
- **Given** `docs/cost_reports/` and `docs/run_logs/` that cannot be written
- **When** a run ends
- **Then** the final state, the result and the exit code are the ones the
  run would have had, and a WARNING names each folder that failed; an error
  while building a span's metadata or a log line is logged as a WARNING and
  skipped, the node's update is returned as it was

#### AC-4.1-21 — Instrumentation does not change the result

- **Origin:** ours (regressions of C2.3, C3.3)
- **Verify:** integration — `test_ac_4_1_21_same_result_with_and_without`
- **Given** the two-task, looping and review-limit runs with fake models
- **When** each runs with the recorder and tracing, and without
- **Then** the final states are equal, the step and time limits are
  unchanged and the existing suite stays green

#### AC-4.1-22 — `.env.example` documents the variables with placeholders

- **Origin:** C4.1, C4.6
- **Verify:** unit — `test_ac_4_1_22_env_example`
- **Given** `.env.example`
- **When** it is parsed
- **Then** it has `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`,
  `LANGSMITH_PROJECT`, `LANGSMITH_ENDPOINT`, the path of the rate file and
  the output folders; the key's value is a placeholder, not a real key

### The real dashboard

#### AC-4.1-23 — A real run shows one trace in LangSmith

- **Origin:** C4.1, lab
- **Verify:** llm — `test_ac_4_1_23_live_single_trace` (`--run-llm`,
  reads the trace back through the LangSmith client), and manual: the BST
  demo task, with the trace link, a screenshot and the exported trace in
  `docs/evidence/`
- **Given** a real key and the demo task "binary search tree with insert,
  search and in-order traversal"
- **When** the run ends
- **Then** LangSmith holds one root trace for the `run_id`, every agent span
  has the four fields, the sum of their `token_count` equals the cost
  report's total tokens, and `docs/evidence/c4_1/lab_4_1_trace_findings.md`
  names the slowest span and the highest-token span

## Open technical points

Decided in each task's map, not here:

- Decided (DEC-215, DEC-219): `run()` creates the run's `RunTelemetry`, which hands the graph one LangChain callback; the
  agent comes from the node name LangGraph puts on each call and the
  task from the node guard. To confirm in T1 and T3: that it is reached
  from every path (the PM's `structured_call`, the Coder's
  `create_agent`, `reflect`, and the QA's thread and event loop,
  AC-4.1-2 and AC-4.1-15); a path that is not reached falls back to
  wrapping its model.
- Whether `langchain-openai` exposes OpenRouter's `usage.cost` (AC-4.1-6)
  and the cached tokens (`input_token_details`). If it does not, they are
  read from the raw response; if the response does not carry them either,
  the provider's cost fields are dropped and cached tokens count as 0.
- Where the rate file lives and its format (each model with its prompt,
  cached prompt and completion rates and the date they were checked).
- How the recorder and the spans learn the current `task_id` and `review_n`
  (the node guard already finds the task in progress, DEC-202), and whether
  the root span can carry the run's `result` once it ends; if LangSmith
  does not allow updating it, the result stays in the `run_finished` line
  and the report (AC-4.1-26).
- That the context of the trace survives the QA's thread and event loop
  (AC-4.1-15); it is the likeliest cause of a second root.

## Tasks

Each task covers at least one AC, is reviewable in ~15 minutes and ends in
one commit. Task status: todo | map | in progress | review | done

### T1 — Usage recorder and rate table · done

- **Covers:** AC-4.1-1, AC-4.1-2, AC-4.1-3, AC-4.1-4, AC-4.1-5, AC-4.1-6
- **Map:** to be written when the task starts.

### T2 — Cost report at the end of every run, per agent and per task · done

- **Covers:** AC-4.1-7, AC-4.1-8, AC-4.1-9, AC-4.1-27
- **Map:** to be written when the task starts.

### T3 — One root trace and span metadata, with task fields · done

- **Covers:** AC-4.1-10, AC-4.1-11, AC-4.1-12, AC-4.1-13, AC-4.1-14,
  AC-4.1-16, AC-4.1-24 (the QA's own tools are counted in T3b; the
  Coder's and `reflect`'s here)
- **Map:** approved 2026-11-30.

### T3b — The QA's tools inside the trace · done

- **Covers:** AC-4.1-15, AC-4.1-29 (and the QA part of AC-4.1-13)
- **Map:** approved 2026-11-30.

### T4 — Structured run log and its task and run events · done

- **Covers:** AC-4.1-17, AC-4.1-18, AC-4.1-25, AC-4.1-26, AC-4.1-28
- **Map:** to be written when the task starts.

### T5 — Telemetry never changes the result · done

- **Covers:** AC-4.1-19, AC-4.1-20, AC-4.1-21
- **Map:** to be written when the task starts.

### T6 — Configuration, live run and evidence · done

- **Covers:** AC-4.1-22, AC-4.1-23
- **Map:** approved 2026-12-06.
- **Evidence:** `docs/evidence/c4_1/` (run `a79022a5-5f98-4ef4-b1c2-93c8741c5b85`); the dashboard screenshot and link are optional (the rubric accepts an exported trace) and are left for later.

## Independent review

- **Date:** 2026-12-06
- **Findings and triage:** no blocker for C4.1 or C4.4.
  - Fixed in R1: telemetry errors inside the node guard (now WARNING and
    skipped) and a rate file that is not UTF-8 (now `RatesError`);
    AC-4.1-13 checks each span's tokens against its own model calls;
    AC-4.1-8 and AC-4.1-26 cover a workspace that cannot be archived;
    AC-4.1-20 compares the exit code; per-agent costs add up to the total
    (`math.fsum`); spec text corrected (AC-4.1-11, AC-4.1-20, test file
    names); `docs/cost_reports/` and `docs/run_logs/` ignored by git; the
    mocked tests never trace to LangSmith.
  - Not covered: no mocked test gives `reflect` an improvement pass with
    tool calls (the live run shows 2 tool calls in `reflect`).
  - Backlog / documentation (C4.9): README section on traces, run logs, cost
    reports and the `RATES_FILE` and `LANGSMITH_*` variables.

### R1 — Fixes of the independent review · done

- **Covers:** the findings above.
- **Map:** approved 2026-12-06.
