# Spec: Lab 4.3 — Response cache, model allocation and spend per agent

- **Status:** approved (2026-12-09)
- **Sources:** project guide (Module 4, `docs/course_reference.txt` Part A4,
  instruction 24 and the technical requirements), rubric C4.5 and the parts of
  C4.1, C4.3 and C4.4 this spec touches; regressions of C1.5, C3.1, C3.4,
  C4.2 and C4.3. There is no lab handout: Module 4 has only Lab 4.1, and the
  rest is split into our own specs (4.2 resilience, 4.3 cache and cost,
  4.4 delivery). Measuring and reducing cost and latency is a later lab of its
  own (DEC-259).
- **Decisions:** DEC-224, DEC-230 (product, Module 4 batch); DEC-256..DEC-259
  (product, this lab); DEC-260..DEC-263 (technical); DEC-264..DEC-269
  (found while building: breaker and cache, Monitoring, PM model, test tasks,
  evaluation model, retries and the cache); DEC-270..DEC-272 (review R1:
  larger PM model again, cache cleanup, cache settings at the start). Also DEC-200 (large
  evaluation model), DEC-216 (`cached_tokens`), DEC-223 (open circuit),
  DEC-233 (resilient model call). Backlog folded in: IMP-024 (smaller model
  for the self-evaluation). Not in this spec: the provisional decisions that
  wait on cost data (DEC-185, DEC-195), which go to the optimization lab.

## Goal

Every model call consults a response cache on disk with a configurable TTL: a
repeated request inside the TTL is served from it at no cost, an expired one
is not, and an open breaker returns a fresh entry before it returns the
structured error. Each LLM run carries its agent and step, so LangSmith
Monitoring can group by agent, and the root span, the run log and the cost
report say how much each agent and each step spent and how many Coder-QA
rounds each task took. The role-to-model allocation of C4.5 is checked, and
the self-evaluation is measured with a small model.

## Guide vs project

| Guide / rubric says | Project situation | What we do |
|---|---|---|
| Prompt caching with a configurable TTL (instruction 24); a repeated eligible request within the TTL uses the cache, an expired one does not (C4.5) | No cache of ours; the provider's KV cache is only seen as `cached_tokens` (DEC-216) | A LangChain `BaseCache` on disk, `CACHE_TTL` (default 3600 s, `0` off), `CACHE_DIR` (DEC-224, DEC-260) |
| — | Two caches would share the word "cached" | Ours is `response_cache_hits`; the provider's stays `cached_tokens`, "provider prompt cache (KV)" in the README (DEC-262) |
| Open circuit returns a cached result or a structured error (C4.3) | Lab 4.2 returns the structured error only | Cache-only try on `circuit_open`; an expired entry is never returned (DEC-223, DEC-257, DEC-261) |
| Larger model for the PM, smaller ones for Coder and QA (C4.5) | PM `openai/gpt-5.4`, Coder `openai/gpt-5.4-mini`, QA `anthropic/claude-haiku-5.5`; the Coder's self-evaluation uses `openai/gpt-5.4` (DEC-200) | Measure the self-evaluation with the small model; switch if it passes, justify if not (DEC-256, IMP-024) |
| Per-agent token tracking (instruction 24) | The cost report already has totals per agent; LangSmith cannot group LLM runs by agent | `agent_name` on every LLM run, `step` on each call, summaries on the root span, the run log and the cost report (DEC-230, DEC-263) |
| — | An identical request rarely repeats inside a run (ReACT messages grow; the Coder's prompt carries Chroma memories) | Hits show mostly when the same requirement runs again; the evidence runs say so |

## Acceptance criteria

`Origin`: `C<x>.<y>` (rubric), `lab` or `ours`.
`Verify`: `unit` (fake model), `integration`, `llm` (real key, `--run-llm`)
or `manual`.

"Fake models" = `tests/fakes.py::ScriptedChatModel`, given the cache under
test. "Injected clock" = `orchestration/llm_cache.py::wall_clock` patched by
the test. "Fresh" = saved at most `CACHE_TTL` seconds ago on that clock.

### The response cache (DEC-224, DEC-258, DEC-260)

Tests in `tests/test_llm_cache.py`.

#### AC-4.3-1 — A repeated request inside the TTL is served from the cache

- **Origin:** C4.5
- **Verify:** unit — `test_ac_4_3_1_hit_within_ttl`
- **Given** a fake model with the cache, `CACHE_TTL=60`, and one request
  already answered 59 s ago on the injected clock
- **When** the same request (same model, messages and tools) is made again
- **Then** the fake is not called, the answer equals the first one and one
  file exists in `CACHE_DIR`

#### AC-4.3-2 — An expired entry is not used and is replaced

- **Origin:** C4.5
- **Verify:** unit — `test_ac_4_3_2_expired_entry_not_used`
- **Given** the state of AC-4.3-1 with the clock 61 s after the first answer
- **When** the same request is made again
- **Then** the fake is called, its new answer is returned, and the entry's
  save time is the new one

#### AC-4.3-3 — A different request misses

- **Origin:** ours (DEC-260)
- **Verify:** unit — `test_ac_4_3_3_different_request_misses`
- **Given** one cached answer
- **When** the request changes only its last message, only its model id, or
  only its bound tools
- **Then** each one calls the fake

#### AC-4.3-4 — `CACHE_TTL=0` turns the cache off; bad values stop the start

- **Origin:** C4.5, ours (DEC-224)
- **Verify:** unit — `test_ac_4_3_4_ttl_zero_turns_cache_off`,
  `_ttl_setting_default_and_folder`, `_bad_ttl_stops_the_start`,
  `_bad_ttl_stops_the_run_before_any_call` (R1, DEC-272)
- **Given** `CACHE_TTL=0`, then the variable unset, then `-1` and `abc`
- **When** the settings are loaded and, with `0`, the same request is made
  twice; and a run starts with `-1` or `abc`
- **Then** with `0` the fake is called twice and nothing is written; unset
  gives 3600; `-1` and `abc` raise the same settings error as the other run
  settings, naming `CACHE_TTL`, and the run ends with `Settings: ...` before
  any model call

#### AC-4.3-5 — A broken entry is a miss, never a failure

- **Origin:** ours (DEC-260)
- **Verify:** unit — `test_ac_4_3_5_broken_entry`
- **Given** the entry file of a request overwritten with invalid JSON (and,
  in a second case, valid JSON with a missing field)
- **When** the request is made
- **Then** the fake is called, one WARNING names the file, and the entry is
  rewritten with the new answer

#### AC-4.3-6 — A failed call stores nothing

- **Origin:** ours (DEC-258)
- **Verify:** unit — `test_ac_4_3_6_failure_not_stored`
- **Given** a fake that raises on its first call and answers on its second
- **When** the request is made once through `call_resilient` (one retry)
- **Then** only the answer of the second attempt is stored, and a later
  identical request is a hit

#### AC-4.3-7 — A hit goes through the agents as a fresh answer

- **Origin:** C4.5, regression C1.5, C3.1 (DEC-258)
- **Verify:** unit — `test_ac_4_3_7_hit_replays_through_agents`
- **Given** a `structured_call` and a Coder ReACT pass whose scripted model
  asks for `write_file`, both run once with the cache
- **When** they run again with the same inputs and the file deleted
- **Then** the model is not called, `structured_call` returns the same
  validated object, and the file exists again with the same content (the
  tool ran)

#### AC-4.3-8 — The configured chat models use the cache

- **Origin:** C4.5 (DEC-260)
- **Verify:** unit — `test_ac_4_3_8_configured_models_use_cache`
- **Given** `CACHE_TTL=60` and `CACHE_DIR` in a temporary folder
- **When** `get_chat_model` builds the PM, Coder, evaluation and QA models
- **Then** each one consults the response cache with those settings, and
  changing `CACHE_TTL` or `CACHE_DIR` applies to the next model built

### Model allocation (DEC-256)

#### AC-4.3-9 — Role-to-model settings

- **Origin:** C4.5
- **Verify:** unit — `tests/test_llm_cache.py::test_ac_4_3_9_role_models`
- **Given** an environment without `PM_MODEL`, `LLM_MODEL`, `QA_MODEL` and
  `EVALUATION_MODEL`, then one with each set
- **When** each agent resolves its model id
- **Then** the defaults are the ones in `.env.example` and the README table
  (PM larger, Coder and QA smaller: the PM's prompt price in
  `docs/rates.json` is above the others', DEC-270), and each variable
  overrides its own agent only

#### AC-4.3-10 — The self-evaluation is measured with the small model

- **Origin:** C4.5, regression C3.4 (DEC-256, IMP-024)
- **Verify:** llm — AC-3.3-41 (`tests/test_reflection.py`, planted bug) and
  the linked-list demo, both with `EVALUATION_MODEL=openai/gpt-5.4-mini`
- **Given** a real key
- **When** both runs finish
- **Then** the result is recorded in `docs/evidence/lab_4_3/evaluation_model.md`.
  If both pass, the default `EVALUATION_MODEL` becomes the small model and
  DEC-200 is superseded; if either fails, the default stays and the README
  explains the critic call with this evidence

### Open circuit and cache (DEC-223, DEC-257, DEC-261)

Tests in `tests/test_llm_cache.py`.

#### AC-4.3-11 — An open breaker returns a fresh entry without calling out

- **Origin:** C4.3
- **Verify:** unit — `test_ac_4_3_11_open_breaker_returns_cache`
- **Given** a fresh cached answer for a request, and the breaker of that
  model open
- **When** the request goes through `resilient_model_call`
- **Then** the cached answer is returned, the fake is not called, and the
  breaker is still open with its failure count unchanged

#### AC-4.3-12 — An open breaker with no fresh entry gives the structured error

- **Origin:** C4.3, C4.5 (DEC-257)
- **Verify:** unit — `test_ac_4_3_12_open_breaker_without_entry`
- **Given** the breaker open, and either no entry or an expired one
- **When** the request goes through `resilient_model_call` (and, in a third
  case, the Coder's plan call)
- **Then** a `StructuredError` with class `circuit_open` is raised, the fake
  is not called and nothing is stored (an expired entry is deleted, DEC-271)

### Hits are visible and apart from the KV cache (DEC-262)

#### AC-4.3-13 — A hit costs 0 and is counted apart

- **Origin:** C4.4, C4.5
- **Verify:** unit — `tests/test_usage.py::test_ac_4_3_13_hit_counted_apart`,
  `tests/test_tracing.py::test_ac_4_3_13_hits_in_the_pm_span` (R1)
- **Given** a run of the team graph with fakes where the PM's two calls are
  hits and the rest are not
- **When** the run ends
- **Then** the PM's usage records have 0 tokens and 0 cost, the PM's
  `response_cache_hits` is 2 in its span metadata, its run-log line and the
  cost report, `cached_tokens` is unchanged by the hits, the report's totals
  still equal the sum of its records, and no field of ours is named `cached`

### Spend per agent and per step (DEC-230, DEC-263)

Tests in `tests/test_tracing.py` unless said otherwise.

#### AC-4.3-14 — Every LLM run carries its agent

- **Origin:** ours (DEC-230), C4.1
- **Verify:** unit — `test_ac_4_3_14_llm_runs_carry_agent`
- **Given** a run of the team graph with fakes and a callback that records
  each chat model run's metadata
- **When** the run ends
- **Then** every chat model run has `agent_name` in its metadata: `pm` for
  the PM's calls, `coder` for the plan, the ReACT calls and the
  self-evaluation, `qa` for the QA's

#### AC-4.3-15 — Every LLM run carries its step

- **Origin:** ours (DEC-230, DEC-263)
- **Verify:** unit — `test_ac_4_3_15_llm_runs_carry_step`
- **Given** the run of AC-4.3-14 with one task reviewed twice by the QA
- **When** the run ends
- **Then** the PM's runs have `step` `spec` and `tasks`; the Coder's `plan`,
  `react` and `reflect`; the QA's `review_1` and `review_2`; and each
  `UsageRecord` keeps the step of its call

#### AC-4.3-16 — The summaries reach the root span, the run log and the report

- **Origin:** ours (DEC-230), C4.4
- **Verify:** unit — `test_ac_4_3_16_spend_summaries`
- **Given** the run of AC-4.3-15
- **When** the run ends
- **Then** the root span metadata, the `run_finished` line and the cost
  report have the same `usage_by_agent` (per `pm`, `coder`, `qa`: prompt and
  completion tokens, `llm_calls`, `tool_calls`, `response_cache_hits`, cost),
  `tokens_by_step`, `rounds_by_task` (every task with its QA reviews;
  `task_1`: 2) and `qa_rounds` (their sum), and the root's totals equal the
  cost report's

#### AC-4.3-17 — Monitoring groups by agent on a real run · dropped

Moved to the backlog as IMP-035 (DEC-265): no criterion asks for it.

### Live evidence and docs

#### AC-4.3-18 — Hit and expiry on real runs

- **Origin:** C4.5
- **Verify:** llm — `main.py` with the same requirement twice, `CACHE_TTL=3600`;
  then a third time after the entries expired (`CACHE_TTL` lowered)
- **Given** an empty `CACHE_DIR`
- **When** the three runs finish
- **Then** the second run's cost report has `response_cache_hits` > 0 for the
  PM and the PM's cost is 0; the third has no hits; logs and reports go to
  `docs/evidence/lab_4_3/`. The total cost is not compared: the Coder's
  prompts carry Chroma memories that change between runs, so its calls
  differ and miss the cache

#### AC-4.3-20 — The PM never makes a task of tests

- **Origin:** ours (DEC-267), C3.1, C2.4
- **Verify:** unit — `tests/test_pm_agent.py::test_ac_4_3_20_test_only_task_retried`,
  `test_ac_4_3_20_code_and_its_tests_accepted`
- **Given** a task list where one task's `.py` files are only test files
  (`test_*.py`, `*_test.py`, `conftest.py`, or files in a `tests` folder)
- **When** the PM validates it
- **Then** the list is rejected with a message that the QA agent writes the
  tests, and the corrective retry gives the final list; a task with code and
  its test file is accepted

#### AC-4.3-21 — A retry that needs a new answer skips the cache

- **Origin:** ours (DEC-269), regression C3.3 (DEC-169)
- **Verify:** unit — `tests/test_llm_cache.py::test_ac_4_3_21_fresh_answers_skip_and_replace_the_entry`,
  `test_ac_4_3_21_qa_retry_asks_the_model_again` (calls the model from a
  worker thread, as `run_qa` does)
- **Given** a fresh cache entry with an answer the QA could not use
- **When** the QA tries once more on the same code
- **Then** the model is called again, the new answer replaces the entry, and
  the task is approved with that answer

#### AC-4.3-22 — Expired entries and half-written files are removed (R1)

- **Origin:** ours (DEC-271)
- **Verify:** unit — `test_ac_4_3_22_expired_entry_removed_on_lookup`,
  `test_ac_4_3_22_clear_removes_leftover_temporary_files`
- **Given** an expired entry and a fresh one; then a folder with an entry, a
  `.tmp` file and another file
- **When** the expired request is looked up (cache only, so nothing new is
  written); then `clear` is called
- **Then** the expired entry is gone and the fresh one still answers; `clear`
  removes the entry and the `.tmp` file and keeps the other file

#### AC-4.3-23 — The run states the cache at the start (R1)

- **Origin:** ours (DEC-272), C4.2/C4.3 forced-failure checks
- **Verify:** unit — `test_ac_4_3_23_run_states_the_cache_at_start`
- **Given** `CACHE_TTL=0`, then `CACHE_TTL=120` with `CACHE_DIR=my_cache`
- **When** a run starts
- **Then** its progress notes and INFO log have `Response cache: off
  (CACHE_TTL=0).`, then `Response cache: on, TTL 120 s, folder my_cache.`

#### AC-4.3-19 — The README says what is built

- **Origin:** C4.5, C5.3
- **Verify:** manual — review
- **Given** the README
- **When** it is read
- **Then** it has: the cache (what is cached, `CACHE_TTL`, `CACHE_DIR`, how to
  turn it off, that the tools still run); the difference between
  `response_cache_hits` and the provider prompt cache (KV, `cached_tokens`);
  the role-to-model table with the outcome of AC-4.3-10; and how to see spend
  per agent in the root span, the run log and the cost report (Monitoring
  dropped, DEC-265). `.env.example`
  lists `CACHE_TTL` and `CACHE_DIR`, and `.gitignore` excludes `CACHE_DIR`

## Tasks

Each task covers at least one AC, is reviewable in ~15 minutes and ends in one commit.
Task status: todo | map | in progress | review | done

### T1 — The response cache on disk · done

- **Covers:** AC-4.3-1..AC-4.3-6
- **Map** (approved 2026-12-09):
  - Files: `orchestration/llm_cache.py` (new), `orchestration/settings.py`
    (modified), `tests/test_llm_cache.py` (new), `tests/fakes.py` (modified:
    the fake's model id is part of the cache key, as `ChatOpenAI`'s `model`)
  - `ResponseCache(folder, ttl)` — LangChain `BaseCache`: `lookup` returns a
    fresh entry, `update` stores an answer that ended well, `clear` removes
    the entries
  - `CacheEntry`, `StoredGeneration` — Pydantic models of an entry file
  - `load_cache_settings(env) -> CacheSettings` — `CACHE_TTL` (3600, >= 0),
    `CACHE_DIR` (`.llm_cache`)
- **Run it yourself:** `pytest -q tests/test_llm_cache.py`
- **Review notes:** the two unknowns of DEC-260 were checked first: an
  `AIMessage` with tool calls survives the disk, and LangChain's key changes
  with the bound tools. Entries are stored with `message_to_dict`, not
  `langchain_core.load` (beta, rebuilds arbitrary classes from a file); one
  file per entry, written atomically; fresh means age in `[0, ttl]`, so a
  save time in the future is expired; `CACHE_TTL=0` neither reads nor writes.

### T2 — The agents use the cache · done

- **Covers:** AC-4.3-7, AC-4.3-8, AC-4.3-9
- **Map** (approved 2026-12-09):
  - Files: `llm_client.py`, `orchestration/settings.py`,
    `agents/pm_agent.py`, `agents/coder_agent.py`,
    `agents/coder_reflection.py`, `agents/qa_agent.py`, `tests/conftest.py`,
    `tests/test_llm_cache.py`, `.gitignore`, `.env.example` (all modified)
  - `get_chat_model(model)` — the `ChatOpenAI` consults `ResponseCache`
    with `CACHE_TTL` and `CACHE_DIR`; `cache=False` when the TTL is 0
  - `RoleModels`, `load_role_models(env)` — the model id of each role, read
    on every call; `coder_model()`, `evaluation_model()` — the Coder's and
    the self-evaluation's configured models
- **Run it yourself:** `pytest -q tests/test_llm_cache.py`
- **Review notes:** the cache settings are part of the key of the shared
  model objects (DEC-190), so a new `CACHE_TTL` or `CACHE_DIR` applies to
  the next model built; a relative `CACHE_DIR` is under the repo root; every
  test runs with `CACHE_TTL=0`, so a real-model test always reaches the
  model; the constants `MODEL` and `EVALUATION_MODEL` are gone (read at
  import, a changed `.env` needed a restart); `DEFAULT_PM_MODEL` and
  `DEFAULT_QA_MODEL` moved to `orchestration/settings.py` and are still
  importable from their agents. Until T4 a hit still reports the original
  call's tokens in the cost report.

### T3 — Open breaker returns a fresh entry · done

- **Covers:** AC-4.3-11, AC-4.3-12; DEC-264
- **Map** (approved 2026-12-09):
  - Files: `orchestration/llm_cache.py`, `orchestration/error_handling.py`,
    `agents/coder_agent.py`, `tests/test_llm_cache.py` (all modified)
  - `call_model(model, call)` — `call_resilient` for model calls; on
    `circuit_open`, one try against the cache alone
  - `cache_only()`, `CacheMiss` — a miss raises inside `lookup`, before any
    request leaves; `count_hits()` — the hits of the call in progress
- **Run it yourself:** `pytest -q tests/test_llm_cache.py -k "4_3_11 or 4_3_12 or dec_264"`
- **Review notes:** found while mapping: a hit after the breaker's permission
  closed a half-open breaker without probing the provider and reset a
  closed one's count; a hit now tells the breaker nothing (DEC-264, extra
  test `test_dec_264_hit_tells_the_breaker_nothing`). The plan call and the
  `create_agent` middleware share `call_model`; tools and MCP keep
  `call_resilient` without a cache.

### T4 — Hits counted apart from the KV cache · done

- **Covers:** AC-4.3-13
- **Map** (approved 2026-12-09):
  - Files: `orchestration/llm_cache.py`, `orchestration/usage.py`,
    `orchestration/tracing.py`, `orchestration/run_log.py`,
    `orchestration/node_guard.py`, `orchestration/cost_report.py`,
    `tests/test_usage.py`, `tests/test_run_log.py` (all modified)
  - `lookup` hands back a copy with 0 tokens, no provider cost and
    `response_cache_hit: true`; `UsageRecord.response_cache_hit`;
    `response_cache_hits` in `NodeStats`, `SpanMetadata`, `NodeLine` and
    `Totals`
- **Run it yourself:** `pytest -q tests/test_usage.py -k 4_3_13`
- **Review notes:** `calls` keeps every answered call, hits included, so the
  report matches the LLM runs LangSmith shows; the field is always present,
  0 included; `test_ac_4_1_17_run_log_lines` lists the node line's fields
  and now includes `response_cache_hits`.

### T5 — Agent and step on every LLM run, spend summaries · done

- **Covers:** AC-4.3-14, AC-4.3-15, AC-4.3-16

### T6 — Live evidence and the evaluation model · done

- **Covers:** AC-4.3-10, AC-4.3-18, AC-4.3-20 and AC-4.3-21 (found in its live
  runs; AC-4.3-17 dropped, DEC-265)

### T7 — README and configuration · done

- **Covers:** AC-4.3-19

### R1 — Fixes from the independent review · review

- **Covers:** AC-4.3-4, AC-4.3-9, AC-4.3-12, AC-4.3-13, AC-4.3-19,
  AC-4.3-21, AC-4.3-22, AC-4.3-23
- **Map** (approved 2026-12-09):
  - Files: `orchestration/settings.py`, `.env.example`,
    `orchestration/graph.py`, `orchestration/llm_cache.py`,
    `agents/coder_reflection.py`, `README.md`, `tests/test_llm_cache.py`,
    `tests/test_tracing.py`, `tests/test_pm_agent.py` (all modified)
  - `DEFAULT_PM_MODEL` back to `openai/gpt-5.4` (DEC-270)
  - `cache_note(settings)`; `run` validates the cache settings with the run
    settings and states them (DEC-272)
  - `ResponseCache` deletes an expired entry on lookup; `clear` removes
    `.tmp` files (DEC-271)
- **Run it yourself:** `pytest -q tests/test_llm_cache.py tests/test_tracing.py`

## Independent review

- **Date:** 2026-12-09
- **Findings and triage:**
  1. Blocker: the PM shared the Coder's small model by default, so C4.5
     would be Not Yet, and the AC-4.3-9 test asserted it → fix (R1, DEC-270)
  2. With the cache on, a forced failure on a repeated requirement is
     answered from the cache → fix (R1: README advice and start note,
     DEC-272)
  3. README lines and a docstring still said "larger model" for the PM and
     the evaluation → fix (R1)
  4. The spec has no criterion for "covered by tests" → fix in docs (R1:
     README C2.1, DEC-267)
  5. A bad `CACHE_TTL` failed inside the PM, not at the start → fix (R1,
     DEC-272)
  6. Expired entries and `.tmp` files are never deleted → fix (R1, DEC-271)
  7. Weak tests: AC-4.3-13 read no span, AC-4.3-21 skipped the worker
     thread → fix (R1)
  8. Docker must exclude `.llm_cache/` and `.env` → Lab 4.4 (CLAUDE.md
     pending list)
