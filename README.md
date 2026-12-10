# Multi-Agent Dev Team

Final project of the **Build Autonomous Multi-Agent Systems** course (Saras AI
Institute): an autonomous software team of LLM agents that takes a natural
language requirement and produces tested, working Python code, with no human
intervention after the first prompt.

The project is built one module at a time. **Current state: final system,
Modules 1–4 complete (Production v4.0), with the integration, validation,
code and documentation of Module 5 (C5.1–C5.4)**: a PM Agent turns the requirement into a spec and at most
8 tasks; for each task the Coder Agent (Module 1: two-tier memory, validated
tools, ReACT loop, structured output) writes the code, evaluates its own
version and improves it, and sends it to a QA & Debugger Agent that writes
and runs pytest tests and answers over **A2A** messages: approved, or a fix
instruction that sends the task back to the Coder, at most
`QA_MAX_ITERATIONS` times. Everything runs in one LangGraph graph over a
typed shared state. Module 4 makes it operable: every model and tool call is
retried with backoff and guarded by a circuit breaker, answers are cached
with a TTL, each run leaves a LangSmith trace, a run log and a cost report,
and `docker compose up` runs the team next to a Chroma server.

Quick start: [Setup](#setup), then [Running the team](#running-the-team) or
[Docker](#docker-module-4-c48); the [interface reference](#interface-reference)
lists the command, the Python entry point and the settings; [Tests](#tests)
says how to run the suites.

## Framework

**[LangGraph](https://langchain-ai.github.io/langgraph/)**, for every agent and
for the orchestration (DEC-068); unchanged in Modules 2 and 3. The Coder's
ReACT loop is LangChain's `create_agent`, which builds a LangGraph graph,
with native tool calling and our own middleware (DEC-069). The PM's
structured calls, the Coder's self-evaluation and the QA's test drafts use
Pydantic-validated outputs (`create_agent` with `ToolStrategy` or
`with_structured_output`, DEC-091). The team graph is a LangGraph
`StateGraph` (DEC-094) whose nodes are `pm`, `coder`, `reflect`, `qa` and
`out_of_time`.

Why LangGraph:
- **Explicit control flow.** Nodes and conditional edges decide what runs
  next, so the limits the assessor forces (10 ReACT iterations, the QA→Coder
  loop limit, the run's time limit, task order) are conditions in the
  graph, not left to the LLM.
- **Typed shared state** is native, as the PM → Coder → QA handoff needs;
  the A2A messages travel in it too (DEC-175).
- **The standard agent loop with hooks.** `create_agent` brings the loop, a
  model-call limit and a validated final answer; middleware adds what a
  Coder needs on top: memory injected on every call, tool arguments
  validated before any tool runs, and no task ending without the `Finish`
  tool.
- **Tracing and tests.** LangSmith traces the graph (Module 4), and fake chat
  models make the mocked agent tests simple.
- Trade-off: more code than CrewAI to define roles, and no free-form agent
  conversation (AutoGen's strength); our flow PM → Coder → QA is a fixed
  sequence with bounded loops, so neither is needed.

**LLM:** any model with tool calling through [OpenRouter](https://openrouter.ai),
used with LangChain's `ChatOpenAI` because OpenRouter speaks the OpenAI API
for every model (DEC-075); an equivalent of the GPT-4o / Claude Sonnet options
in the course guide. Each LLM call has its own timeout, `LLM_TIMEOUT`
(DEC-166). Models per role:

| Role | Variable | Default | Why |
|---|---|---|---|
| Coder (ReACT passes) | `LLM_MODEL` | `openai/gpt-5.4-mini` | Many calls per task: small and fast (DEC-086) |
| QA (test drafts, fixes) | `QA_MODEL` | `anthropic/claude-haiku-5.5` | Small and fast; executed tests decide, not the model (DEC-150) |
| PM | `PM_MODEL` | `openai/gpt-5.4` | 2-4 calls per run that plan the whole project: a larger model (DEC-086, DEC-270); see the note below |
| Coder's self-evaluation | `EVALUATION_MODEL` | `openai/gpt-5.4-mini` | 1-2 calls per review; measured on the planted bug (5 of 5) and the linked-list demo before it replaced `openai/gpt-5.4` (DEC-268, `docs/evidence/c4_5/evaluation_model.md`) |

**Note on the PM's model (C4.5).** The PM gets the larger model and the
Coder and the QA the smaller ones; a test checks it against the prices in
`docs/rates.json` (AC-4.3-9). An OpenRouter account whose guardrail lets
only small models through (the larger ones answer 404 "Model blocked by
guardrail") sets `PM_MODEL=openai/gpt-5.4-mini` in its own `.env`; the
project's evidence in `docs/evidence/c4_5/` was recorded that way
(DEC-270).

## Setup

Python **3.11**, with [uv](https://docs.astral.sh/uv/) (DEC-032):

```bash
uv venv --python 3.11 .venv
UV_LINK_MODE=copy uv pip install -r requirements.txt   # UV_LINK_MODE only needed on /mnt/c (WSL)
source .venv/bin/activate
cp -n .env.example .env   # only if there is no .env yet; then set OPENROUTER_API_KEY
```

The versions are pinned: `requirements.txt` lists the direct dependencies
with `==`, and its `-c constraints.txt` fixes every other package to the
version of the environment where the full suite passes, so a clean install
gets the tested system (DEC-277, DEC-284). `tests/test_requirements.py`
checks that the installed versions are the pinned ones. After changing a
dependency, regenerate `constraints.txt` with `uv pip freeze` (keeping its
header comments) and run the suite.

Credentials only come from environment variables (`.env`, never committed).
Every setting in `.env.example` is documented there: the models and the LLM
timeout, log level, memory (window size, memories per call, Chroma
location), tools (script timeout, 10 s by default and 30 s maximum, read
limit, the Coder's workspace), the MCP client's timeout, the QA (its
folder, model, attempts and per-test timeout), the Coder-QA loop
(`QA_MAX_ITERATIONS`, `RUN_TIMEOUT`, `REFLECTION_MAX_ROUNDS`) and
resilience (`RETRY_MAX`, `RETRY_BASE_DELAY`, `RETRY_MAX_DELAY`,
`BREAKER_COOLDOWN`, `BREAKER_STATE_FILE`), the response cache (`CACHE_TTL`,
`CACHE_DIR`) and telemetry (`RATES_FILE`, `COST_REPORT_DIR`, `LANGSMITH_*`).
The loop, resilience and cache settings are read and validated when each run
starts: an invalid value ends the run with `Settings: ...` before any model
call (DEC-180, DEC-272).

### Docker (Module 4, C4.8)

With Docker and Docker Compose, from a clean clone and only `.env` added:

```bash
cp -n .env.example .env   # only if there is no .env yet; then set OPENROUTER_API_KEY
docker compose build --no-cache
docker compose up --abort-on-container-exit --exit-code-from agent
```

`up` starts two services. `chroma` (`chromadb/chroma:1.5.9`, the version of
the client library) keeps the semantic memory in the `chroma_data` volume
and has a health check on its heartbeat; `agent` waits until it is healthy
(`depends_on: condition: service_healthy`), reads `.env` (`env_file`), talks
to it over HTTP (`CHROMA_HOST=chroma`) and runs the BST task of the course.
Another requirement goes after the service name:
`docker compose run --rm agent "<requirement>"`. The exit code is the
run's: 0 for `success`, 1 otherwise; `run` returns it directly, and `up`
returns it through `--exit-code-from agent`.

The image is `python:3.11-slim` with the pinned dependencies and the
embedding model downloaded at build, so a run needs no download. Its
`ENTRYPOINT` (`docker-entrypoint.sh`) creates the folders the run writes,
gives the ones it created to the `app` user, and then runs the agent as
`app`; the agent and the code it generates never run as root (DEC-276,
DEC-287). Folders that already exist keep their owner (DEC-291). `app` has
UID 1000; on a Linux host whose user has another UID, build with
`UID=$(id -u) docker compose build` so the agent can write to your existing
folders and you can delete what it writes. Those folders are mounted
from the host, so the cost reports (`docs/cost_reports/`), run logs
(`docs/run_logs/`), both workspaces and the response cache appear in the
clone as in a local run (DEC-275). `.dockerignore` keeps every `.env*` file but `.env.example`, the cache,
the records and the local Chroma data out of the image (DEC-282); the key
reaches the container only as an environment variable at run time.
The final report prints the records' paths inside the container
(`/app/docs/run_logs/...`); on the host they are the same files under the
clone's `docs/run_logs/` and `docs/cost_reports/`. A local run prints them as
absolute paths. `docker compose down -v` removes the containers and the
Chroma volume.

## Running the team

```bash
python main.py                  # the graded Module 2 demo task: a Flask API with /health and /echo
python main.py "Implement a Python module that contains a linked list class with insert, delete, search, and reverse methods. All methods must be covered by tests."
python main.py --json           # the whole final ProjectState as JSON, outcome included
QA_MAX_ITERATIONS=2 RUN_TIMEOUT=600 python main.py   # tighter loop limits for one run
```

Each run goes from the requirement to the code with no human input
(DEC-096). Before it starts, everything an earlier run left in `workspace_coder/`
is **moved, never deleted**, to `workspace_coder_history/<timestamp>/`, so each
run starts with an empty workspace (DEC-114). The output lists:

- `[PROGRESS]`: one note per step, in order: the PM's spec and tasks
  ("handoff ready"), then for each task the Coder's pass, the version
  `reflect` sends ("Reflect: task_1 sends v1 for review 1") and the QA's
  verdict ("QA: task_1 done — approved at review 1", or "review 2 of 5 not
  approved; back to the Coder"). With the default `LOG_LEVEL=INFO`, each
  note is also logged live as soon as its step ends (DEC-120), together
  with one line per A2A message.
- `[SPEC]`, `[ACCEPTANCE CRITERIA]` and `[TASKS]`: the PM's spec and each
  task with its priority, status, files, the spec criteria it covers, the
  tasks it was merged from (when more than 8 were consolidated), its
  Given/When/Then criteria and a `result:` line (main file, iterations,
  first line of the last run's output).
- `[WORKSPACE]`: the folder and the files the run wrote.
- `ERROR:` if the run ended with an error, then the `[FINAL REPORT]`,
  printed on every run (DEC-251).
- The **verdict**, always the last line (DEC-181).

### Success, partially completed or error

A run succeeds **only** when there is no error and **the QA approved every
task** (`ProjectState.outcome == "success"`, DEC-165). A task is `done` only
when the QA's executed tests all passed; the Coder alone never closes a task
(DEC-178). There are two bad endings (DEC-228): `partially_completed` (the
system worked, but not every task is approved) and `error` (it could not do
its work). The last line and the exit code say which:

| Last line | Exit code | Meaning |
|---|---|---|
| `RESULT: success` | 0 | The QA approved every task. |
| `RESULT: partially_completed — task_2 not approved` | 1 | The run finished, but the listed tasks were not approved: rejected at the review limit, not verifiable by the QA, out of time, or closed by a call that failed for good. Also `no tasks were planned`. |
| `RESULT: error — <message>` | 1 | The run stopped: the PM failed, a configuration failure (401, 403, a blocked model, a missing key), invalid settings or rates, the workspace could not be archived, or the step limit was reached. |
| (usage message) | 2 | Invalid usage, e.g. an empty requirement. |

A `partially_completed` run **never** says success. A call that fails for
good (after its retries, or with its circuit open) closes only its task, and
the run goes on with the next one (C4.3). Every run prints a final report:
the result, one row per task (done; failed with the class of its failure, its
reason and how it was verified; not attempted), each file with "approved by
the QA" or "not verified", and where the run log, the cost report and the
trace are (`LangSmith: off (LANGSMITH_TRACING is not true)` when the run is
not traced, DEC-288):

```
[FINAL REPORT]
Result: partially_completed — task_2 not approved
Tasks:
  task_1 — done (approved by the QA)
  task_2 — failed: review limit reached; verification rejected; stopped at review 5
      [High] test_task_2.py::test_reverse_single: reverse() on a one-node list raised AttributeError
Files:
  linked_list.py — approved by the QA
  stack.py — not verified
Run log: docs/run_logs/<run_id>.jsonl
Cost report: docs/cost_reports/<run_id>.json
LangSmith: trace <run_id>
```

Each task's `verification` says how its code was checked (DEC-232):
`approved` (the QA's tests pass), `rejected` (they ran and failed),
`unverified` (the QA could not review it) or `none` (never reviewed). The
reasons are `review limit reached`, `the QA could not review it: last error
…` (the QA failed twice, DEC-169; its last error is kept), `A2A protocol
error` (DEC-170), `out of time` (`RUN_TIMEOUT` spent, DEC-168) and
`<Agent> error: <class> on <model> …` (a call that failed for good). A task
whose Coder pass failed after writing files, and whose files the QA then
approved, shows `done (approved after a Coder failure: <class>)` (DEC-231). With
`--json` only the state is printed; the exit code still gives the verdict,
and `outcome`, each task's `status`, `verification`, `error_class`,
`closed_reason` and `qa_report` give the details. The result is also on the
LangSmith root trace (metadata `result`, `reason`, `tasks_done`,
`tasks_failed` and a `result:<value>` tag).

### Retries, circuit breaker and degradation (Module 4, C4.2, C4.3)

Every LLM call (PM, Coder, Reflect, QA), every call of the Coder's tools
(through `dispatch_tool`) and the QA's MCP read go through one wrapper, `call_resilient` in
`orchestration/error_handling.py` (DEC-233). Model calls reach it through a
`create_agent` middleware, so a retry repeats **that call only**, never the
agent's loop; the SDK's own retries are off (`max_retries=0`, DEC-234).

- **Classes** (DEC-220, DEC-227): each failure gets one class from an
  explicit table. `transient` (timeouts, connection errors, 429, 5xx, MCP and
  OS errors) and `unknown` are retried; `permanent_request` (400, 422) and
  `permanent_config` (401, 403, 404, a missing key) are not. A tool call is
  retried when it raises (`transient` or `unknown`); a script that fails is a
  result, not an error, and never repeats. The lab's `read_file` and
  `write_file` turn their own disk errors into an "Error ..." text, and the
  QA's `pytest` run reports a failed start as its status, so those reach the
  agent as results (DEC-255).
- **Retries** (DEC-221): at most `RETRY_MAX` (3) per call, waiting
  `RETRY_BASE_DELAY × 2^(n-1)` seconds capped at `RETRY_MAX_DELAY`, times a
  random jitter factor in [0.5, 1]; a `Retry-After` header replaces the wait.
  Each retry logs a WARNING ("retry 2 of 3 (attempt 3 of 4) after
  APIConnectionError …; waiting 1.62 s"). No wait or attempt passes the run's
  deadline. A call that fails for good raises a `StructuredError` with its
  class, key, reason and attempts.
- **Circuit breaker** (DEC-222, DEC-226): one per model id and one for `mcp`,
  per run (DEC-235). It opens after 3 consecutive calls that failed after
  their retries; while open, calls fail at once with class `circuit_open`
  (no crash, no call to the provider); after `BREAKER_COOLDOWN` seconds it
  half-opens and one probe attempt decides. Every transition is logged at
  WARNING (`breaker openai/gpt-5.4-mini: closed -> open (3 consecutive failed
  calls; cool-down 30 s)`). A run that ends with a breaker open leaves it in
  `BREAKER_STATE_FILE`; the next run, if within an hour, starts that breaker
  `suspect`: its first call keeps all its retries, and if it fails the
  breaker opens at once (DEC-254).
- **Degradation** (DEC-228): one table decides what a call that failed for
  good does. In the PM, or a `permanent_config` in the Coder or the QA, it
  **stops the run** (`RESULT: error`). In Reflect it is **skipped**: the Coder's version
  goes to the QA as it is (DEC-247). In the Coder or the QA it **closes only
  that task** (`failed`, with `error_class` and the reason) and the run goes
  on with the next one, ending `partially_completed`. A Coder pass that fails
  after writing files sends them to the QA instead, skipping Reflect: the
  QA's real tests decide (DEC-231, DEC-253).
- **Where to see it**: retries count in each span's `retries` and in the run
  log's node lines; a failure adds `error_class`, `degradation` (`stop_run`,
  `close_task`, `skip` or `to_review`) and `closed_reason` to its span and
  log line, and `error_class` and `verification` to `task_closed`.

A real run against an address where nothing listens is in
`docs/evidence/c4_2/unreachable_provider.md` (AC-4.2-37).

**Forcing a failure: turn the response cache off.** A requirement already run
within the TTL gets the PM's answers from the cache, so a forced outage (a
bad base URL, an invalid key) would not show at the PM: no retry, no breaker
transition. Run such checks with `CACHE_TTL=0` (or an empty `CACHE_DIR`).
Each run states the cache in its first progress lines, e.g.
`Response cache: on, TTL 3600 s, folder .llm_cache.` (DEC-272).

### Cache, cost and traces (Module 4, C4.1, C4.4, C4.5)

Every run leaves three records with the same id, the `<run_id>` the final
report prints:

| Record | Where | What it holds |
|---|---|---|
| LangSmith trace | project `LANGSMITH_PROJECT`, when `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` is set | One root trace per run (its id is the run id) with a child span per PM, Coder, Reflect and QA execution; each span has `agent_name`, `token_count`, `tool_calls`, `duration_ms`, `retries` and `response_cache_hits` (DEC-207, DEC-213). Without tracing the run goes on, logs a WARNING (DEC-211) and the final report says `LangSmith: off (<reason>)` (DEC-288) |
| Run log | `docs/run_logs/<run_id>.jsonl` (`RUN_LOG_DIR`) | One JSON line per node execution with the span's values, one per closed task, and a last `run_finished` line (DEC-210, DEC-218) |
| Cost report | `docs/cost_reports/<run_id>.json` (`COST_REPORT_DIR`) | Every LLM call (agent, step, task, model, prompt, cached and completion tokens, USD) and its totals per agent, per task and for the run; the parts add up to the total (DEC-212). Prices come from `docs/rates.json` (`RATES_FILE`) |

**Spend per agent and per step** (DEC-230, DEC-263). Each graph node gives its
runs `agent_name` (`pm`, `coder`, `qa`; Reflect counts as `coder`) and each
call states its `step`: `spec` and `tasks` for the PM, `plan`, `react` and
`reflect` for the Coder, `review_<n>` for the QA. At the end of a run the
root span's metadata, the `run_finished` line and the cost report carry the
same summary, built from the same calls:

- `usage_by_agent`: per agent, prompt and completion tokens, `llm_calls`,
  `tool_calls`, `response_cache_hits` and `cost_usd`;
- `tokens_by_step`: tokens per step;
- `rounds_by_task` and `qa_rounds`: QA reviews per task and in total;
- on the root span also the run's `token_count` and `cost_usd`, equal to the
  cost report's totals.

**Response cache** (DEC-224, DEC-258, DEC-260). Every model call goes through
an on-disk cache (`orchestration/llm_cache.py`, a LangChain `BaseCache`). The
key is the model, its parameters, the tools it is given and the exact
messages; the entry is the whole answer, tool calls included, so the tools
still run on a hit and their effects (files written, scripts run) happen
again. Settings:

- `CACHE_TTL`: seconds an answer stays fresh, 3600 by default; an older entry
  is never used, and it is deleted when a lookup finds it (DEC-271).
  `CACHE_TTL=0` turns the cache off.
- `CACHE_DIR`: the folder, `.llm_cache` by default (outside git).

A hit costs 0 tokens and 0 USD and is counted in `response_cache_hits`. This
is not the provider's prompt cache (its KV cache), whose reused prompt tokens
appear as `cached_tokens` and are still paid at a lower rate (DEC-216,
DEC-262). While a model's circuit is open, a call is tried once against the
cache only: a fresh entry answers it, otherwise the structured error stands
(DEC-257, DEC-261); an answer from the cache tells the breaker nothing
(DEC-264). When the QA could not review a task and tries once more on the
same code, that retry skips the cache, so it gets a new answer instead of the
one just rejected (DEC-269).

What hits in practice: the PM's calls repeat exactly for the same
requirement, so a second run within the TTL gets them from the cache, at no
cost. The Coder's prompts carry the memories retrieved from Chroma, which
change from run to run, so its calls rarely hit. In
`docs/evidence/c4_5/cache_hit_expiry.md` the second of three runs of the
same requirement got both PM calls from the cache, and the third, with
`CACHE_TTL=1`, none.

### Trying the generated API

The Coder never starts a server, since a server never ends: `exec_python`
refuses a file that starts one, and the Coder checks its API with a separate
script that calls it in-process through `app.test_client()` (DEC-112,
DEC-116). The API file keeps an `if __name__ == "__main__":` block that
starts the server, so you can run it yourself:

```bash
python workspace_coder/app.py   # the file name is the task's main file in the output
curl http://127.0.0.1:5000/health
curl -X POST -H "Content-Type: application/json" -d '{"a": 1}' http://127.0.0.1:5000/echo
```

## Interface reference

**Command line** (`main.py`):

```
python main.py [REQUIREMENT] [--json]
```

| Argument | Meaning |
|---|---|
| `REQUIREMENT` | What to build, in natural language. Default: the graded Module 2 task, a Flask API with `/health` and `/echo`. In Docker the default is the BST task of the course (the image's `CMD`). |
| `--json` | Print the whole final `ProjectState` as JSON instead of the readable output; the exit code is the same. |

| Exit code | Meaning |
|---|---|
| 0 | `RESULT: success`: the QA approved every task. |
| 1 | `RESULT: partially_completed — …` or `RESULT: error — …`; see [Success, partially completed or error](#success-partially-completed-or-error). |
| 2 | Invalid usage, e.g. an empty requirement. |

**Python** (`orchestration/graph.py`):

```python
from orchestration.graph import run

state = run("Implement a Python module that ...")   # -> ProjectState
state.outcome        # "success" | "partially_completed" | "error"
state.tasks          # each task: status, verification, closed_reason, result, qa_report
state.code           # path -> content of every file the run wrote
state.run_files      # where the run left its run log and cost report
```

`run()` never raises once the requirement is valid: an invalid setting, a
workspace that cannot be archived or the step limit end with `error` set,
and every way of ending writes the cost report (DEC-180, DEC-218). Its
optional arguments (`pm_model`, `coder_model`, `qa_review`, `telemetry`)
let the tests pass fake models; left out, the configured ones are used.
`ProjectState` is a Pydantic model (`orchestration/state.py`), so
`state.model_dump_json()` gives the same JSON as `--json`.

**Settings**: environment variables, read from `.env`; every one is
described in [`.env.example`](.env.example) with its default.

| Group | Variables |
|---|---|
| Provider and models | `OPENROUTER_API_KEY` (required), `OPENROUTER_BASE_URL`, `LLM_MODEL`, `PM_MODEL`, `QA_MODEL`, `EVALUATION_MODEL`, `LLM_TIMEOUT` |
| Memory | `SLIDING_WINDOW_SIZE`, `MEMORY_TOP_K`, `CHROMA_PATH`; `CHROMA_HOST` and `CHROMA_PORT` for a Chroma server (set by `docker-compose.yml`) |
| Tools and workspaces | `EXEC_TIMEOUT` (10 s), `QA_TEST_TIMEOUT`, `READ_MAX_CHARS`, `CODER_WORKSPACE_DIR`, `QA_WORKSPACE_DIR`, `MCP_TIMEOUT` |
| Loop limits | `QA_MAX_ITERATIONS` (5), `QA_MAX_ATTEMPTS`, `RUN_TIMEOUT`, `REFLECTION_MAX_ROUNDS` |
| Resilience | `RETRY_MAX` (3), `RETRY_BASE_DELAY`, `RETRY_MAX_DELAY`, `BREAKER_COOLDOWN`, `BREAKER_STATE_FILE` |
| Cache | `CACHE_TTL` (3600 s; 0 turns it off), `CACHE_DIR` |
| Telemetry | `RATES_FILE`, `COST_REPORT_DIR`, `RUN_LOG_DIR`, `LOG_LEVEL`, `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`, `LANGSMITH_ENDPOINT` |

## How the team works

```mermaid
flowchart TD
    START([START]) --> PM["pm<br/>PM Agent"]
    PM -->|"tasks and no error"| CODER["coder<br/>Coder Agent: one ReACT pass<br/>(task sent back, else next pending)"]
    PM -->|"error or no tasks"| END([END])
    CODER -->|"pass ended"| REFLECT["reflect<br/>self-evaluation, improvement,<br/>best version"]
    CODER -->|"pass failed after writing files"| QA
    CODER -->|"task closed by a Coder failure:<br/>next pending task"| CODER
    REFLECT -->|"A2A review_request"| QA["qa<br/>QA Agent: pytest tests"]
    QA -->|"fix_instruction: same task<br/>approved / unresolved: next task"| CODER
    QA -->|"no task open"| END
    CODER & REFLECT & QA -.->|"error"| END
    PM & CODER & REFLECT & QA -->|"RUN_TIMEOUT spent"| OOT["out_of_time<br/>open tasks failed"]
    OOT --> END
    STATE[("ProjectState (Pydantic)<br/>requirement · spec · tasks + status, result,<br/>history, reviews, qa_report · code ·<br/>messages (A2A) · progress · error · outcome")]
```

Every node reads and writes the shared state (`orchestration/state.py`);
nothing is copied by hand between agents. The edges are in
`orchestration/graph.py`.

1. **`run()`** archives the workspace, reads the loop settings, sets the
   run's deadline (`RUN_TIMEOUT`, monotonic clock) and streams the graph
   with a step limit of `1 + 8 × QA_MAX_ITERATIONS × 3 + 3` (124 by
   default), a guard against routing bugs that keeps the state (DEC-114,
   DEC-180, DEC-198).
2. **`pm`** (`agents/pm_agent.py`) makes two structured calls: the spec
   (name, description, markdown details, acceptance criteria), then the
   tasks, each with an ID, description, Given/When/Then criteria, the spec
   criteria it covers, files (at least one `.py`) and priority. A task of
   only tests or packaging is rejected (DEC-267, DEC-286). The task prompt
   asks for only code tasks, never documentation, tests or review, and a
   task that writes a README, CHANGELOG or `docs/` file, or checks
   docstrings, type hints or a usage example, is rejected (DEC-290). Every
   output is validated with Pydantic and gets one corrective retry, a
   third call that the cost report shows like the others (DEC-083, DEC-087, DEC-088, DEC-095, DEC-117). More than 8 tasks are
   merged deterministically into 8 groups of consecutive tasks, keeping
   every covered criterion (DEC-082, DEC-092). The PM never raises: a
   failure is written to `error`. Every node of the team graph (PM, Coder,
   `reflect`, QA) is wrapped in the same guard, `guard_node`
   (`orchestration/node_guard.py`): an exception is logged with its
   traceback, the task in work is closed `failed` and the run ends with
   `RESULT: error`, never a traceback (DEC-202).
3. **Handoff** (`route_after_pm`): the Coder runs only when the PM left no
   error and at least one task. The tasks in the state, with status
   `pending`, are the handoff; they are JSON-serializable (`--json`)
   (DEC-110).
4. **`coder`** (`agents/coder_agent.py`) runs **one ReACT pass** of the
   Module 1 agent: on the task the QA sent back, else on the `pending` task
   with the lowest priority (DEC-085, DEC-103, DEC-119). A first pass gets
   the task, its criteria, the project context and its files; a correction
   pass also gets the QA's fix instructions with the failing tests' code
   and the task's review history (DEC-184, DEC-187, DEC-195). The task
   stays `in_progress`; only the QA closes it (DEC-178).
5. **`reflect`** (`agents/coder_reflection.py`) is the Coder's
   **self-reflection before QA**: it evaluates the version, improves it
   when it finds any bug, puts the best version on disk and
   sends it to the QA in an A2A `review_request` (see below).
6. **`qa`** (`agents/qa_agent.py`) reviews that version with executed
   pytest tests and answers over A2A: `approved` (task `done`),
   `fix_instruction` (back to the Coder for review n + 1) or `unresolved`
   (review n = `QA_MAX_ITERATIONS` not approved: task `failed` with the
   QA's report). One review is one iteration of the loop; each task has
   its own limit, and review `QA_MAX_ITERATIONS + 1` never starts (DEC-163,
   DEC-176).
7. **`route_after_qa`** goes back to the Coder while a task is open; a
   failed task does not stop the next ones (DEC-164). Every router sends
   the run to **`out_of_time`** once the deadline has passed, which closes
   the open tasks `failed` ("out of time") and keeps the work done
   (DEC-168, DEC-198).

| `ProjectState` field | Written by | Read by |
|---|---|---|
| `requirement` | `run()` | PM |
| `spec`: name, description, details, acceptance criteria, tasks as planned | PM | Coder (project context), `main.py` |
| `tasks`: each `TaskSpec` plus `status` (`pending`/`in_progress`/`done`/`failed`), `result` (`CoderResult`), `reflection`, `reviews`, `history`, `qa_report`, `closed_reason` | PM creates them; Coder, `reflect` and QA update them | every node, routers, `main.py` |
| `code`: file path → content on disk, every file the run wrote | Coder | Coder (files already written), `main.py` |
| `messages`: the A2A messages of the run | `reflect` (`review_request`), QA (answers) | QA (its `review_request`), Coder (the last `fix_instruction`, whose report drives the correction pass, DEC-204), tests |
| `progress`: notes, appended by each step | every node | `main.py` |
| `error`: empty unless the run must stop | `run()`, PM, Coder | routers, `main.py` |
| `deadline`, `deadline_at`: end of the run's time budget | `run()` | routers |
| `outcome`: `success`, `partially_completed` or `error`, computed from the tasks | — | `main.py`, `--json` |

### Around every call and every run (Module 4)

```mermaid
flowchart LR
    NODE["pm · coder · reflect · qa<br/>(guard_node)"] -->|"model call"| MW["create_agent middleware"]
    NODE -->|"tool call, MCP read"| CR
    MW --> CR["call_resilient<br/>≤ RETRY_MAX retries, backoff + jitter,<br/>breaker per model and for MCP"]
    CR --> CACHE{"response cache<br/>(CACHE_TTL)"}
    CACHE -->|"hit"| NODE
    CACHE -->|"miss"| LLM["model on OpenRouter"]
    CR -.->|"failed for good"| DEG["degradation:<br/>stop run · close task · skip Reflect"]
    LLM -->|"tokens, USD"| TEL["RunTelemetry"]
    TEL --> TRACE["LangSmith: one root trace,<br/>a span per agent execution"]
    TEL --> LOG["docs/run_logs/RUN_ID.jsonl"]
    TEL --> COST["docs/cost_reports/RUN_ID.json"]
```

Each part is described below: [retries, circuit breaker and
degradation](#retries-circuit-breaker-and-degradation-module-4-c42-c43),
[cache, cost and traces](#cache-cost-and-traces-module-4-c41-c44-c45).

```mermaid
flowchart LR
    subgraph compose["docker compose up"]
        CHROMA[("chroma<br/>chromadb/chroma:1.5.9<br/>volume chroma_data")]
        AGENT["agent<br/>python:3.11-slim, user app<br/>python main.py"]
    end
    ENV[".env (env_file)"] --> AGENT
    CHROMA -->|"healthy"| AGENT
    AGENT -->|"HTTP :8000"| CHROMA
    AGENT -->|"bind mounts"| HOST["host: docs/cost_reports, docs/run_logs,<br/>workspace_coder, workspace_qa,<br/>workspace_coder_history, .llm_cache"]
```

The container setup is described in [Docker](#docker-module-4-c48).

### Coder ↔ QA over A2A (C3.5)

The graded protocol route is **A2A**, used for the Coder ↔ QA review loop
(DEC-162). Why: the review loop is a dialogue between two agents, which is
what A2A models; MCP models an agent's access to tools, so through it the
agents would only talk indirectly through shared files. The loop had to be
built anyway, so A2A is its envelope, and the Coder's Module 1 tools stay
untouched. The QA still reads the Coder's files through the Lab 3.1 MCP
server (below), but that pathway is not the graded route.

Every message is an `A2AMessage` (Pydantic, `orchestration/a2a.py`) with
**`sender`**, **`receiver`**, **`intent`**, **`payload`** and
**`correlation_id`**. It validates itself: known agents, `sender ≠
receiver`, an intent its receiver accepts (the QA accepts only
`review_request`; the Coder only `fix_instruction`, `approved` and
`unresolved`) and a payload of the model its intent requires (DEC-176,
DEC-189). `send` also checks that a reply answers the open request with
the same `correlation_id`. Messages travel in `ProjectState.messages`, a
mailbox in the shared state, so the loop stays inside the one graph
(C2.3) and every message is in `--json` (DEC-175).

| Intent | From → to | Payload |
|---|---|---|
| `review_request` | coder → qa | task ID, review number n, limit |
| `fix_instruction` | qa → coder | the QA report: one issue and fix per failing test |
| `approved` | qa → coder | the QA report (all tests passed) |
| `unresolved` | qa → coder | the final report, at the limit or after the QA failed twice |

An invalid message is never acted on: it is logged at ERROR and its task
closes `failed` with a protocol-error issue (DEC-170). Each message is
logged when sent, one INFO line:

```
A2A coder -> qa intent=review_request task=task_2 review=1 correlation_id=e0c26eaf-...
A2A qa -> coder intent=fix_instruction task=task_2 review=1 correlation_id=e0c26eaf-...
```

### Self-reflection before QA (C3.4)

The `reflect` node runs after every Coder pass and before every QA review
(DEC-172, DEC-177, DEC-196):

1. **Evaluate** the version with one structured call (`EVALUATION_MODEL`)
   against a fixed rubric: one item per acceptance criterion of the task
   (C0..Cn) plus E1-E11 (empty input, boundaries, repeated values, invalid
   input, interface, state across calls, safe import, security, type
   annotations, style, any other defect). Each item is `ok`, `bug` or `n/a`
   with evidence; each bug names its defect kind and carries a diagnosis
   (location, concrete input, cause, minimal fix). The code maps each kind
   to a severity: High (`logic_error`, `crash`, `security`), Medium
   (`missing_edge_case`, `unclear_error`), Low (annotations, style, naming,
   docstrings) (DEC-182, DEC-183, DEC-200).
2. **Improve** whenever the version has a bug, Low included (DEC-201), so
   the critique always drives a revised version: a ReACT pass
   of the Coder gets the diagnosis and fixes and runs the code, so `result`
   still comes from a real execution (C1.5). Up to `REFLECTION_MAX_ROUNDS`
   rounds per submission.
3. **Rank** the versions by their bug counts compared in order (High, then
   Medium, then Low; a tie goes to the improved version), **restore the
   best one on disk** and send it to the QA. A worse improvement is never
   sent (DEC-182, DEC-196).

A version with no bug is sent unchanged; any bug, Low included, starts an
improvement pass, so the critique always drives the revision (DEC-201,
which replaced DEC-182's High/Medium-only trigger). The log shows every step
(`critique v0: C2 High logic_error ...`, `v0: 1 High, 0 Medium, 2 Low`,
`v1: 0 High, 0 Medium, 0 Low`, `sent v1`). Evidence that the critique
drives a revision and the revised artifact is the one sent: the
planted-bug test AC-3.3-41 (`tests/test_reflection.py`, a `reverse` that
loses nodes is found as High, fixed in v1 and v1 is sent) and its log in
[`docs/evidence/c3_4/`](docs/evidence/c3_4/). If the evaluation gives
no valid output in two calls, the version goes to the QA as it is and the
log says so (DEC-171).

### QA & Debugger Agent (C3.1)

`run_qa` (`agents/qa_agent.py`) is a fixed pipeline, not a ReACT agent
(DEC-144):

1. Reads the task's files from the Coder's workspace **through the MCP
   server** (DEC-145); it never writes the Coder's code (DEC-122).
2. Asks `QA_MODEL` for a draft of pytest tests, one per acceptance
   criterion or edge case, written from the criteria and the code's
   interface, not its bodies; the draft is validated with a per-task
   Pydantic schema (DEC-148, DEC-157, DEC-158). Every test must assert
   (`assert` or `pytest.raises`) and use the task's code, itself or
   through a preamble helper (DEC-205). The preamble holds only imports,
   helpers and constants that name none of the task's code, so importing
   the test file runs none of it (DEC-152, DEC-292), and a draft may have at most as
   many tests as fit in the sandbox's 30 s cap, 10 with the defaults
   (DEC-206). Each rejection is logged at WARNING as `QA draft rejected:
   task=<id> reason=<too_many_tests|no_assert|no_task_code> ...`, so its
   frequency can be counted.
3. Writes the tests to its own folder, `workspace_qa/`, never overlapping
   the Coder's, and runs pytest in the shared sandbox: a subprocess with a
   timeout (`QA_TEST_TIMEOUT` per test; unset, 2 s lowered to fit a low `EXEC_TIMEOUT`, DEC-203), no credentials and isolated from
   the project's pytest configuration (DEC-140, DEC-146, DEC-155, DEC-161).
   Results come from pytest's JUnit XML report and exit code (DEC-147).
4. **Only executed tests create issues**: each failing test is a High
   issue with its location, description, the test's code, the criterion
   and a fix instruction written by a second call that reads the whole code
   (`review_code`); the LLM explains failures but never adds issues or
   decides approval (DEC-174, DEC-191).
5. Returns a `QAReport` whose `approved` is computed: tests ran and none
   failed (DEC-149, DEC-153).

A broken draft of its own (collection error, skipped test) makes it write a
new one within `QA_MAX_ATTEMPTS` model calls; anything that stops the QA
becomes an unapproved report with `qa` issues, never a crash (DEC-141,
DEC-142, DEC-152). In the loop, a review that failed because of the QA is
repeated once without charging the Coder a review (DEC-169).

```bash
python -m agents.qa_agent    # demo: reviews a bundled buggy linked list with the real model
```

### MCP file server (Lab 3.1)

`tools/mcp_server.py` is an MCP server built with the official Python SDK
(`mcp>=1.30,<2`, low-level `Server`, DEC-129, DEC-130). It serves the
Coder's workspace (`CODER_WORKSPACE_DIR`) over stdio (DEC-124, DEC-125):

- tool **`read_file`** (`path` relative to the workspace): the file's
  content, capped at `READ_MAX_CHARS`;
- resource **`file://project/listing`**: every file of the workspace,
  recursive, as relative paths.

It reuses the safety rules of the Coder's tools: strict Pydantic arguments,
confinement to the workspace (`..`, absolute paths and symlinks that leave
it are rejected), hidden entries (`.env`, `.git/`) and `__pycache__/` are
neither listed nor read, and the file really read is checked, not only the
name asked for (DEC-126, DEC-131, DEC-136). Errors are `isError` results
whose text starts with `ERROR:` and names only relative paths; the server
never crashes on a bad request. Each request is logged once to **stderr**
(stdout carries the protocol) with the server's PID, rejected ones at
WARNING; client values are escaped and file contents are never logged
(DEC-127, DEC-136).

`tools/mcp_client.py` starts the server as a child process
(`python -m tools.mcp_server`) with the workspace set explicitly, and waits
at most `MCP_TIMEOUT` seconds per request (DEC-132, DEC-135). The QA uses
its `read_multiple_files`. Demo:

```bash
python -m tools.mcp_client app.py   # prints the tools, the resources, the listing and app.py
```

The demo prints its own PID; the server's log lines, with the server's
PID, appear on stderr, which shows the file was read by another process
through the protocol.

### Memory in the loop

Every Coder pass keeps both memory layers of Module 1: the sliding window
and the Chroma store, queried before each of its LLM calls and injected
into the prompt (C1.2, DEC-186). The QA's fix instructions reach Chroma
through the Coder's correction prompts, so a later task can recall them.
Two LLM calls use no memory on purpose: the PM and the QA, as before, and
the **Coder's self-evaluation**, which sees only the version's files and
the task, with no window and no Chroma. It is a separate critic call
(one structured output, no tools), outside the Coder's ReACT loop: every
ReACT call of the Coder, including the improvement and correction passes,
still queries Chroma first (C1.2). An evaluator that cannot read the
author's reasoning judges the code that is there instead of agreeing with
it, and its opinions never leak into the Coder's memory (DEC-173). The
window keeps whole passes during the loop; compacting them is left for the
cost and latency lab (DEC-185, DEC-259).

## Running the Coder Agent alone (Module 1)

```bash
# Interactive session: each message is a task that runs the ReACT loop
python -m agents.coder_agent

# One task: prints the whole CoderResult as JSON
python -m agents.coder_agent "Write is_palindrome(s) in palindrome.py and test it"
```

The Coder works inside `workspace_coder/` (git-ignored, set by `CODER_WORKSPACE_DIR`): every path it uses is
confined there, and scripts run in a child process with a timeout and without
the agent's credentials. `LOG_LEVEL=INFO` logs the plan, one line per
iteration (tool called, or a text answer sent back) and one per LLM call
(window size and memories retrieved); `LOG_LEVEL=DEBUG` adds the full LLM
input.

### How it works

- **Plan** (`agents/coder_agent.py`): before the loop, one LLM call returns
  a Pydantic-validated `Plan`; it goes into the loop's prompt and into the
  output. It does not count as an iteration (DEC-070, DEC-071).
- **ReACT loop**: a `create_agent` graph with native tool calling, at most
  **10 model calls** per task (DEC-069, DEC-079). Each response calls exactly
  one tool (DEC-074), and every tool has a required `thought` argument, the
  Thought of that step (DEC-072). The task ends only through the `Finish`
  tool (`main_file` or null, `explanation`), validated with Pydantic; a
  response with text and no tool call goes back to the model as an error
  and counts as an iteration (DEC-073).
- **Tools** (`tools/`): `read_file`, `write_file`, `exec_python`. The model
  sees the lab schemas plus `thought` (`tools/agent_tools.py`); a middleware
  validates every call with strict Pydantic models before it runs, and
  `dispatch_tool` validates again and never raises, so invalid arguments
  never reach a tool (DEC-042, DEC-062, DEC-076).
- **Memory** (`memory.py`): a sliding window of the last N tasks of the
  session (each task with all its iterations is one turn), and a Chroma
  semantic store queried **before every LLM call** (the plan call and each
  call of the loop), whose results are injected into the system prompt. It
  stores each task and the outcome of each finished task (DEC-049, DEC-057,
  DEC-058, DEC-077).

### Output and statuses

Every task returns a `CoderResult` (Pydantic) with `status`, `plan` (from
the planning step), `code` (read from the main file on disk), `explanation`,
`result` (output of the last real execution), `main_file`, `iterations` and
`steps` (thought, action, input and observation of each step). It is computed
from the agent's messages after the run (DEC-078).

The status describes the evidence the task produced, not the kind of
request:

| Status | Meaning |
|---|---|
| `success` | `Finish` with a main file this task wrote or ran; the file exists and its last run (with no file written after it) ended without error. |
| `failed_execution` | `Finish` with a main file, but the last valid run failed. |
| `unverified` | `Finish` with a main file but no valid run: never ran, files changed after the run, or the declared file does not exist. |
| `answered` | `Finish` without code from this task (for example a question, even one about a file from an earlier task); nothing was executed (DEC-056, DEC-080). |
| `max_iterations` | 10 model calls without `Finish`. |

Only `success` means the code was checked by a real execution. In the team
graph it is the QA's verdict, not this status, that closes a task
(DEC-178).

## Tests

```bash
pytest tests/                                      # every mocked test, no LLM calls (about 5 min)
pytest tests/ --run-llm                            # also the tests with the real LLM (costs tokens)
pytest tests/test_integration_pipeline.py --run-llm -k graded_demo   # only the Module 2 graded demo
pytest tests/test_integration_loop.py --run-llm -k 40                # the Module 3 linked-list demo
pytest tests/test_reflection.py --run-llm -k 41                      # self-reflection on a planted bug
pytest tests/test_e2e.py --run-llm --evidence-dir docs/evidence/c4_7   # the three published tasks end to end
CHROMA_PATH=.chroma-test python -m tests.test_memory   # Lab 1.1 recall test (tests/test_memory.py), real LLM
```

Every test runs in temporary workspaces, so your `workspace_coder/` and
`workspace_qa/` are never touched. Without `--run-llm`, a test that would
reach a real model fails instead of calling it; the tests marked `llm` are
skipped, and with `--run-llm` and no API key they fail. Test names start
with the acceptance criterion they check (`test_ac_3_3_30_...` checks
AC-3.3-30 of `docs/specs/lab_3_3_a2a_loop.md`).

| Area | Files | What they check |
|---|---|---|
| Tools | `test_file_io.py`, `test_code_executor.py`, `test_server_guard.py`, `test_workspace.py`, `test_workspace_settings.py` | File reads and writes, script and pytest output, errors and timeouts, a file starting a web server is never run (DEC-116), workspace archive and folder settings |
| MCP | `test_mcp_server.py`, `test_mcp_client.py` | The real server in memory and over stdio: `read_file`, the listing, rejected paths (outside, hidden, symlinks), truncation, errors, the log lines, the client's timeout |
| PM | `test_pm_agent.py`, `test_llm_helpers.py` | Spec and task schemas (every task has a `.py` file; no task of only tests or packaging, DEC-267, DEC-286; no documentation task, while a code task is never rejected for its words, DEC-290), the corrective retry, consolidation of more than 8 tasks with every criterion still covered |
| Shared state and A2A | `test_state.py`, `test_a2a.py`, `test_qa_report.py` | Invalid values are rejected and the state survives a JSON round trip; A2A messages with an unknown intent or agent, `sender == receiver`, a wrong payload or a wrong `correlation_id` are rejected; the **QA issue schema** and its computed `approved` |
| Coder node | `test_coder_node.py`, `test_coder_passes.py` | One task per step: its prompt, status, result and accumulated code; the prompts of first, improvement and correction passes |
| Self-reflection | `test_reflection.py` | The rubric schema, kind → severity, the ranking, improvement on any bug (Low included, DEC-201), the best version restored and sent, an unavailable evaluation |
| QA | `test_qa_agent.py` | Real pytest runs on mocked code input: correct code approved, failing tests become High issues with their fix and code, broken drafts retried, timeouts, the Coder's folder untouched |
| Graph and loop | `test_pipeline.py`, `test_integration_pm.py`, `test_integration_coder.py`, `test_integration_pipeline.py`, `test_integration_loop.py`, `test_loop_settings.py` | The PM → Coder handoff in one graph; **loop success** (AC-3.3-29), **loop max iterations**: exactly `QA_MAX_ITERATIONS` reviews, task failed, run partially completed (AC-3.3-30); QA feedback driving a revision with the real QA (AC-3.3-31); QA failure retried, protocol error, next task after a failure, out of time; loop settings from the environment |
| Entry point | `test_main.py`, `test_node_guard.py` | Output, final report, `RESULT:` verdict and exit codes; a node that raises ends the run with `RESULT: error`, never a traceback |
| Resilience (Lab 4.2) | `test_error_handling.py`, `test_resilient_calls.py`, `test_circuit_breaker.py`, `test_degradation.py`, `test_final_report.py` | Error classes, at most 3 retries with exponential backoff and jitter at the single call (model, tool, MCP), the breaker opening after 3 failed calls, failing fast, half-opening and logging each transition, a `suspect` start after a run that left it open; what a failure stops, closes or skips, a failed Coder pass reviewed by the QA, and the final report |
| Traces and cost (Lab 4.1, Lab 4.3) | `test_tracing.py`, `test_usage.py`, `test_cost_report.py`, `test_run_log.py`, `test_telemetry_tolerance.py` | Telemetry missing or broken never changes a run's result; one root trace per run with a span per agent execution and its metadata; every LLM call recorded with its tokens and cost, response cache hits counted apart from `cached_tokens`; the cost report and the run log adding up; `agent_name` and `step` on every LLM run and the same spend summary on the root span, the run log and the report |
| Response cache (Lab 4.3) | `test_llm_cache.py` | A hit within the TTL, expiry, `CACHE_TTL=0`, a broken entry read as a miss, the tools still run on a hit, the open circuit answered from a fresh entry only and the hit telling the breaker nothing, the QA's retry asking the model again, the role-to-model defaults |
| Real LLM (`llm`) | `test_smoke.py`, `test_integration_pm.py`, `test_integration_coder.py`, `test_integration_pipeline.py`, `test_qa_agent.py`, `test_reflection.py`, `test_integration_loop.py` | A Coder task run; the PM's spec; the **Module 2 graded demo**, whose API passes the request fixture in `tests/api_fixture.py`; the live QA; the planted-bug self-reflection (AC-3.3-41); the **linked-list demo** through the whole team, whose QA tests call `insert`, `delete`, `search` and `reverse` and pass (AC-3.3-40) |
| Request fixture | `test_api_fixture.py` | The fixture passes a correct API and fails one that answers 415 to a body that is not JSON (DEC-118) |
| End to end (Lab 4.4) | `test_e2e.py`, `test_e2e_fixtures.py`, `e2e_fixtures.py` | The real team on the published BST, linked-list and API tasks, sent word for word; our own fixtures, not the QA's tests, check the generated code in a subprocess: the class is found by its methods, values come back sorted or in list order, searches, deletes (head, middle, tail, a missing value) and reverse; each fixture passes a correct implementation with other names and fails broken ones (DEC-273, DEC-280); `--evidence-dir` copies each run's code, fixture output, cost report and run log (DEC-281) |
| Docker (Lab 4.4) | `test_docker_files.py` | The Dockerfile (Python 3.11 slim, pinned requirements, `ENTRYPOINT`, the drop to the `app` user), `.dockerignore` (no `.env`, cache or records) and the compose file (Chroma's health check, `service_healthy`, `env_file`, the mounted records) |
| Safety and limits (Lab 4.4) | `test_memory_behaviour.py`, `test_tools_behaviour.py`, `test_coder_limits.py`, `test_requirements.py`, `test_docs.py` | The current input never comes back as a memory, a failed turn leaves the window as it was, exact duplicates update one memory; tools confined to the workspace, scripts run with no credentials in their environment, in their own folder, with stdin closed and their whole process group killed; the Coder stops at 10 model calls whether it answers text or calls tools forever, invalid tool arguments never run the tool, the result comes from the messages; every dependency pinned to the installed version; the evidence index and the README's paths match the repo |

The mocked tests use scripted fake chat models (`tests/fakes.py`), so they
check the agents' and the graph's behavior without an API key.

**Live evidence** (logs and reports of real runs) is filed by criterion in
[`docs/evidence/`](docs/evidence/README.md), whose index says what each file
shows and how to reproduce it (DEC-199, DEC-279). For Module 3: the planted-bug
self-reflection, the linked-list demo from pytest and from `main.py`
(`RESULT: success`), and a run where the QA sent a task back four times
and approved it at review 5, the last allowed. For Module 4: a trace and its
run log (C4.1), retries and the breaker against an unreachable provider
(C4.2), cost reports that add up (C4.4), cache hits and expiry and the
models per role (C4.5), the three published tasks end to end (C4.7), a
clean `docker compose up` and the image's contents (C4.8) and an assessor
walkthrough of this README (C4.9).

## Repository layout

```
main.py          entry point: runs the team for a requirement
agents/          pm_agent.py (PM node), coder_agent.py (Coder and its graph node),
                 coder_reflection.py (self-reflection, reflect node),
                 qa_agent.py (QA and its graph node), llm_helpers.py (validated structured calls)
tools/           file_io.py, code_executor.py, handlers.py (validation, dispatch), schemas.py,
                 agent_tools.py (LangChain adapter), mcp_server.py, mcp_client.py
orchestration/   graph.py (team graph and run()), state.py (shared state), a2a.py (A2A messages),
                 qa_report.py (QA issues and report), settings.py (run settings),
                 workspace.py (archive), node_guard.py (node failures),
                 error_handling.py (retries, breakers), breaker_memory.py, llm_cache.py,
                 telemetry.py, tracing.py, usage.py, pricing.py, cost_report.py, run_log.py
tests/           pytest tests, fakes, the API request fixture (api_fixture.py)
docs/            decisions.md, improvements.md, specs/ (one per lab), evidence/ (by
                 criterion), rates.json
memory.py        two-tier memory
llm_client.py    shared chat model (ChatOpenAI → OpenRouter)
requirements.txt, constraints.txt   pinned dependencies; pytest.ini   pytest settings
.env.example     every setting with its default (copied to .env, never committed)
docs/cost_reports/, docs/run_logs/   each run's records (git-ignored, created by the first run)
workspace_coder/ the Coder's working folder (git-ignored)
workspace_qa/    the QA's tests (git-ignored)
workspace_coder_history/  files of earlier runs (git-ignored)
Dockerfile, docker-compose.yml, docker-entrypoint.sh, .dockerignore   the container (Module 4)
```

## Design decisions (Module 1)

Key decisions by rubric criterion. The full record, with the alternatives
considered, is in [`docs/decisions.md`](docs/decisions.md); the code cites
each `DEC-NNN` it applies. Ideas beyond the requirements are in
[`docs/improvements.md`](docs/improvements.md).

**C1.1 Project setup**
- Labs live inside the required scaffold; shared modules (`memory.py`,
  `llm_client.py`) sit at the root, split by responsibility — DEC-001,
  DEC-033, DEC-035
- LangGraph as the framework; the Coder is a `create_agent` graph —
  DEC-068, DEC-069
- LLM through OpenRouter with LangChain's `ChatOpenAI`; model set by
  `LLM_MODEL` and passed per agent — DEC-002, DEC-075
- Python 3.11 locally via uv — DEC-032

**C1.2 Memory**
- The window keeps the last N turns; a turn is one task with all its
  iterations — DEC-004, DEC-048, DEC-057
- Chroma with local embeddings (no extra API key) and an on-disk store, so
  memories survive between runs — DEC-003
- Retrieval runs before every LLM call (a middleware rebuilds the input of
  each model call), queried by the task, and its results go into the system
  message; memories already in the window are skipped — DEC-015, DEC-016,
  DEC-050, DEC-058, DEC-077
- Stored: each task and the outcome of each finished task, not tool
  observations — DEC-049, DEC-059
- A failed LLM call raises and leaves the window untouched — DEC-027,
  DEC-028, DEC-031
- Every LLM call logs the window state and the memories retrieved — DEC-025

**C1.3 Tools**
- File tools work only inside `workspace_coder/`; arguments are validated by strict
  Pydantic models — DEC-036, DEC-042
- Scripts run in a subprocess with a 10 s default timeout (env var, 30 s
  cap); on timeout the whole process group is killed — DEC-037, DEC-044,
  DEC-045
- Scripts get an allowlisted environment, so no credentials — DEC-039,
  DEC-043
- `exec_python` always returns a useful text (output, exit code or timeout)
  — DEC-038
- Every tool call is validated with strict Pydantic models before the tool
  runs, with short error messages; `dispatch_tool` validates again and never
  raises — DEC-062, DEC-067, DEC-076

**C1.4 ReACT loop**
- Native tool calling in a `create_agent` loop; at most 10 model calls,
  enforced by LangChain's call limit placed last in the middleware —
  DEC-069, DEC-070, DEC-079
- A validated `Plan` before the loop — DEC-071
- Every tool call carries a `thought`; one tool per call; the task ends only
  through `Finish`, and text answers go back as errors — DEC-072, DEC-073,
  DEC-074
- Every step is recorded in `steps` — DEC-078

**C1.5 Structured output**
- `CoderResult` (Pydantic) is the output of a whole task — DEC-065
- `code` is read from the main file the agent declares, so it matches the
  written artifact — DEC-052
- `result` comes from the last real execution with no file written after it;
  the status says how the task ended — DEC-055, DEC-056, DEC-063
- A declared main file only counts if this task wrote or ran it; an existing
  file from an earlier task makes the answer `answered`, a missing one
  `unverified` — DEC-080

**C1.6 Verification**
- The smoke test runs a real task with the real LLM (opt-in with
  `--run-llm`) and checks the generated code's behavior in a subprocess —
  DEC-054, DEC-066

**Known simplifications** (provisional, to revisit)
- Memory deduplication only catches exact repeats — DEC-011
- One run id per process, no session id — DEC-014
- Retrieval returns the top K without a relevance threshold — DEC-017
- LLM retries are `ChatOpenAI`'s defaults until Module 4 (C4.2) — DEC-075;
  since Lab 4.2 they are ours (`max_retries=0` and `call_resilient`, DEC-234)

## Design decisions (Module 2)

Specs with the acceptance criteria and tests of each lab:
[`docs/specs/`](docs/specs/) (PM Agent, Coder node, pipeline).

**C2.1 Specification**
- The PM is a fixed two-call pipeline, spec then tasks, on a larger model
  (`PM_MODEL`); it never raises, failures end in `error` — DEC-086, DEC-087,
  DEC-270
- The spec has name, description, markdown details and acceptance criteria;
  every criterion must be covered by a task — DEC-083
- A requirement's "covered by tests" clause is met by the QA, which writes
  and runs the tests of every task (C3.1): the spec states it under
  Constraints & Assumptions instead of as a criterion, so no task is made of
  tests, and a task whose Python files are all test files fails validation
  — DEC-267
- 2 to 8 tasks, as few as the requirement allows; several tasks may extend
  the same file; every task changes Python code — DEC-081, DEC-084, DEC-117
- Task criteria are structured Given/When/Then — DEC-095
- Each structured call is Pydantic-validated (`create_agent` with
  `ToolStrategy`) and an invalid output gets one corrective retry —
  DEC-088, DEC-091

**C2.2 Shared state**
- `ProjectState` is a Pydantic model; the graph is built on it — DEC-089
- The spec keeps the tasks as planned; `tasks` holds them as executed, with
  status and `CoderResult` — DEC-090, DEC-101, DEC-107
- `code` holds the files each task actually wrote, read from disk — DEC-106

**C2.3 Handoff**
- PM and Coder are nodes of one LangGraph graph in `orchestration/` —
  DEC-094, DEC-100
- The Coder runs only when the PM left no error and at least one task;
  the pending tasks in the state are the handoff — DEC-110
- The node turns a task (ID, description, criteria, files) plus the project
  context and existing files into the Coder's prompt — DEC-098, DEC-105

**C2.4 Execution and progress**
- Priority is the execution order; the Coder runs the pending task with
  the lowest priority, one per step, and loops while tasks are pending —
  DEC-085, DEC-103, DEC-119
- Each progress note is logged as soon as its step ends — DEC-120
- More than 8 tasks are merged into 8 even groups of consecutive tasks,
  keeping their criteria and `merged_from` — DEC-082, DEC-092
- A failed task does not stop the others; a fatal error ends the run — DEC-097,
  DEC-102; since Module 3 one shared guard does this for every node — DEC-202
- One memory window per run, shared by its tasks and passed in the run
  context — DEC-099, DEC-104, DEC-109
- A step limit ends a runaway loop and keeps the state; since Module 3 it
  follows the loop limit — DEC-115, superseded by DEC-180

**C2.5 Working two-agent system**
- Flask is a project dependency, so generated APIs can run — DEC-108
- The Coder never runs a server: `exec_python` refuses a file that starts
  one, and APIs are checked with a script that calls them in-process; the
  API file still serves when run with `python` — DEC-112, DEC-116
- A body that is not JSON gets 400 whatever its content type, and the
  request fixture checks four such bodies — DEC-118
- Every agent is told that Flask is the only third-party package
  installed, so no plan asks for FastAPI or other packages — DEC-121
- A run succeeds only with no error and every task done; the verdict line
  and the exit code say so — DEC-111, superseded in Module 3 by DEC-181
  (`done` now means approved by the QA)

**C2.6 Explanation**
- Framework unchanged from Module 1 (LangGraph) — DEC-068
- `main.py` runs the graded demo by default and can print the state as JSON
  — DEC-096

**Known simplifications** (provisional, to revisit)
- Each run starts with an empty workspace (earlier files are archived to
  `workspace_coder_history/`); continuing an existing project is a future
  improvement (IMP-011) — DEC-114
- After a fatal error, `code` may miss files the failed task wrote (IMP-009)

## Design decisions (Module 3)

Specs: [`docs/specs/lab_3_1_mcp_server.md`](docs/specs/lab_3_1_mcp_server.md),
[`lab_3_2_qa_agent.md`](docs/specs/lab_3_2_qa_agent.md) and
[`lab_3_3_a2a_loop.md`](docs/specs/lab_3_3_a2a_loop.md).

**C3.1 QA agent**
- The QA writes real pytest tests from each task's acceptance criteria and
  runs them in the sandbox with a timeout — DEC-137, DEC-138, DEC-146
- Only executed tests create issues and grant approval; the LLM only
  writes the fix of each failing test — DEC-149, DEC-174
- A fixed pipeline on a small model, reading through MCP, writing only in
  its own folder — DEC-122, DEC-140, DEC-144, DEC-145, DEC-150
- A QA that cannot do its job returns an unapproved report, never a crash —
  DEC-141, DEC-142

**C3.2 Review loop**
- Each task is reviewed in its own loop; a failing review sends the task
  back to the Coder with the QA's fix instructions and the test code —
  DEC-163, DEC-187, DEC-191
- Each task keeps its review history in the state — DEC-184
- Only the QA's verdict closes a task — DEC-178

**C3.3 Termination**
- `QA_MAX_ITERATIONS` (default 5) reviews per task, read per run; at the
  limit the QA answers `unresolved` with the report of unresolved issues —
  DEC-163, DEC-176, DEC-180
- The task stays failed and the run goes on; the run is `success` only if
  every task was approved, with a final report and exit code 1 otherwise —
  DEC-164, DEC-165, DEC-181
- `RUN_TIMEOUT` per run and `LLM_TIMEOUT` per call bound the whole run —
  DEC-166, DEC-168, DEC-198
- A failure of the QA itself is retried once and never charged to the Coder
  — DEC-169

**C3.4 Self-reflection**
- A `reflect` node between the Coder and the QA evaluates every version
  against a rubric, improves it on any bug, Low included, and sends the
  best — DEC-172, DEC-177, DEC-183, DEC-196, DEC-201
- A version with no bug is sent unchanged; the critique-driven revision is
  shown by AC-3.3-41 and `docs/evidence/c3_4/` — DEC-201
- The evaluation uses the small model, measured on the planted bug, and no
  memory — DEC-173, DEC-256, DEC-268

**C3.5 Protocol**
- A2A for the Coder ↔ QA loop; MCP stays as the QA's file access — DEC-162
- Five-field messages that validate their intent and payload, in a mailbox
  in the shared state, each one logged — DEC-175, DEC-176, DEC-189
- An invalid message closes its task as a protocol error — DEC-170

**C3.6 Tests**
- Mocked tests of the QA issue schema, loop success and loop max
  iterations; the live linked-list demo passes the QA's generated tests for
  all four methods — AC-3.3-29, AC-3.3-30, AC-3.3-40, DEC-199

**Known simplifications** (provisional, to revisit)
- The window keeps whole ReACT passes during the loop — DEC-185 (IMP-020)
- A failed task is not re-planned by the PM — DEC-164 (IMP-018)

## Design decisions (Module 4)

Specs: [`docs/specs/lab_4_1_tracing.md`](docs/specs/lab_4_1_tracing.md),
[`lab_4_2_resilience.md`](docs/specs/lab_4_2_resilience.md),
[`lab_4_3_cache_cost.md`](docs/specs/lab_4_3_cache_cost.md) and
[`lab_4_4_delivery.md`](docs/specs/lab_4_4_delivery.md).

**C4.1 Tracing**
- LangSmith, one root trace per run whose id is the run id, a child span per
  PM, Coder, Reflect and QA execution with `agent_name`, `token_count`,
  `tool_calls` and `duration_ms` — DEC-207, DEC-208, DEC-213, DEC-217
- A per-run JSON-lines log with the same values; telemetry never breaks a
  run — DEC-209, DEC-210, DEC-211, DEC-218, DEC-219

**C4.2 Retries**
- At most 3 retries per model, tool or MCP call, exponential backoff with
  jitter, at the single call, never past the run's deadline — DEC-220,
  DEC-221, DEC-233, DEC-234, DEC-236, DEC-243, DEC-244, DEC-255
- Failures are classified; permanent ones are not retried, unknown ones
  are — DEC-220, DEC-227, DEC-239

**C4.3 Circuit breaker and degradation**
- One breaker per model and one for MCP, opening after 3 calls that failed
  after their retries, half-open after `BREAKER_COOLDOWN`, each transition
  at WARNING — DEC-222, DEC-226, DEC-229, DEC-235, DEC-241, DEC-242, DEC-254
- While open: a fresh cached answer or a structured error, never a crash;
  a failure stops the run, closes one task or skips Reflect — DEC-223,
  DEC-228, DEC-231, DEC-247, DEC-253, DEC-257, DEC-261

**C4.4 Tokens and cost**
- Every LLM call recorded with prompt, cached and completion tokens and USD
  from `docs/rates.json`, per agent and per step; a cost report per run
  whose parts add up — DEC-212, DEC-214, DEC-215, DEC-216, DEC-230, DEC-263

**C4.5 Cache and models per role**
- An on-disk response cache with a TTL; hits counted apart from the
  provider's KV cache — DEC-224, DEC-258, DEC-260, DEC-262, DEC-264,
  DEC-269, DEC-271, DEC-272
- The larger model for the PM, small ones for the Coder, its
  self-evaluation and the QA — DEC-256, DEC-268, DEC-270

**C4.6 Safety**
- Every LLM output validated with Pydantic before acting; a PM task of only
  tests, packaging or documentation is rejected and planned again, and the
  PM's prompt asks for only code tasks — DEC-267, DEC-286, DEC-290
- No secret in the image; the generated code runs as a non-root user —
  DEC-276, DEC-282, DEC-287

**C4.7 Tests**
- Mocked unit and integration suites for each agent, memory, tools and the
  limits; the real team on the three published tasks, checked by our own
  fixtures — DEC-273, DEC-274, DEC-280, DEC-281, DEC-285
- Every dependency pinned to the tested version — DEC-277, DEC-284

**C4.8 Docker**
- Python 3.11, an `ENTRYPOINT`, Chroma healthy before the agent, secrets
  from `env_file`, the records on the host; a clean `docker compose up`
  runs the BST task — DEC-275, DEC-282, DEC-283, DEC-287

**C4.9 Documentation**
- This README checked against the deployed system, with an assessor
  walkthrough from a clean clone; evidence filed by criterion — DEC-278,
  DEC-279

**Known simplifications** (to revisit)
- Cost and latency optimization is a final lab of its own — DEC-259
- The per-agent chart in LangSmith Monitoring is in the backlog — DEC-265
  (IMP-035)
