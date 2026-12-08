# Spec: Lab 4.2 — Retries, circuit breaker and graceful degradation

- **Status:** approved (2026-12-08)
- **Sources:** project guide (Module 4, `docs/course_reference.txt` Part A4,
  instruction 23 and the technical requirements), rubric C4.2 and C4.3;
  regressions of C1.4, C3.1, C3.3, C4.1 and C4.4. There is no lab handout:
  Module 4 has only Lab 4.1, and the rest of the module is split into our own
  specs (4.2 resilience, 4.3 cache and cost, 4.4 delivery).
- **Decisions:** DEC-220..DEC-229, DEC-231..DEC-236 (the why lives there; do
  not repeat it here); also DEC-088, DEC-168, DEC-171, DEC-202, DEC-211,
  DEC-213. Backlog folded in: IMP-026 (classification), IMP-027 (settled by
  DEC-234), IMP-029 (result on the root span), IMP-030 (why the QA could not
  review). Not in this spec: IMP-028 (LangSmith send retries), IMP-031 (wait
  for the cool-down), IMP-032 (one time budget, see DEC-236). DEC-224 (cache)
  and DEC-230 (spend per agent) belong to Lab 4.3.

## Goal

Every LLM call and every tool call goes through one resilient wrapper that
classifies the failure, retries transient and unknown ones at most 3 times
with exponential backoff and jitter, and feeds a circuit breaker per model
(and one for MCP reads) that opens after 3 consecutive failed calls,
half-opens after a configurable cool-down and logs each transition at
WARNING. When something fails for good, the node guard asks one table
whether to stop the run or close only the task; the run never crashes, ends
`success`, `partially_completed` or `error`, and the final report says what
was built, what was verified and what is missing.

## Guide vs project

| Guide / rubric says | Project situation | What we do |
|---|---|---|
| Wrap all LLM and tool calls with retries, max 3, backoff with jitter (instruction 23) | `ChatOpenAI` retries on its own (2 retries), invisible; nothing else retries | `call_resilient` is the only retry layer; `ChatOpenAI(max_retries=0)`; `Retry-After` honoured (DEC-233, DEC-234) |
| Retry wraps individual calls, not the agent loop | Agents call the model through `create_agent` (ReACT, `structured_call`) and one direct `with_structured_output` | A `wrap_model_call` middleware in every `create_agent` plus a direct wrap of the planning call (DEC-233) |
| "Tool calls" are retried | A failing script or failing `pytest` is a result the agents act on | Only infrastructure failures of a tool are retried (`OSError`, MCP); results are not (DEC-220) |
| Rubric: a simulated transient failure is retried | The assessor may force failures with generic exceptions | Unknown errors are retried like transient ones (DEC-227) |
| Breaker opens after 3 consecutive failures | One call makes up to 4 attempts | "3 failures" = 3 calls that failed after their retries; permanent errors do not count (DEC-226, DEC-229) |
| Half-open after a configurable cool-down | — | `BREAKER_COOLDOWN`; the probe is one attempt without retries (DEC-226) |
| Open circuit returns a cached result or a structured error, never crashes | No cache yet (Lab 4.3) | `StructuredError` now; the cache plugs into the same branch in Lab 4.3 (DEC-223) |
| One breaker (implicit) | PM, Coder and QA use different models | One breaker per model id plus `mcp`, registry per run (DEC-222, DEC-235) |
| — | Any node exception writes `error` and ends the run (DEC-202) | `degrade(error, node, task)` decides `stop_run` or `close_task` (DEC-228) |
| C3.3: never claim success with unresolved issues | `unresolved` mixes "the system failed" and "not every task approved" | Results `success`, `partially_completed`, `error`; tasks get `verification` (DEC-228, DEC-232). The A2A intent `unresolved` is not renamed |
| — | A Coder pass that raises loses the files it wrote | A degraded pass with files goes to the QA, without Reflect (DEC-231) |
| — | A breaker open at the end of a run is forgotten | The next run starts it `suspect` (DEC-235) |

## Acceptance criteria

`Origin`: `C<x>.<y>` (rubric), `lab` or `ours`.
`Verify`: `unit` (fake model), `integration`, `llm` (real key, `--run-llm`)
or `manual`.

"Fake models" = `tests/fakes.py::ScriptedChatModel`. "Faulty fake" = a
scripted fake that raises a given exception on given call numbers and
replies normally on the others. "Injected clock" = the wrapper's clock,
sleep and random source replaced by the test, so no test waits for real.
"Transient error" = an `openai.APIConnectionError`, `APITimeoutError`,
`RateLimitError` (429) or `InternalServerError` (5xx) built in the test.
"Failed call" = a call to `call_resilient` that ends without a result after
its retries.

### Classification and retries (DEC-220, DEC-221, DEC-227, DEC-234)

Tests in `tests/test_error_handling.py`.

#### AC-4.2-1 — Every error gets one class

- **Origin:** ours (IMP-026), C4.2
- **Verify:** unit — `test_ac_4_2_1_classify_error`
- **Given** one instance of each of: `APIConnectionError`, `APITimeoutError`,
  `RateLimitError`, `InternalServerError`, `BadRequestError` (400),
  `UnprocessableEntityError` (422), `AuthenticationError` (401),
  `PermissionDeniedError` (403), `NotFoundError` (404), a missing API key
  (`EnvironmentError` from `get_chat_model`), `OSError`, `McpError`,
  `TypeError`, `AttributeError` and a plain `Exception`
- **When** `classify_error` reads each one
- **Then** the first four and `OSError` and `McpError` are `transient`; 400
  and 422 are `permanent_request`; 401, 403, 404 and the missing key are
  `permanent_config`; `TypeError`, `AttributeError` and `Exception` are
  `unknown`

#### AC-4.2-2 — A transient failure is retried and the call succeeds

- **Origin:** C4.2
- **Verify:** unit — `test_ac_4_2_2_transient_then_success`
- **Given** a call that raises a transient error on its first two attempts
  and returns a value on the third, with the injected clock
- **When** it goes through `call_resilient`
- **Then** the value is returned, the call ran 3 times, and 2 WARNING
  records were logged (the node's `retries` count arrives in T3), each
  naming the key, the attempt
  (`2 of 4`, `3 of 4`), the error class and type, and the wait

#### AC-4.2-3 — A persistent failure stops at the bound

- **Origin:** C4.2
- **Verify:** unit — `test_ac_4_2_3_persistent_failure_stops`
- **Given** a call that always raises a transient error
- **When** it goes through `call_resilient` with the default settings
- **Then** it ran exactly 4 times (1 + 3 retries) and a `StructuredError`
  is raised with class `transient`, the key, the reason and `retries=3`

#### AC-4.2-4 — An unknown error is retried like a transient one

- **Origin:** C4.2 (DEC-227)
- **Verify:** unit — `test_ac_4_2_4_unknown_is_retried`
- **Given** a call that raises `RuntimeError("boom")` on its first attempt
  and then succeeds
- **When** it goes through `call_resilient`
- **Then** it succeeds after 1 retry and the WARNING names `unknown` and
  `RuntimeError`

#### AC-4.2-5 — A permanent error is not retried

- **Origin:** ours (DEC-220)
- **Verify:** unit — `test_ac_4_2_5_permanent_not_retried`
- **Given** a call that raises a 401 (and, in a second case, a 400)
- **When** it goes through `call_resilient`
- **Then** it ran once, no retry WARNING was logged and the
  `StructuredError` has class `permanent_config` (`permanent_request`)

#### AC-4.2-6 — Backoff is exponential, has jitter and a cap

- **Origin:** C4.2
- **Verify:** unit — `test_ac_4_2_6_backoff_with_jitter`
- **Given** a call that always fails, `RETRY_BASE_DELAY=1`,
  `RETRY_MAX_DELAY=8`, and an injected random source
- **When** it runs once with the random source at its lowest value and once
  at its highest
- **Then** each wait `n` (1..3) lies within `[0.5, 1] × min(8, 2^(n-1))`
  seconds, the waits of the two runs differ (jitter), each wait is longer
  than the previous one in the same run at the same random value
  (exponential), and with `RETRY_BASE_DELAY=4`, `RETRY_MAX_DELAY=5` no wait
  exceeds 5 s (cap)

#### AC-4.2-7 — `Retry-After` replaces the computed wait, within the cap

- **Origin:** ours (DEC-234)
- **Verify:** unit — `test_ac_4_2_7_retry_after_honoured`
- **Given** a `RateLimitError` whose response carries `Retry-After: 3`, then
  one carrying `Retry-After: 120`, with `RETRY_MAX_DELAY=8`
- **When** each goes through `call_resilient`
- **Then** the first wait is 3 s and the second is 8 s

#### AC-4.2-8 — No wait or attempt passes the run's deadline

- **Origin:** ours (DEC-221, DEC-236)
- **Verify:** unit — `test_ac_4_2_8_deadline_stops_retries`
- **Given** a run deadline 1.5 s away on the injected clock and a call that
  always fails, whose second wait would be 2 s
- **When** it goes through `call_resilient`
- **Then** it ran 2 times (no attempt after the wait that does not fit) and
  the `StructuredError` has class `deadline`

#### AC-4.2-9 — Retry settings are read and checked at start-up

- **Origin:** C4.2, ours (DEC-236)
- **Verify:** unit — `test_ac_4_2_9_retry_settings`
- **Given** the environment without the variables, then with
  `RETRY_MAX=0`, then `RETRY_MAX=4`, then `LLM_TIMEOUT=600` and
  `RUN_TIMEOUT=60`
- **When** the run settings are loaded
- **Then** the defaults are `RETRY_MAX=3`, `RETRY_BASE_DELAY=1`,
  `RETRY_MAX_DELAY=8`, `BREAKER_COOLDOWN=30`; `RETRY_MAX=0` makes one
  attempt per call; `RETRY_MAX=4` is rejected with a `ValueError` naming the
  limit of 3; the last case loads but logs one WARNING that a call with its
  retries can outlast the run

### Circuit breaker (DEC-222, DEC-223, DEC-226, DEC-229, DEC-235)

Tests in `tests/test_circuit_breaker.py`.

#### AC-4.2-10 — The breaker opens after 3 consecutive failed calls

- **Origin:** C4.3
- **Verify:** unit — `test_ac_4_2_10_opens_after_three_calls`
- **Given** a closed breaker for model `m` and a call that always raises a
  transient error, with the injected clock
- **When** `call_resilient` is called 3 times with key `m`
- **Then** the underlying call ran 12 times, the breaker is `open` after the
  third failed call and not before, and exactly one WARNING logs
  `closed -> open` with the key and the cool-down

#### AC-4.2-11 — A success resets the count

- **Origin:** C4.3
- **Verify:** unit — `test_ac_4_2_11_success_resets`
- **Given** a closed breaker
- **When** 2 calls fail, 1 succeeds and 2 more fail
- **Then** the breaker is still `closed`

#### AC-4.2-12 — An open breaker makes no call and returns a structured error

- **Origin:** C4.3
- **Verify:** unit — `test_ac_4_2_12_open_fails_fast`
- **Given** an open breaker for `m` inside its cool-down
- **When** `call_resilient` is called with key `m`
- **Then** the underlying call is not invoked, no wait happens, and a
  `StructuredError` is raised with class `circuit_open`, the key, the reason
  of the last failure and when the next probe is allowed

#### AC-4.2-13 — Half-open after the cool-down; the probe decides

- **Origin:** C4.3
- **Verify:** unit — `test_ac_4_2_13_half_open_probe`
- **Given** an open breaker and `BREAKER_COOLDOWN=30`, with the injected
  clock moved 30 s forward
- **When** the next call is a success (in a second case, a transient failure)
- **Then** a WARNING logs `open -> half_open`; the probe ran exactly once
  (no retries); on success a WARNING logs `half_open -> closed` and the
  breaker is `closed`; on failure a WARNING logs `half_open -> open` and a
  new cool-down starts. At 29 s the breaker is still `open`

#### AC-4.2-14 — Only transient and unknown failures count

- **Origin:** ours (DEC-229)
- **Verify:** unit — `test_ac_4_2_14_permanent_does_not_count`
- **Given** a closed breaker
- **When** 3 calls fail with a 400 and 3 more with a 401
- **Then** the breaker is still `closed`

#### AC-4.2-15 — One breaker per key; one registry per run

- **Origin:** ours (DEC-222, DEC-235)
- **Verify:** unit — `test_ac_4_2_15_breakers_are_isolated`
- **Given** the breaker of model `a` open
- **When** calls with keys `b` and `mcp` are made, and later a new run
  context is created (without a saved state file)
- **Then** `b` and `mcp` calls run normally, and in the new run every
  breaker starts `closed`

### Every call goes through the wrapper (DEC-233, DEC-234, DEC-225)

Tests in `tests/test_resilient_calls.py`.

#### AC-4.2-16 — Every LLM call site retries

- **Origin:** C4.2
- **Verify:** integration — `test_ac_4_2_16_every_llm_call_retries`
- **Given** a run with fake models, parametrized over each LLM call site:
  PM spec, PM tasks, Coder plan, Coder ReACT, Reflect evaluation, Reflect
  improvement, QA test draft and QA explanation; at that site the faulty
  fake raises one transient error
- **When** the run ends
- **Then** the result, the tasks and the code are the same as in the same run
  without the fault, the faulty model was invoked exactly once more, and
  the span of the node that made the call has `retries=1`

#### AC-4.2-17 — A retry does not replay the agent loop

- **Origin:** C4.2, C1.4 (regression)
- **Verify:** integration — `test_ac_4_2_17_no_loop_replay`
- **Given** a Coder ReACT pass whose fake fails its third model call twice
  with a transient error, then continues
- **When** the pass runs
- **Then** every tool of the pass ran exactly as many times as in the pass
  without faults, the messages contain no duplicate tool call, and the
  10-iteration limit counts answered model calls only (a scripted fake that
  never finishes still stops at 10 answered calls, with retries in between)

#### AC-4.2-18 — The OpenAI client does not retry on its own

- **Origin:** C4.2 (DEC-234)
- **Verify:** unit — `test_ac_4_2_18_client_has_no_own_retries`
- **Given** `get_chat_model` with a test key and an HTTP transport in the test
  that answers 500 to every request and counts them
- **When** the model is invoked once outside `call_resilient`
- **Then** the transport received exactly one request

#### AC-4.2-19 — Tool infrastructure failures retry; tool results do not

- **Origin:** C4.2 (DEC-220)
- **Verify:** unit — `test_ac_4_2_19_tool_retries`
- **Given** a `write_file` handler that raises `OSError` twice and then
  works; then an `exec_python` of a script that exits with an error; then a
  `pytest` run with a failing test
- **When** each is run through `dispatch_tool` (the first two) and the QA's
  test run (the third)
- **Then** the file is written after 2 retries and the outcome is a success;
  the script ran once and its error is the outcome; `pytest` ran once

#### AC-4.2-20 — MCP reads retry and have their own breaker

- **Origin:** C4.2, C4.3
- **Verify:** unit — `test_ac_4_2_20_mcp_read_retries`
- **Given** a `read_multiple_files` whose session raises `McpError` once and
  then works; then one that always raises it
- **When** the QA reads the task's files
- **Then** the first read succeeds after 1 retry; after 3 failed reads the
  breaker `mcp` is `open` and the LLM breakers are untouched

#### AC-4.2-21 — Retries are counted in the span and the log, not in the cost

- **Origin:** C4.2 (DEC-225), C4.1 and C4.4 (regression)
- **Verify:** integration — `test_ac_4_2_21_retries_visible`
- **Given** a looping run where the Coder's model fails twice and the QA's
  once with a transient error
- **When** the run ends
- **Then** the Coder span and its log line have `retries=2`, the QA's have
  `retries=1`, the other spans have `retries=0`, and the cost report has
  exactly as many LLM calls as answered calls (the failed attempts are not
  billed or counted)

### Degradation (DEC-223, DEC-228)

Tests in `tests/test_degradation.py`.

#### AC-4.2-22 — One table decides stop or close

- **Origin:** ours (DEC-228)
- **Verify:** unit — `test_ac_4_2_22_degrade_table`
- **Given** every pair of node (`pm`, `coder`, `reflect`, `qa`) and class
  (`transient`, `unknown`, `circuit_open`, `deadline`, `permanent_request`,
  `permanent_config`)
- **When** `degrade(error, node)` decides
- **Then** `pm` is always `stop_run`; `reflect` is always `skip`;
  `permanent_config` in `coder` or `qa` is `stop_run`; every other pair is
  `close_task`. The parametrized cases are this table, written once in the
  test

#### AC-4.2-23 — A failed call closes only its task and the run goes on

- **Origin:** C4.3, ours (DEC-228)
- **Verify:** integration — `test_ac_4_2_23_close_task_and_continue`
- **Given** a two-task run where every Coder model call of task 1 fails with
  a transient error (before any file is written) and task 2 works
- **When** the run ends
- **Then** `graph.invoke` returned normally; task 1 is `failed` with a
  `closed_reason` naming the class and the reason, `verification="none"`;
  Reflect and the QA did not run for task 1; task 2 is `done`; `error` is
  empty and the result is `partially_completed`

#### AC-4.2-24 — An open circuit never crashes the run

- **Origin:** C4.3
- **Verify:** integration — `test_ac_4_2_24_open_circuit_no_crash`
- **Given** a four-task run where the Coder model fails for good during tasks
  1 to 3 (one failed call each closes its task; the third opens the breaker)
  and the cool-down is longer than the run
- **When** task 4 starts
- **Then** task 4's model is not invoked, task 4 closes `failed` with class
  `circuit_open`, the run returns normally with `partially_completed`, and
  no traceback-level log record comes from the graph

#### AC-4.2-25 — A configuration failure stops the run; Reflect is skipped

- **Origin:** ours (DEC-228)
- **Verify:** integration — `test_ac_4_2_25_config_failure_stops`
- **Given** three runs: the PM's model raises a 401; the Coder's model of
  task 2 raises a 404 after task 1 was approved; Reflect's model raises a
  401
- **When** each run ends
- **Then** the first ends `error` with no task attempted; the second ends
  `error`, task 1 stays `done` with its code, task 2 is `failed` and the rest
  `pending`; the third skips Reflect, the Coder's version goes to the QA and
  the run ends `success`

#### AC-4.2-26 — The failure is recorded in the span and the log

- **Origin:** C4.1 (regression), ours (DEC-228)
- **Verify:** integration — `test_ac_4_2_26_failure_in_telemetry`
- **Given** the run of AC-4.2-23
- **When** it ends
- **Then** the Coder span of task 1 and its log line carry `error_class`,
  `degradation="close_task"`, `retries` and `closed_reason`, and the
  `task_closed` line carries the same class and reason

### Result and report (DEC-228, DEC-232, IMP-029, IMP-030)

Tests in `tests/test_final_report.py` and the existing `tests/test_main.py`,
`tests/test_run_log.py`, `tests/test_cost_report.py`.

#### AC-4.2-27 — Three results; only full approval is success

- **Origin:** C3.3 (regression), ours (DEC-228)
- **Verify:** unit — `test_ac_4_2_27_three_results`
- **Given** states: all tasks `done`; one `failed` at the review limit; one
  closed `out of time`; no task planned; none approved; `error` set
- **When** `verdict()` and `main` read them
- **Then** the results are `success`, then `partially_completed` four times,
  then `error`; `main` prints `RESULT: ...` with that word and exits 0 only
  for `success`. The word `unresolved` no longer appears as a result in the
  log, the cost report or the README (the A2A intent keeps its name)

#### AC-4.2-28 — Each task says how it was verified

- **Origin:** ours (DEC-232)
- **Verify:** integration — `test_ac_4_2_28_verification_field`
- **Given** a run whose tasks end: approved by the QA; rejected at the review
  limit with tests that ran; closed because the QA could not produce
  runnable tests; failed before writing code
- **When** the run ends
- **Then** their `verification` is `approved`, `rejected`, `unverified` and
  `none`; `status` is `done` for the first and `failed` for the others; the
  field is in `task_closed`, the cost report's task entry and the QA span

#### AC-4.2-29 — The final report says what was built and what is missing

- **Origin:** ours (DEC-228)
- **Verify:** unit — `test_ac_4_2_29_final_report`
- **Given** a `partially_completed` state with one task approved, one failed
  with class `transient` and one not attempted, and files from the first two
- **When** the final report is built
- **Then** it has one row per task (done; failed with class and reason; not
  attempted), each file with "approved by the QA" or "not verified" taken
  from its task's `verification`, and the paths of the run log and the cost
  report and the trace id

#### AC-4.2-30 — The result is on the root span

- **Origin:** C4.1, C3.3 (IMP-029)
- **Verify:** integration — `test_ac_4_2_30_result_on_root_span`
- **Given** a `partially_completed` run with the in-memory tracer
- **When** it ends
- **Then** the root run's metadata has `result`, `reason`, `tasks_done`,
  `tasks_failed` and its tags include `result:partially_completed`; a
  failure while writing them is logged and leaves the result unchanged
  (DEC-211)

#### AC-4.2-31 — The reason why the QA could not review is kept

- **Origin:** C3.3 (IMP-030)
- **Verify:** integration — `test_ac_4_2_31_qa_reason_kept`
- **Given** a run where the QA cannot produce runnable tests for a task
- **When** the run ends
- **Then** the task's `closed_reason`, its `task_closed` line and its cost
  report entry contain the QA's last error (cut to a safe length), not only
  "the QA could not review it"

### Degraded Coder pass (DEC-231)

Tests in `tests/test_degradation.py`.

#### AC-4.2-32 — A pass that wrote files goes to the QA, without Reflect

- **Origin:** ours (DEC-231), C3.1 (regression)
- **Verify:** integration — `test_ac_4_2_32_degraded_pass_to_qa`
- **Given** a Coder pass that writes a correct file and then fails for good
  with a transient error before `Finish`
- **When** the run continues
- **Then** Reflect does not run, the QA's review runs the written file in a
  real subprocess and approves it, the task is `done` with `verification="approved"`,
  and the final report says "approved after a Coder failure"

#### AC-4.2-33 — A degraded pass that writes nothing closes the task

- **Origin:** ours (DEC-231)
- **Verify:** integration — `test_ac_4_2_33_no_degraded_loop`
- **Given** a degraded pass whose file the QA rejects, and a second pass that
  fails before writing anything
- **When** the run continues
- **Then** the task closes `failed` after the second pass with
  `verification="rejected"`, and the Coder ran exactly twice for it

#### AC-4.2-34 — Written files are known without the agent's messages

- **Origin:** ours (DEC-231)
- **Verify:** unit — `test_ac_4_2_34_written_files_registry`
- **Given** a pass in which `dispatch_tool` writes two files and the agent
  then raises
- **When** the Coder node builds its degraded update
- **Then** the update lists both files with the content on disk, taken from
  the registry of writes, not from the messages

### Memory across runs (DEC-235)

Tests in `tests/test_circuit_breaker.py`.

#### AC-4.2-35 — A breaker left open starts the next run as suspect

- **Origin:** ours (DEC-235)
- **Verify:** unit — `test_ac_4_2_35_suspect_next_run`
- **Given** a run that ends with the breaker of `m` open, and a second run
  started 10 minutes later on the injected clock
- **When** the second run's first call with key `m` fails after its 3
  retries (in a second case, succeeds)
- **Then** the second run logs one WARNING that `m` starts `suspect`; the
  first call still made 4 attempts (C4.2 intact); on failure the breaker
  opens at once (`suspect -> open`) instead of after 3 calls; on success it
  is `closed`

#### AC-4.2-36 — An old or broken state file is ignored

- **Origin:** ours (DEC-235)
- **Verify:** unit — `test_ac_4_2_36_stale_state_ignored`
- **Given** a state file saved 2 hours earlier, then a file that is not valid
  JSON, then no file
- **When** a run starts
- **Then** every breaker starts `closed`; the broken file logs one WARNING
  and the run does not fail

### Live check

#### AC-4.2-37 — A real run with an unreachable provider degrades cleanly

- **Origin:** C4.2, C4.3
- **Verify:** manual — `OPENROUTER_BASE_URL=http://127.0.0.1:9 python main.py "<fixture requirement>"`
- **Given** the real models and an address where nothing listens
- **When** the run executes
- **Then** the log shows a WARNING per retry with growing waits, the PM's
  call fails after 3 retries, the run prints `RESULT: error` with the class
  and reason and exits non-zero without a traceback, and the cost report and
  the run log are written. The output is saved in
  `docs/evidence/lab_4_2/unreachable_provider.md`

## Tasks

Each task covers at least one AC, is reviewable in ~15 minutes and ends in one commit.
Task status: todo | map | in progress | review | done

### T1 — Classification, retries and backoff · done

- **Covers:** AC-4.2-1 to AC-4.2-9
- **Map** (approved 2026-12-08):
  - `orchestration/error_handling.py` (new): `ErrorClass`,
    `classify_error`, `StructuredError`, `RunResilience` (context variable,
    DEC-237), `call_resilient` without the breaker
  - `orchestration/settings.py` (modified): `LoopSettings` → `RunSettings`
    with the retry settings (DEC-238), `int_setting(maximum=)`,
    `timeout_warning` (DEC-236)
  - `orchestration/graph.py` (modified): `_run` logs the start-up warning
  - `llm_client.py` (modified): `MissingApiKeyError` (DEC-239)
  - `.env.example` (modified): the four new variables
- **Run it yourself:** `pytest tests/test_error_handling.py -o log_cli=true
  --log-cli-level=WARNING -k "transient or deadline"` shows the WARNING
  lines
- **Review notes:** AC-4.2-2 no longer asks the call's result for its
  retries: the count goes to the node's stats in T3. A wait that does not
  fit before the deadline is not shortened; the call ends with `deadline`.
  A status error not in the table (e.g. 409) is `unknown`.

### T2 — Circuit breaker and per-run registry · done (d8c0d01)

- **Covers:** AC-4.2-10 to AC-4.2-15
- **Map** (approved 2026-12-08):
  - `orchestration/error_handling.py` (modified): `CircuitBreaker`
    (`before_call`, `record_success`, `record_failure`),
    `FAILURE_THRESHOLD`, `RunResilience.breaker`, `StructuredError.retry_at`,
    `reset_default_resilience`; `call_resilient` asks the breaker first
  - `orchestration/graph.py` (modified): `_run` activates a
    `RunResilience` with the settings and the run's deadline
  - `tests/conftest.py` (modified): `_fresh_resilience`;
    `tests/resilience_helpers.py` (new): the fakes shared with T1
- **Run it yourself:** `pytest tests/test_circuit_breaker.py -o log_cli=true
  --log-cli-level=WARNING -k probe` shows the transitions
- **Review notes:** a permanent error during the probe closes the circuit
  (DEC-241); `deadline` and `circuit_open` leave it unchanged (DEC-242);
  outside a run one default context keeps the breakers (DEC-240). Extra
  tests beyond the AC cover these three.

### T3 — Wire every LLM, tool and MCP call · done (4fdcc28)

- **Covers:** AC-4.2-16 to AC-4.2-21
- **Map** (approved 2026-12-08): `resilient_model_call` (a `wrap_model_call`
  middleware), `acall_resilient` and `model_key` in `error_handling.py`; the
  middleware in `structured_call` and in the Coder's `create_agent` (innermost
  `wrap_model_call`); the planning call through `call_resilient`;
  `ChatOpenAI(max_retries=0)`; `dispatch_tool` retries `transient` only, no
  breaker (DEC-243); the whole MCP read retried with the key `mcp`
  (DEC-244); breaker key = model id or the fake's class name (DEC-245);
  `retries` in `NodeStats`, the span and the run-log line, always present.
- **Run:** `pytest tests/test_resilient_calls.py`
- **Review notes:** tests that faked a provider down with a single
  exception now script it for every attempt (`tests/fakes.py::provider_down`,
  `MAX_RETRIES + 1` errors), since the error is retried; AC-2.2-14 counts
  the call's 4 attempts instead of 1 (the second task still never starts). Retry waits are a no-op in every test (`conftest.py`
  swaps `default_sleep`). An invalid plan from `with_structured_output` is
  class `unknown` and is retried as a new call.

### T4 — Degradation in the node guard · done (4fecab2)

- **Covers:** AC-4.2-22 to AC-4.2-26
- **Map** (approved 2026-12-08): `degrade(error, node)` in
  `error_handling.py`; `guard_node` applies it (`stop_run`, `close_task`,
  `skip` through `on_skip`); `route_after_pass` goes to the next task when
  the Coder closed its own; `run_qa` re-raises `StructuredError` (DEC-246);
  Reflect's `skip_reflection` (DEC-247); `TaskState.error_class` and the
  failure in the span, the node line and `task_closed` (DEC-248). AC-4.2-24
  corrected to four tasks (one failed call closes a task; the third opens
  the breaker).
- **Run:** `pytest tests/test_degradation.py`
- **Review notes:** `verification="none"` and `partially_completed`
  (AC-4.2-23, AC-4.2-24) are asserted in T5, where they are made. A bug of
  ours (`unknown`) in the Coder or the QA now closes its task instead of
  stopping the run, as the table says; it keeps its traceback in the log. A
  `StructuredError` is logged at ERROR without one. The T3 MCP breaker test
  now expects `run_qa` to raise. Earlier tests that fixed "any node error
  ends the run" (DEC-202) now follow the table: AC-2.2-7, AC-2.2-14 (renamed
  `..._failed_task_does_not_end_loop`), AC-3.3-44 (Reflect raising is
  skipped; the QA raising closes its task), AC-3.2-23 (`run_qa` raises
  `StructuredError`), AC-4.1-18 and AC-4.1-25 (the run goes on to task 2).

### T5 — Results, verification and final report · done

- **Covers:** AC-4.2-27 to AC-4.2-31
- **Map** (approved by Claude on the user's delegation, 2026-12-08):
  `RunResult` and `verdict`/`outcome` with `partially_completed`;
  `TaskState.verification` set by each QA review and by a failed QA node
  (DEC-250); `ProjectState.run_files` and a final report printed on every run
  (DEC-251); `annotate_root` after every step and the QA's last error in the
  reason (DEC-249); `verification` in `task_closed`, the cost report and the
  QA span; README section "Success, partially completed or error".
- **Run:** `pytest tests/test_final_report.py`
- **Review notes:** old tests now read `partially_completed`; the step-limit
  test expects `error` (the run's `error` is set); the QA-failed reason keeps
  the last error; AC-4.2-23/24 assert `verification="none"` and
  `partially_completed`.

### T6 — Degraded Coder pass goes to the QA · done

- **Covers:** AC-4.2-32 to AC-4.2-34
- **Map** (approved by Claude on the user's delegation, 2026-12-08): the
  registry of writes `current_writes` in `tools/handlers.py` (DEC-252);
  `guard_node(on_close=...)` and the Coder's `hand_over`, which keeps the task
  `in_progress` without a result and sends a `review_request`;
  `route_after_pass` sends it to the QA; `TaskState.coder_failure` and the
  report row "approved after a Coder failure: <class>" (DEC-253).
- **Run:** `pytest tests/test_degradation.py -k "ac_4_2_3"`
- **Review notes:** the QA in AC-4.2-32/33 is a stand-in that runs the
  written file in a real subprocess (`run_python`) and approves it only if it
  prints 1; the real `run_qa` writing pytest tests is covered by the Lab 3.2
  tests and needs an LLM. The span of a handed-over pass records
  `degradation="to_review"`.

### T7 — Suspect breakers across runs · done

- **Covers:** AC-4.2-35, AC-4.2-36
- **Map** (approved by Claude on the user's delegation, 2026-12-08):
  `orchestration/breaker_memory.py` (`memory_path`, `load_suspects`,
  `save_open_breakers`); the `suspect` state in `CircuitBreaker`;
  `RunResilience.start_suspect`; `_run` loads at the start and saves in a
  `finally`; `BREAKER_STATE_FILE` in `.env.example` (DEC-254).
- **Run:** `pytest tests/test_circuit_breaker.py -k "ac_4_2_3"`
- **Review notes:** the file lives in `docs/run_logs/`, already ignored by
  git, so `.gitignore` needs no change. There is no `.dockerignore` yet (the
  Dockerfile is empty until Lab 4.4); excluding the file from the image and
  mounting it on a volume is noted for Lab 4.4 (C4.8). Every test points
  `BREAKER_STATE_FILE` at its `tmp_path` (`conftest.py`), so a breaker one
  test opens never starts another as `suspect`. A third test,
  `test_ac_4_2_35_run_saves_and_reads_memory`, checks the wiring through
  `run()`.

### T8 — Live check and docs · done

- **Covers:** AC-4.2-37
- **Map** (approved by Claude on the user's delegation, 2026-12-08): the
  evidence in `docs/evidence/lab_4_2/` (the folder per lab, as in Lab 4.1;
  the AC's path is changed to match), the README section "Retries, circuit
  breaker and degradation", the resilience variables in Setup, the
  resilience row of the tests table, the map's verticals V6 and V8.
- **Run:** the AC's command; `docs/evidence/lab_4_2/unreachable_provider.md`
  explains the run and links its raw output
  (`main_unreachable_provider.log`), run log and cost report.
- **Review notes:** with every connection refused, the PM's first call stops
  the run, so the live run shows the retries and the clean stop, not the
  breaker opening; that is shown by the mocked tests.

### R1 — Fixes from the independent review · done

- **Covers:** findings 1 and 3 to 6 below
- **Map** (approved by Claude on the user's delegation, 2026-12-08): tools
  retry `unknown` too (DEC-255, supersedes part of DEC-243); the breakers'
  memory keeps an untouched `suspect` key with its original time and
  ignores times in the future (DEC-254 updated); README and AC wording.
- **Run:** `pytest tests/test_resilient_calls.py tests/test_circuit_breaker.py`
- **Review notes:** `test_ac_4_2_19_tool_permanent_error_not_retried` became
  `..._tool_unexpected_error_retried` (a `RuntimeError` runs 4 times with 3
  retry WARNINGs). Two tests added to AC-4.2-36: an untouched suspect is kept
  and expires on its first time; a future time is ignored.

## Independent review

- **Date:** 2026-12-08 (agent given the spec, `docs/course_reference.txt` and
  `git diff eba8c9a^`; full suite 460 passed, 8 skipped)
- **Findings and triage** (classified by Claude on the user's delegation):
  1. A tool that raises a generic exception was not retried (risk to C4.2):
     **fix** in R1 (DEC-255).
  2. The lab's file tools and the QA's `pytest` run turn their own failures
     into results, so few real tool failures reach the retry: **document**
     (README, DEC-255); changing the lab's tools is out of scope.
  3. A key started `suspect` and never called was forgotten at the end of the
     run: **fix** in R1.
  4. A `saved_at` in the future never expired: **fix** in R1.
  5. README said a `permanent_config` stops the run anywhere (Reflect skips):
     **fix** in R1.
  6. AC wording (`degrade` signature, "real tests" in AC-4.2-32, the evidence
     files of AC-4.2-37): **fix** in R1.
  7. Chroma calls of the memory are not retried: **backlog** (IMP-033).
  8. The breaker has no lock across threads (harmless while the QA is
     sequential): **backlog** (IMP-034).
