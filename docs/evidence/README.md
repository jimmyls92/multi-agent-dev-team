# Evidence by criterion

Real runs with the configured models (OpenRouter), kept as evidence of the
rubric criteria. Each folder is named after the criterion it proves
(`c4_2/` is C4.2); a file that also proves another criterion is listed there
too. Local paths are replaced by `<repo>`, `<venv>` and `<tmp>`; no key or
secret appears (DEC-199). `tests/test_docs.py` checks that this index and the
folders agree (DEC-279).

How to read the logs: every A2A message is one line
`A2A <sender> -> <receiver> intent=<intent> task=<task> review=<n> correlation_id=<id>`;
the self-reflection logs `critique vN`, `vN: <High>, <Medium>, <Low>` and
`sent vN`; the QA logs its pytest result and its verdict.

## C3.1 — The QA writes and runs real tests

| File | What it shows | Reproduce |
|---|---|---|
| `c3_1/ac_3_2_27_qa_agent.log` | The QA reads a linked list through MCP, writes pytest tests, runs them in a subprocess and reports the result. | `python -m agents.qa_agent` |

## C3.2 — The QA's feedback drives the Coder's revisions

| File | What it shows | Reproduce |
|---|---|---|
| `c3_2/main_linked_list_demo_5_reviews.log` | The QA sent task_2 back four times (`fix_instruction`) and approved it at review 5, the last allowed. It ran before DEC-200, which changed only the self-evaluation's schema, retries and model. Also C3.3: the loop stops at its limit. | `python main.py "<linked-list requirement>"` (one such run) |

## C3.4 — Self-reflection before the QA

| File | What it shows | Reproduce |
|---|---|---|
| `c3_4/ac_3_3_41_planted_bug.log` | A `reverse` that loses nodes is critiqued as a High bug, one improvement pass runs, v1 has no High or Medium bug and is sent (`critique v0`, `v0:`, `v1:`, `sent v1`). | `pytest --run-llm -k 41 tests/test_reflection.py` |

Also `c3_6/main_linked_list_demo.log` (an improvement pass on Low bugs,
DEC-201) and `c4_5/ac_3_3_41_mini.log` (the same test with the small model).

## C3.5 — Protocol: A2A in the Coder ↔ QA loop, MCP for file access

| File | What it shows | Reproduce |
|---|---|---|
| `c3_5/ac_3_3_40_linked_list_demo.log` | The whole team on the linked-list requirement ends `success`; each task's `review_request` and `approved` share a `correlation_id`. | `pytest --run-llm -k 40 tests/test_integration_loop.py` |
| `c3_5/ac_3_1_17_mcp_client.log` | The MCP client lists and reads the Coder's workspace through the MCP server. | `python -m tools.mcp_client linked_list.py` |

## C3.6 — The team on the published linked-list task

| File | What it shows | Reproduce |
|---|---|---|
| `c3_6/main_linked_list_demo.log` | The requirement from the command line: task_1's v0 has two Low bugs, one improvement pass runs and `sent v1` goes to the QA, which approves it; task_2 is sent unchanged. Ends `RESULT: success`. | `python main.py "<linked-list requirement>"` |

## C4.1 — One root trace per run with a span per agent

| File | What it shows | Reproduce |
|---|---|---|
| `c4_1/trace_a79022a5-5f98-4ef4-b1c2-93c8741c5b85.json` | The Lab 4.1 LangSmith trace of a BST run exported, with the PM on `gpt-5.4`: one root, a child span per PM, Coder, Reflect and QA execution with `agent_name`, `token_count`, `tool_calls` and `duration_ms`. | A run with `LANGSMITH_TRACING=true` |
| `c4_1/trace_8e64dffb-d536-43a5-80e2-b19a4ad04b71.json` | The trace of the final code's clean `docker compose up` (C4.8), read back from LangSmith: 119 runs, one root whose id is the `run_id`, spans for `pm`, `coder` (its run and its self-evaluation) and `qa`, each with `agent_name`, `token_count`, `tool_calls` and `duration_ms`; their tokens add up to the cost report's 38 370. The `.env` used had no `LANGSMITH_PROJECT`, so it is in the `default` project. | The C4.8 run with `LANGSMITH_TRACING=true` in `.env` |
| `c4_1/lab_4_1_trace_findings.md` | What the trace shows, span by span. | — |

## C4.2 — Retries with exponential backoff and jitter

| File | What it shows | Reproduce |
|---|---|---|
| `c4_2/unreachable_provider.md` | A run with the provider pointed where nothing listens: three retries with growing jittered waits, then a structured error and `RESULT: error` without a traceback. Also C4.3: the breaker counts the failed call. | `OPENROUTER_BASE_URL=http://127.0.0.1:9 CACHE_TTL=0 python main.py "<requirement>"` |
| `c4_2/main_unreachable_provider.log` | Everything that command printed, with its exit code. | as above |
| `c4_2/run_log_3e179ccf-8dcf-49ca-8aa5-a5a6f475c7fa.jsonl` | The run log: `retries: 3`, `error_class: transient`, `degradation: stop_run`. | as above |
| `c4_2/cost_report_3e179ccf-8dcf-49ca-8aa5-a5a6f475c7fa.json` | The cost report of the failed run: written, 0 tokens, `result: error`. | as above |

## C4.4 — Tokens and cost per agent after each call

| File | What it shows | Reproduce |
|---|---|---|
| `c4_4/cost_report_a79022a5-5f98-4ef4-b1c2-93c8741c5b85.json` | The cost report of the traced BST run: every LLM call with its agent, tokens and USD, totals per agent, per task and for the run that add up. | Any run; written to `docs/cost_reports/` |

Also the cost reports in `c4_2/` and `c4_5/`.

## C4.5 — Response cache with a TTL and role-to-model allocation

| File | What it shows | Reproduce |
|---|---|---|
| `c4_5/cache_hit_expiry.md` | The same requirement three times: run 2 gets both PM calls from the cache at no cost; run 3, with `CACHE_TTL=1`, gets none. | The commands in the file |
| `c4_5/cost_report_cache_run_1_10e8d8bb-4733-4275-a2a6-eedb60bcf0f2.json` | Run 1's cost report (fills the cache). | as above |
| `c4_5/cost_report_cache_run_2_0c59ead6-1b7f-4979-9bea-ca08e2e5629a.json` | Run 2's cost report: the PM with 2 `response_cache_hits` and 0 USD. | as above |
| `c4_5/cost_report_cache_run_3_895882d4-6c0c-42b0-b0fc-810900a8249d.json` | Run 3's cost report: no hits after expiry. | as above |
| `c4_5/run_log_cache_run_1_10e8d8bb-4733-4275-a2a6-eedb60bcf0f2.jsonl` | Run 1's run log. | as above |
| `c4_5/run_log_cache_run_2_0c59ead6-1b7f-4979-9bea-ca08e2e5629a.jsonl` | Run 2's run log. | as above |
| `c4_5/run_log_cache_run_3_895882d4-6c0c-42b0-b0fc-810900a8249d.jsonl` | Run 3's run log. | as above |
| `c4_5/evaluation_model.md` | The Coder's self-evaluation measured with the small model before it became the default (DEC-268). | The commands in the file |
| `c4_5/ac_3_3_41_mini.log` | The planted-bug test five times with the small evaluation model: 5 of 5 passed. | `EVALUATION_MODEL=openai/gpt-5.4-mini pytest --run-llm -k 41 tests/test_reflection.py` |
| `c4_5/demo_linked_list.log` | The linked-list demo with the small evaluation model: `RESULT: success`. | `python main.py "<linked-list requirement>"` |
| `c4_5/cost_report_demo_a9aab32f-19a4-4416-a442-5dc21630f172.json` | That demo's cost report. | as above |

## C4.7 — The team builds the three published tasks end to end

Each run sends the published text word for word; our own fixtures, not the
QA's tests, check the files the Coder wrote (DEC-273, DEC-280). The BST run
is on the final code (801de24); the linked-list and API runs are on
1746949, one commit before the QA's preamble change (6b6a775, DEC-292),
which only accepts more drafts and changes nothing else.

| File | What it shows | Reproduce |
|---|---|---|
| `c4_7/bst/code/bst.py` | The BST the team wrote: `insert`, `search`, `in_order_traversal`. | `pytest --run-llm tests/test_e2e.py -k bst --evidence-dir docs/evidence/c4_7` |
| `c4_7/bst/fixture.txt` | The BST fixture: the class found by its methods, an empty tree, the sorted in-order values (duplicates kept) and searches for present and missing values. `FIXTURE OK`. | as above |
| `c4_7/bst/cost_report.json` | The BST run's cost report: `success`, 20 LLM calls, 0.051 USD; three tasks, each approved at review 1. | as above |
| `c4_7/bst/run_log.jsonl` | The run log: one line per agent step and per closed task, then `run_finished`. | as above |
| `c4_7/linked_list/code/linked_list.py` | The linked list the team wrote: `insert`, `delete`, `search`, `reverse`. | `pytest --run-llm tests/test_e2e.py -k linked_list --evidence-dir docs/evidence/c4_7` |
| `c4_7/linked_list/code/check_linked_list.py` | One of the Coder's check scripts. | `pytest --run-llm tests/test_e2e.py -k linked_list --evidence-dir docs/evidence/c4_7` |
| `c4_7/linked_list/code/check_delete_linked_list.py` | One of the Coder's check scripts. | `pytest --run-llm tests/test_e2e.py -k linked_list --evidence-dir docs/evidence/c4_7` |
| `c4_7/linked_list/code/check_reverse_linked_list.py` | One of the Coder's check scripts. | `pytest --run-llm tests/test_e2e.py -k linked_list --evidence-dir docs/evidence/c4_7` |
| `c4_7/linked_list/fixture.txt` | The linked-list fixture: an empty list, insert order, search, delete of the middle, head and tail and of a missing value, and reverse. `FIXTURE OK`. | as above |
| `c4_7/linked_list/cost_report.json` | The linked-list run's cost report: `success`, 56 LLM calls, 0.204 USD; task_2 approved at review 1, task_1 and task_3 at review 2. | as above |
| `c4_7/linked_list/run_log.jsonl` | The run log: one line per agent step and per closed task, then `run_finished`. | as above |
| `c4_7/api/code/app.py` | The Flask API the team wrote: `GET /health`, `POST /echo` with input validation. | `pytest --run-llm tests/test_e2e.py -k api --evidence-dir docs/evidence/c4_7` |
| `c4_7/api/code/check_app.py` | The Coder's check script. | `pytest --run-llm tests/test_e2e.py -k api --evidence-dir docs/evidence/c4_7` |
| `c4_7/api/fixture.txt` | The request fixture (`tests/api_fixture.py`) in process and against the real server: `/health`, `/echo` and four invalid bodies answered 400. | as above |
| `c4_7/api/cost_report.json` | The API run's cost report: `success`, 32 LLM calls, 0.082 USD; three tasks, each approved at review 1. The PM made one corrective call and planned no documentation task (DEC-290). | as above |
| `c4_7/api/run_log.jsonl` | The run log: one line per agent step and per closed task, then `run_finished`. | as above |

## C4.8 — A clean `docker compose up` runs the BST task

A fresh `git clone` of the final code (Lab 4.4 R2) in a folder outside the
repo with only `.env` added, plus `LANGSMITH_TRACING=true` so the run is
traced,
then `docker compose build --no-cache` and `docker compose up
--abort-on-container-exit --exit-code-from agent` (DEC-275, DEC-287). The
clone's folder is shown as `<clone>`.

| File | What it shows | Reproduce |
|---|---|---|
| `c4_8/build.log` | The image built from nothing: `python:3.11-slim`, the pinned requirements, the embedding model downloaded as `app`, `Image r2_clean-agent Built`. | `docker compose build --no-cache --progress=plain` |
| `c4_8/compose_up.log` | `chroma` started, waited for and `Healthy` (lines 154–184) before `agent` started (line 185); the report prints `LangSmith: trace <run_id>` (see C4.1) and the run ends `RESULT: success` and the agent exits 0. | `docker compose up --abort-on-container-exit --exit-code-from agent` |
| `c4_8/cost_report.json` | The cost report the container wrote to the host's `docs/cost_reports/`: `success`, 14 LLM calls, 0.037 USD; both tasks approved at review 1. | as above |
| `c4_8/run_log.jsonl` | The run log the container wrote to the host's `docs/run_logs/`. | as above |
| `c4_8/code/bst.py` | The BST the container wrote to the host's `workspace_coder/`. | as above |
| `c4_8/fixture.txt` | The BST fixture of C4.7 run on that code: `FIXTURE OK`. | `python tests/e2e_fixtures.py bst workspace_coder` |
| `c4_8/image_check.txt` | The agent runs as `uid=1000(app)` with `HOME=/home/app`; the image holds no `.env`, no cache, no run record and no key, and its environment only the Python image's variables (C4.6). | the commands in the file |

## C4.9 — The README followed by an assessor

| File | What it shows | Reproduce |
|---|---|---|
| `c4_9/walkthrough.md` | A clean clone set up, tested, run locally and in Docker by following only the README: `RESULT: success` both ways, 553 tests passed, the records where the README says; the 11 findings and how each was fixed (DEC-288, DEC-289). | the README's Setup, Tests, Running the team and Docker sections |
