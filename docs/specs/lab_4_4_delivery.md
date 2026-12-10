# Spec: Lab 4.4 — Tests, deployment and documentation of the operable system

- **Status:** approved (2026-12-09) · done (2026-12-10)
- **Sources:** project guide (Module 4, `docs/course_reference.txt` Part A4),
  rubric C4.7, C4.8 and C4.9, the C4.6 parts about Docker; the three
  published demo tasks (REST API, linked list, binary search tree); the
  tests deferred in CLAUDE.md "Pendientes". There is no lab handout: Module 4
  has only Lab 4.1, the rest is split into our own specs.
- **Decisions:** DEC-273..DEC-278 (product), DEC-279..DEC-284 (technical);
  DEC-285..DEC-292 during the tasks.
  Revisited here: DEC-007 (memory tests), DEC-024 (superseded by DEC-284),
  DEC-036 and DEC-039 (executed code in Docker, DEC-276), DEC-254 (breaker
  file on a volume, DEC-275).

## Goal

The required behaviour is proven by tests: mocked unit tests of memory, tools
and every agent, including the limits the assessor forces, and end-to-end
tests where the real team builds the three published tasks and our own
fixtures check the generated code. A clean `docker compose up` runs the
published BST task end to end with Chroma as a healthy service, pinned
dependencies and no secret in the image. The README is checked against the
deployed system, and the evidence is filed by criterion.

## Guide vs project

| Guide / rubric says | Project situation | What we do |
|---|---|---|
| Mocked unit tests cover each agent (C4.7) | PM, QA and Coder node tests exist; memory, tools and the Coder's limits were deferred | AC-4.4-4..16 (DEC-274) |
| An E2E test runs the full pipeline on a realistic task and the generated code passes the supplied fixture, including the BST (C4.7) | Only the API has a fixture (Lab 2.3); no BST or linked-list fixture, no full-team E2E | Real-team E2E for the three published tasks with behaviour-based fixtures (DEC-273, DEC-280) |
| Dockerfile, Compose with Chroma health check, `env_file`, clean `docker compose up` (C4.8) | `Dockerfile` and `docker-compose.yml` are empty; dependencies unpinned | DEC-275, DEC-276, DEC-282..DEC-284 |
| Docs agree with the deployed system (C4.9) | README written lab by lab | Final pass and a recorded assessor walkthrough (DEC-278) |
| — | Evidence filed by our lab numbers; course handouts in git | Evidence by criterion, handouts untracked (DEC-279) |

## Acceptance criteria

`Origin`: `C<x>.<y>` (rubric), `lab` or `ours`.
`Verify`: `unit` (fake model), `integration`, `llm` (real key, `--run-llm`)
or `manual`.

### Evidence and repository (DEC-279)

#### AC-4.4-1 — The evidence index matches the evidence folder

- **Origin:** ours (DEC-279), C5.4
- **Verify:** unit — `tests/test_docs.py::test_ac_4_4_1_evidence_index_matches_folder`
- **Given** `docs/evidence/` and its `README.md`
- **When** the index is read
- **Then** every file under `docs/evidence/` is listed in the index under a
  criterion folder named `c<x>_<y>`, and every path the index lists exists

#### AC-4.4-2 — Every repository path the README names exists

- **Origin:** C4.9
- **Verify:** unit — `tests/test_docs.py::test_ac_4_4_2_readme_paths_exist`
- **Given** the README
- **When** each backticked or linked path under `docs/`, `tests/`,
  `agents/`, `orchestration/` or `tools/` is checked
- **Then** each one exists in the repository

#### AC-4.4-3 — The lab handouts are not versioned

- **Origin:** ours (DEC-279)
- **Verify:** manual — `git ls-files docs/labs` prints nothing; `.gitignore`
  has `docs/labs/`; the files are still on disk

### Memory (DEC-274; deferred since Lab 1.1)

Tests in `tests/test_memory_behaviour.py`, with a fake LLM and in-memory
Chroma (DEC-006).

#### AC-4.4-4 — The current input never comes back as a memory

- **Origin:** C1.2 (DEC-031)
- **Verify:** unit — `test_ac_4_4_4_current_input_not_retrieved`
- **Given** a stored past memory, and the current input already stored, as
  `run_agent` stores it before the turn (DEC-019)
- **When** the context of the turn is built with that input
- **Then** the retrieved memories hold the past memory and not the current
  input, and the input appears once, after the window

#### AC-4.4-5 — A failed turn leaves the window intact

- **Origin:** C1.2 (DEC-028, DEC-031)
- **Verify:** unit — `test_ac_4_4_5_failed_turn_window_intact`
- **Given** a window with two turns and a fake model that raises a
  permanent error (no retry)
- **When** `run_agent` runs a task
- **Then** the error propagates, the window holds the same two turns, and the
  task is in long-term memory
- An empty text reply is no longer a failed turn: since `create_agent`
  (DEC-069) it is nudged towards a tool call and, repeated, ends the task at
  10 iterations (AC-4.4-13); DEC-029 is superseded by DEC-069.

#### AC-4.4-6 — An exact duplicate updates the memory instead of adding one

- **Origin:** C1.2 (DEC-011)
- **Verify:** unit — `test_ac_4_4_6_exact_duplicate_updates`
- **Given** a stored memory
- **When** the same text is stored again, and then a paraphrase
- **Then** the collection has one memory for the duplicate and a second one
  for the paraphrase

### Tools (DEC-274; deferred since Lab 1.2)

Tests in `tests/test_tools_behaviour.py`, through `TOOL_HANDLERS` with a
temporary workspace.

#### AC-4.4-7 — A path outside the workspace is rejected and the tool does not run

- **Origin:** C1.3 (DEC-036, DEC-042)
- **Verify:** unit — `test_ac_4_4_7_path_outside_workspace`
  [`../`, absolute path, symlink to outside] × [read, write, exec]
- **Given** a file outside the workspace
- **When** a tool is called with a path that resolves to it
- **Then** the result is an error string, nothing outside is read, written
  or run

#### AC-4.4-8 — The script runs without credentials

- **Origin:** C1.3, C4.6 (DEC-039, DEC-043)
- **Verify:** unit — `test_ac_4_4_8_script_env_allowlist`
- **Given** `OPENROUTER_API_KEY`, `LANGSMITH_API_KEY` and `DATABASE_URL` set
  in the agent's environment
- **When** a script prints its environment
- **Then** none of them is in it, and only the allowlisted variables are

#### AC-4.4-9 — The script runs in its own directory

- **Origin:** C1.3 (DEC-040)
- **Verify:** unit — `test_ac_4_4_9_script_cwd`
- **Given** a script in a subfolder of the workspace that prints its working
  directory and reads a sibling file by relative path
- **When** it is executed
- **Then** the working directory is the script's folder and the read works

#### AC-4.4-10 — Output rules: stdin closed, no-output message, truncation keeps the end

- **Origin:** C1.3 (DEC-038)
- **Verify:** unit — `test_ac_4_4_10_exec_output_rules`
- **Given** a script that reads stdin, one that prints nothing, and one that
  prints more than the output limit and then raises
- **When** each is executed
- **Then** the first ends at once without waiting for the timeout, the
  second returns the no-output message (never an empty string), and the
  third keeps the end of the output with the error

#### AC-4.4-11 — `read_file` is capped with a mark

- **Origin:** C1.3 (DEC-041)
- **Verify:** unit — `test_ac_4_4_11_read_cap`
- **Given** a file longer than `READ_MAX_CHARS`
- **When** it is read
- **Then** the content is cut at the limit and says it was truncated

#### AC-4.4-12 — The timeout kills the whole process group

- **Origin:** C1.3 (DEC-044)
- **Verify:** unit — `test_ac_4_4_12_timeout_kills_group`
- **Given** a script that starts a child process writing a file every 0.1 s
  and then sleeps past the timeout
- **When** it is executed with a 1 s timeout
- **Then** the result reports the timeout, and the file stops growing after
  it (the child is dead)

### Coder limits and results (DEC-274; deferred since Lab 1.3)

Tests in `tests/test_coder_limits.py`, with `ScriptedChatModel`.

#### AC-4.4-13 — A model that only answers text stops at 10 calls

- **Origin:** C1.4 (DEC-079) — first of the deferred tests
- **Verify:** unit — `test_ac_4_4_13_text_only_stops_at_10`
- **Given** a fake model that always answers text without a tool call
- **When** the Coder runs a task
- **Then** the model is called exactly 10 times, the run ends without an
  exception and the result's status is `max_iterations`

#### AC-4.4-14 — A model that calls tools without finishing stops at 10 calls

- **Origin:** C1.4 (DEC-079)
- **Verify:** unit — `test_ac_4_4_14_endless_tools_stop_at_10`
- **Given** a fake model that always calls `exec_python` and never `Finish`
- **When** the Coder runs a task
- **Then** the model is called exactly 10 times and the status is
  `max_iterations`

#### AC-4.4-15 — Invalid tool arguments never run the tool

- **Origin:** C1.3, C4.6 (DEC-076)
- **Verify:** unit — `test_ac_4_4_15_invalid_args_not_run`
  [missing field, wrong type, unknown tool]
- **Given** a fake model whose first call has invalid arguments, then a
  valid `Finish`
- **When** the Coder runs
- **Then** the tool is not executed (no file written, no script run) and
  the model receives the invalid-arguments error message

#### AC-4.4-16 — `CoderResult` is computed from the final messages

- **Origin:** C1.5 (DEC-078)
- **Verify:** unit — `test_ac_4_4_16_result_from_messages`
- **Given** invented message lists: write then exec then `Finish`; exec then
  write without a later exec; no `Finish`
- **When** the result is built
- **Then** steps, `code` (read from disk), `result` (the last valid
  execution) and status follow DEC-055, DEC-056 and DEC-078

### Pinned dependencies (DEC-277, DEC-284)

#### AC-4.4-17 — The installed versions are the pinned ones

- **Origin:** C4.8
- **Verify:** unit — `tests/test_requirements.py::test_ac_4_4_17_pins_match_installed`
- **Given** `requirements.txt` and `constraints.txt`
- **When** they are parsed
- **Then** every requirement is pinned with `==`, `requirements.txt` has
  `-c constraints.txt`, and each pinned version equals the installed one

### End-to-end (DEC-273, DEC-280, DEC-281)

#### AC-4.4-18 — Each fixture tells a correct implementation from a broken one

- **Origin:** C4.7 (DEC-280)
- **Verify:** unit — `tests/test_e2e_fixtures.py::test_ac_4_4_18_fixture_tells_apart`
  [BST, linked list] and `test_ac_4_4_18_no_match_names_what_it_wanted`
- **Given** reference implementations with other file and class names than
  ours (a linked list that appends and one that prepends, raises
  `ValueError` on a missing `delete` and returns a new list from `reverse`),
  and broken ones (unsorted in-order, `search` always true, `reverse` that
  loses a node, `delete` of a missing value raising another error)
- **When** the fixture runs on each
- **Then** it passes each reference and fails each broken one for its own
  fault (the output names the failed check); deleting a missing value may
  return or raise `ValueError`/`LookupError` as long as the list is
  unchanged, since the published task does not say; on a
  workspace with no matching class it fails naming the methods it looked
  for

#### AC-4.4-19 — The team builds the published BST and it passes the fixture

- **Origin:** C4.7
- **Verify:** llm — `tests/test_e2e.py::test_ac_4_4_19_bst`
- **Given** the published BST requirement, unchanged
- **When** the real team runs
- **Then** the run ends `success`, the BST fixture passes on the generated
  code, and with `--evidence-dir` the code, the fixture output, the cost
  report and the run log are copied there

#### AC-4.4-20 — The team builds the published linked list and it passes the fixture

- **Origin:** C4.7
- **Verify:** llm — `tests/test_e2e.py::test_ac_4_4_20_linked_list`
- Same as AC-4.4-19 with the linked-list requirement and fixture

#### AC-4.4-21 — The team builds the published API and it passes the request fixture

- **Origin:** C4.7, C2.5
- **Verify:** llm — `tests/test_e2e.py::test_ac_4_4_21_api`
- Same as AC-4.4-19 with the API requirement and `tests/api_fixture.py`,
  in process and as a real server

#### AC-4.4-22 — Evidence is written only with `--evidence-dir`

- **Origin:** ours (DEC-281)
- **Verify:** unit — `tests/test_e2e_fixtures.py::test_ac_4_4_22_evidence_only_on_request`
- **Given** a finished fake run
- **When** the evidence helper is called with and without a folder
- **Then** with a folder it holds the generated files, the fixture output,
  the cost report and the run log; without one nothing is written

### PM tasks with behaviour (DEC-286)

#### AC-4.4-28 — A packaging-only task is sent back to the PM

- **Origin:** C2.1, C3.1 (DEC-286; found by the live BST run of T5)
- **Verify:** unit — `tests/test_pm_agent.py::test_ac_4_4_28_scaffolding_task_retried`
  [`__init__.py`, `__init__.py` and `setup.py`, `__init__.py` and a README,
  `__init__.py` and a test file] and `test_ac_4_4_28_code_with_its_package_accepted`
- **Given** a fake PM whose first task list has a task whose Python files
  are only packaging
- **When** the PM plans the tasks
- **Then** the list is rejected with a message about behaviour, the
  corrective retry returns a valid list and no packaging-only task reaches
  the state; a task with code and its `__init__.py` is accepted

#### AC-4.4-29 — A code task is never rejected for its words

- **Origin:** C2.1, ours (DEC-290, which supersedes DEC-289; found by the
  T7 walkthrough and the independent review)
- **Verify:** unit — `tests/test_pm_agent.py::test_ac_4_4_29_code_task_never_rejected_for_its_words`
  [comment endpoints, an annotation store, "Check ...", "Test-drive ...",
  a data `.txt`, an example `.md`, a module under `src/docs/`, a
  `requirements.txt`]; llm — the C4.7 runs of R1 plan no documentation or
  review task
- **Given** a fake PM whose task list has code tasks whose titles, criteria
  or files mention comments, annotations, checks, tests or documentation
  formats
- **When** the PM plans the tasks
- **Then** the list is accepted on the first call

#### AC-4.4-31 — A documentation task is retried

- **Origin:** C2.1, ours (DEC-290; found by the R1 live API run)
- **Verify:** unit — `tests/test_pm_agent.py::test_ac_4_4_31_documentation_task_retried`
  [`README.md`, `docs/usage.md`, `CHANGELOG.md`, `LICENSE`, a criterion on
  the README, docstrings, type hints, a usage example]; llm — the C4.7 API
  run of R1 plans no documentation task
- **Given** a fake PM whose task list has a task that writes a
  documentation file or whose title or criteria are about a README,
  docstrings, type hints or a usage example
- **When** the PM plans the tasks
- **Then** it makes one corrective call whose message says the task is
  documentation, and keeps the corrected list

#### AC-4.4-32 — The QA's preamble may hold constants, never the task's code

- **Origin:** C3.1, C5.2, ours (DEC-292; found by the R1 live API run)
- **Verify:** unit — `tests/test_qa_agent.py::test_ac_4_4_32_preamble_constants_accepted`
  [a path from `os`, a dict, an annotated list] and
  `test_ac_4_4_32_preamble_running_code_rejected` [an instance of the task's
  class, annotated or inside another call, a bare call, a `print`, a loop]
- **Given** a fake QA draft whose preamble adds a statement
- **When** the QA writes the tests
- **Then** an assignment whose value names nothing from the task's modules
  is accepted on the first call; any other statement is rejected with a
  message that says to create it inside each test or a helper function

#### AC-4.4-30 — The final report says when the run is not traced

- **Origin:** C4.9, C4.1 (DEC-288; found by the T7 walkthrough)
- **Verify:** unit — `tests/test_final_report.py::test_ac_4_4_30_report_says_tracing_off`
  and `test_ac_4_4_30_run_files_know_tracing` [tracing false, no key,
  tracing on]
- **Given** a run with `LANGSMITH_TRACING` not `true` or no
  `LANGSMITH_API_KEY`
- **When** the final report is printed
- **Then** it says `LangSmith: off (<reason>)` and never `trace <run_id>`; a
  traced run still prints `LangSmith: trace <run_id>`

### Docker (DEC-275, DEC-276, DEC-282, DEC-283, DEC-287)

#### AC-4.4-23 — The Dockerfile meets the rubric

- **Origin:** C4.8, C4.6
- **Verify:** unit — `tests/test_docker_files.py::test_ac_4_4_23_dockerfile`
- **Given** `Dockerfile` and `.dockerignore`
- **When** they are parsed
- **Then** the base is `python:3.11-slim`, `requirements.txt` is installed,
  there is an `ENTRYPOINT`, the entrypoint prepares the mounted folders and
  runs the agent as the non-root `app` user (DEC-287; checked live with
  `id -u` in AC-4.4-25), and `.dockerignore` excludes `.env`, `.llm_cache`,
  `.chroma`, both workspaces, `docs/run_logs` and `docs/cost_reports`

#### AC-4.4-24 — The compose file meets the rubric

- **Origin:** C4.8
- **Verify:** unit — `tests/test_docker_files.py::test_ac_4_4_24_compose`
- **Given** `docker-compose.yml`
- **When** it is parsed
- **Then** it has `agent` and `chroma` services; `chroma` has a health
  check; `agent` depends on `chroma` with `condition: service_healthy`, has
  `env_file: .env`, `CHROMA_HOST=chroma`, a health check, and mounts the
  cost reports, run logs, both workspaces and the cache

#### AC-4.4-25 — A clean `docker compose up` runs the BST task end to end

- **Origin:** C4.8
- **Verify:** manual — from a clean clone with only `.env` added: `docker
  compose build --no-cache && docker compose up`
- **Then** the log shows Chroma healthy before the agent starts, the agent's
  final `RESULT` line, and the cost report and run log appear on the host;
  the log is kept in `docs/evidence/c4_8/`

#### AC-4.4-26 — The image holds no secret

- **Origin:** C4.6, C4.8
- **Verify:** manual — list the image's files and environment
- **Then** there is no `.env`, no API key value and no cache or run record in
  the image; the record is kept in `docs/evidence/c4_8/`

### Documentation (DEC-278)

#### AC-4.4-27 — The README covers C4.9 and agrees with the deployed system

- **Origin:** C4.9
- **Verify:** manual — review, then an assessor walkthrough from a clean
  clone kept in `docs/evidence/c4_9/walkthrough.md`
- **Then** the README has: the current architecture and its diagram; setup
  and configuration, local and Docker; the callable interface (`main.py`
  arguments and exit codes, `run()`, the variables); a usage guide; how to
  run the tests (mocked, `--run-llm`, `--evidence-dir`); where traces and
  cost reports are; how to tell success from an unresolved-issue exit; and
  a "Design decisions (Module 4)" list. Every step of the walkthrough works
  as written.

## Tasks

Each task covers at least one AC, is reviewable in ~15 minutes and ends in one commit.
Task status: todo | map | in progress | review | done

### T1 — Evidence by criterion, handouts out of git · done

- **Covers:** AC-4.4-1, AC-4.4-2, AC-4.4-3
- **Map** (approved 2026-12-09):
  - Files: `docs/evidence/lab_*/` moved to `docs/evidence/c<x>_<y>/`;
    `docs/evidence/README.md` (new, absorbs `lab_3_3/README.md`);
    `tests/test_docs.py` (new); paths in `README.md`, the specs,
    `docs/decisions.md` and `CLAUDE.md`; `.gitignore` (modified)
  - `docs/labs/` removed from the index (`git rm --cached`), kept on disk
- **Run it yourself:** `pytest -q tests/test_docs.py`; `git ls-files docs/labs`
- **Review notes:** the README path check skips placeholders (`<...>`, `*`,
  `…`) and the folders runs create (`docs/run_logs`, `docs/cost_reports`).
  The old specs still name their lab handout as a source: history, not a
  link to follow.

### T2 — Memory and tools tests · done

- **Covers:** AC-4.4-4..AC-4.4-12
- **Note:** a test that fails shows a bug of an earlier module; the fix goes
  in this task with its own `DEC-` if it changes a decision.
- **Map** (approved 2026-12-09):
  - Files: `tests/test_memory_behaviour.py`, `tests/test_tools_behaviour.py`
    (new); AC-4.4-4 and AC-4.4-5 reworded to the current Coder; DEC-029
    marked superseded by DEC-069
- **Run it yourself:** `pytest -q tests/test_memory_behaviour.py tests/test_tools_behaviour.py`
- **Review notes:** no bug found. Each safety test was checked against a
  mutant (the confinement, the environment allowlist and the group kill
  removed): each one fails. Without the group kill the call never returns,
  since the child holds the pipes open, so AC-4.4-12 has a 15 s pytest
  timeout to turn a regression into a failure.

### T3 — Coder limits and result tests · done

- **Covers:** AC-4.4-13..AC-4.4-16
- **Map** (approved 2026-12-09):
  - Files: `tests/test_coder_limits.py` (new); no production change
  - "10 calls" counts the loop calls; the planning call is extra
    (DEC-070). The model has three replies scripted past the limit, left
    unused, so the run stops at the limit and not at the end of the script.
  - AC-4.4-15 runs the whole Coder and checks the workspace is unchanged
    (a script that would leave `ran.txt` never runs); AC-4.4-16 calls
    `result_from_messages` on invented messages, with the file on disk.
- **Run it yourself:** `pytest -q tests/test_coder_limits.py`
- **Review notes:** no bug found. The model reads the rebuilt OpenAI-format
  messages (DEC-077), which carry no `status`, so AC-4.4-15 checks the error
  text the model reads and the step marked `rejected`. With the call limit
  raised to 11, AC-4.4-14 fails; AC-4.4-13 still stops at 10, since
  `require_tool_call` stops nudging at the tenth call (DEC-079): two guards
  on the same limit. With this LangChain version the order of the call-limit
  middleware does not change either test.

### T4 — Pinned dependencies · done

- **Covers:** AC-4.4-17
- **Map** (approved 2026-12-09):
  - Files: `requirements.txt` (modified, `==` and `-c constraints.txt`);
    `constraints.txt` (new, `uv pip freeze` of the WSL venv, Python 3.11 on
    Linux like the image); `tests/test_requirements.py` (new); `README.md`
    (modified, one paragraph in Setup)
  - The test compares every installed package with its pin; a constraint
    whose package is not installed (another platform) is skipped.
- **Run it yourself:** `pytest -q tests/test_requirements.py`;
  `uv pip install --dry-run -r requirements.txt` → "Would make no changes"
- **Review notes:** a clean resolve against PyPI
  (`uv pip compile requirements.txt --python-version 3.11`) gives the same
  126 pins without conflicts. The freeze can hold a package installed by
  hand that the code imports without declaring it; this test cannot see
  that, the clean Docker build of T6 does.

### T5 — End-to-end fixtures and tests · done

- **Covers:** AC-4.4-18..AC-4.4-22
- **Map** (approved 2026-12-09):
  - Files: `tests/e2e_fixtures.py`, `tests/test_e2e_fixtures.py`,
    `tests/test_e2e.py` (new); `tests/conftest.py` (`--evidence-dir` and the
    `evidence_dir` fixture); `docs/evidence/c4_7/` (new) and its rows in
    `docs/evidence/README.md`; `README.md` (the command and two rows of the
    test table)
  - The fixtures read any reasonable design (DEC-285); AC-4.4-18 reworded
    to match. Every run writes to `tmp_path` with the response cache off;
    only `--evidence-dir` copies to the repo, with local paths replaced.
- **Run it yourself:** `pytest -q tests/test_e2e_fixtures.py`;
  `pytest --run-llm tests/test_e2e.py --evidence-dir docs/evidence/c4_7`
- **Review notes:** the live runs found two bugs of our fixture, each now
  with its own case: a generated module not registered in `sys.modules`
  broke its `@dataclass`, and a private helper (`_collect_in_order`) was
  taken for the traversal. Both BST runs had ended `success`. A third BST
  run ended `partially_completed`: the PM made a task of only
  `__init__.py`, which the QA could not test (IMP-036); fixed in T5b. The
  evidence kept is the run after T5b. Live runs in all: linked list and
  API once each, BST four times, about 0.59 USD.

### T5b — PM tasks with behaviour · done

- **Covers:** AC-4.4-28
- **Map** (approved 2026-12-09):
  - Files: `agents/pm_agent.py` (task prompt rule, `SCAFFOLDING_FILES`,
    `_is_scaffolding_file`, the validator); `tests/test_pm_agent.py`;
    DEC-286; IMP-036 done; IMP-038 new (the QA importing earlier tasks'
    modules, not done)
- **Run it yourself:** `pytest -q tests/test_pm_agent.py -k 4_4_28`;
  `pytest --run-llm tests/test_e2e.py -k bst`
- **Review notes:** the BST run after the change ends `success` with two
  tasks of behaviour, and passes the fixture. The linked-list and API
  evidence ran before T5b; the change only rejects packaging-only tasks,
  which neither run had.

### T6 — Docker · done

- **Covers:** AC-4.4-23..AC-4.4-26
- **Needs:** Docker Desktop with WSL2 integration on the user's machine.
- **Map** (approved 2026-12-09):
  - Files: `Dockerfile`, `docker-compose.yml` (rewritten from the
    placeholders); `docker-entrypoint.sh`, `.dockerignore`,
    `tests/test_docker_files.py` (new); DEC-287; `docs/evidence/c4_8/` (new)
    and its section in `docs/evidence/README.md`; `README.md` (Docker
    section, repository layout)
- **Run it yourself:** `pytest -q tests/test_docker_files.py`; from a clean
  clone with `.env`: `docker compose build --no-cache && docker compose up
  --abort-on-container-exit --exit-code-from agent`
- **Review notes:** the first clean run ended `partially_completed`: every
  task failed with `Permission denied: '/root/.cache'`, because `setpriv`
  keeps root's `HOME` and the embedding model is cached under the `app`
  user's. The entrypoint now sets `HOME=/home/app` (DEC-287, checked by
  AC-4.4-23). The second run, rebuilt without cache from the same clean
  clone, ended `success` (23 calls, 0.064 USD) and its code passes the BST
  fixture. Chroma is `chromadb/chroma:1.5.9`, which has `bash` but no
  `curl`, so its health check reads the heartbeat through bash's
  `/dev/tcp`.

### T7 — README pass and assessor walkthrough · done

- **Covers:** AC-4.4-27
- **Map** (approved 2026-12-10):
  - Files: `README.md` (state of Module 4, quick start, interface
    reference, two Module 4 diagrams, layout, test table, live evidence,
    "Design decisions (Module 4)"); `docs/evidence/c4_9/walkthrough.md`
    (new) and its section in `docs/evidence/README.md`
  - The walkthrough is done by an agent that knows only the README, on a
    clean clone, local and Docker, with two real runs.
- **Run it yourself:** the README's Setup, Tests, Running the team and
  Docker sections on a clean clone
- **Review notes:** both paths ended `RESULT: success` and the suite passed.
  The walkthrough found 11 points: 8 fixed in the README, 1 needs nothing,
  2 fixed in code in T7b.

### T7b — Findings of the walkthrough in code · done

- **Covers:** AC-4.4-29, AC-4.4-30
- **Map** (approved 2026-12-10):
  - Files: `orchestration/state.py` (`RunFiles.tracing_off`, the report's
    LangSmith line), `orchestration/telemetry.py` (`run_files`);
    `agents/pm_agent.py` (task prompt rule, `TaskDraft._is_code_task`,
    `_is_documentation_file`); `tests/test_final_report.py`,
    `tests/test_pm_agent.py`; DEC-288, DEC-289
- **Run it yourself:** `pytest -q tests/test_pm_agent.py tests/test_final_report.py -k "4_4_29 or 4_4_30"`;
  `python main.py "<BST requirement>"` → `LangSmith: off (...)` with
  tracing off
- **Review notes:** the live BST run after the change ended `success` (19
  calls, 0.054 USD) with no documentation or review task, and its report
  says `LangSmith: off (LANGSMITH_TRACING is not true)`. Its third task,
  "Support direct import of the tree API", has behavioural criteria but
  added no code (the Coder finished it without a main file): a task with
  nothing new to write passes all three checks.

### R1 — Findings of the independent review · done

- **Covers:** AC-4.4-29, AC-4.4-31, AC-4.4-23, AC-4.4-24, AC-4.4-28,
  AC-4.4-20, AC-4.4-21
- **Map** (approved 2026-12-10):
  - Files: `agents/pm_agent.py` (task prompt, `TaskDraft._is_code_task`,
    `_is_documentation_file`); `docker-entrypoint.sh`, `.dockerignore`;
    `tests/test_pm_agent.py`, `tests/test_docker_files.py`; `README.md`;
    DEC-290, DEC-291; the C4.7 linked-list and API evidence run again
  - The word validator of DEC-289 is replaced by the prompt rule plus a
    narrow documentation check (the user's decision after the live API run
    with only the prompt planned a README task).
- **Run it yourself:** `pytest -q tests/test_pm_agent.py tests/test_docker_files.py`;
  `pytest --run-llm tests/test_e2e.py -k "linked_list or api" --evidence-dir docs/evidence/c4_7`
- **Review notes:**
  - Live Docker check on a clean clone, no LLM: a host folder owned by UID
    1001 keeps its owner, a folder Docker creates goes to `app` (1000), the
    agent runs as UID 1000, and `.env.local` stays out of the image while
    `.env.example` is in.
  - Linked list again: `success`, 56 calls, 0.204 USD, `FIXTURE OK`.
  - API with only the prompt rule: `partially_completed`. task_3 wrote
    `README.md` and its QA test checked the run instructions, which the
    requirement never asked for; task_1 failed because the QA could not
    write a valid draft in two attempts (an assignment in the preamble),
    unrelated to R1. Hence AC-4.4-31.
  - API with the narrow check: `success`, 32 calls, 0.082 USD, every task
    approved at review 1, no documentation file; the PM made one
    corrective call. `FIXTURE OK` in process and against the real server.

### R2 — QA preamble constants and final evidence · done

- **Covers:** AC-4.4-32; AC-4.4-19, AC-4.4-25, AC-4.4-27 run again on the
  final code
- **Map** (approved 2026-12-10):
  - Files: `agents/qa_agent.py` (`TESTS_SYSTEM_PROMPT`, the preamble check
    of `PytestDraft._check`, `_is_constant`); `tests/test_qa_agent.py`;
    `README.md`; DEC-292
  - Then the BST E2E and a clean `docker compose up` with LangSmith on, so
    the C4.1, C4.7 and C4.8 evidence comes from the final code.
- **Run it yourself:** `pytest -q tests/test_qa_agent.py -k 4_4_32`
- **Review notes:**
  - BST E2E on the final code: `success`, 20 calls, 0.051 USD, three tasks
    each approved at review 1, `FIXTURE OK`.
  - Clean clone with the R2 changes, `docker compose build --no-cache` and
    `up` with `LANGSMITH_TRACING=true`: Chroma `Healthy` before the agent
    starts, `success` (14 calls, 0.037 USD), the agent as `uid=1000(app)`,
    no secret in the image or the logs, `FIXTURE OK`.
  - The run's trace read back from LangSmith: one root whose id is the
    `run_id`, spans for PM, Coder and QA with the four fields, tokens equal
    to the cost report's. It went to the `default` project because the
    local `.env` has no `LANGSMITH_PROJECT` (`.env.example` sets it).

### R3 — Findings of the external C5.1–C5.4 review · done

- **Covers:** AC-4.4-27 (documentation matches the system)
- **Review:** an independent assessor on a clean clone of 801de24, C5.1–C5.4
  only (2026-12-10): suite 582 passed, 11 skipped; C5.1, C5.2 and C5.3 Met,
  C5.4 Met at risk. Triage: 1 (the README said the self-evaluation improves
  only on High/Medium bugs; DEC-201 improves on any bug) fix; 2 (the graph
  diagram lacked Coder → QA and Coder → Coder) fix; 3 (linked-list and API
  evidence one commit before DEC-292) a note in the evidence index; 4
  (`OPENROUTER_BASE_URL` missing from `.env.example` and the settings table)
  fix; 5 (`CLAUDE.md` out of date) its state updated; 6 (README header says
  Module 4) fix; 7 (PM on the large model only in the Lab 4.1 run) discard,
  documented in DEC-270.
- **Files:** `README.md`, `.env.example`, `docs/evidence/README.md`,
  `CLAUDE.md`

## Independent review

- **Date:** 2026-12-10
- **Findings and triage:**
  1. DEC-289's word validator rejects legitimate code tasks (comments,
     annotations, "Check ...", data `.txt`, `src/docs/`) — major — fix (R1,
     DEC-290: prompt rule plus a narrow documentation check)
  2. The C4.7 linked-list and API evidence predates the current PM — major
     — fix (R1: both run again)
  3. The entrypoint takes existing host folders from a user with another
     UID — minor — fix (R1, DEC-291)
  4. `.dockerignore` lets `.env.*` variants into the image — minor — fix
     (R1: `.env*` except `.env.example`)
  5. AC-4.4-28's retry assertion is weak — minor — fix (R1: asserts the
     "only packaging" reason)
  6. The README's `--exit-code-from` wording is wrong for `run`/`up` —
     minor — fix (R1)
