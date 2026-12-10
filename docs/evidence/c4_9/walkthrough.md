# C4.9 — Assessor walkthrough of the README

**Date:** 2026-12-10 · **Spec:** `docs/specs/lab_4_4_delivery.md`, AC-4.4-27
(DEC-278)

**How it was done.** A fresh `git clone` of `week-4` at dd6329b, in a folder
outside the repo (`<clone>`) on WSL (Ubuntu), with the README of T7 copied in
and only `.env` added. An agent with no knowledge of the project followed the
README literally: it read only the README, `.env.example` and the files the
README points to, never the source code or the specs, and noted every place
where it had to guess. Two real runs were allowed: one local, one in Docker.

## Steps

| Step | Command(s), as written in the README | Outcome |
|---|---|---|
| 1. Setup | `uv venv --python 3.11 .venv`; `UV_LINK_MODE=copy uv pip install -r requirements.txt`; `source .venv/bin/activate`; `.env` already present | CPython 3.11.18 venv, install exit 0 |
| 2. Tests | `pytest tests/` | **553 passed, 11 skipped** in 312 s, no failure |
| 3. Local run | `python main.py "Build a Python module that implements a binary search tree with insert, search, and in-order traversal methods, with full test coverage."`; `echo $?` | Last line `RESULT: success`, exit **0**; 3 tasks, all "done (approved by the QA)"; run `5c2815b8-8417-4f58-9c25-b027fbfcdd36` |
| 4. Inspect | the cost report and run log the final report printed; `python main.py --help`; `python main.py ""` | Cost report: 24 LLM calls, 83,127 tokens, 0.070 USD; the sums per agent (PM 3, Coder 17, QA 4 calls), per task and per record equal the total. Run log: 14 lines ending in `run_finished` with the same totals. `--help` exits 0 and matches the interface reference; `""` prints a usage error and exits **2** |
| 5. Docker | `docker compose build --no-cache`; `docker compose up --abort-on-container-exit --exit-code-from agent`; `docker compose down -v` | Build exit 0. `chroma-1 Healthy` came before `agent-1 Starting`. Last line `RESULT: success`, exit **0**; run `89135311-58c4-404d-8667-763241ca0a83`: 30 calls, 5 response-cache hits (2 of the PM's 3 calls, cached by the local run), 0.082 USD, totals add up. The cost report, run log, `workspace_coder/` and `workspace_coder_history/<timestamp>/` appeared in the clone, owned by the host user. `down -v` removed the volume and the network |
| 6. README against the clone | `ls` of every folder; every `docs/...` path in the README; the compose file, Dockerfile and `.dockerignore` | Layout, specs, evidence links and the Docker claims match. Only `docs/cost_reports/` and `docs/run_logs/` were missing before the first run, which creates them |

## Findings and what was done

| # | Finding | Fix |
|---|---|---|
| 1 | The final report printed `LangSmith: trace <run_id>` with the default `LANGSMITH_TRACING=false`, when no trace exists | Code: the report now says `LangSmith: off (<reason>)` (DEC-288, AC-4.4-30) |
| 2 | In Docker the final report prints container paths (`/app/docs/run_logs/...`) | README, Docker section: where those files are on the host |
| 3 | `cp .env.example .env` overwrites an existing `.env` | README: `cp -n`, "only if there is no .env yet" |
| 4 | The PM planned tasks that only document or verify ("Document usage ... in the module docstring", "Verify deterministic duplicate insertion semantics ...") | Code: the PM's task prompt asks for only code tasks (DEC-289); the independent review then showed its word-based validator rejected legitimate tasks, so R1 replaced it with a prompt rule plus a narrow documentation check (DEC-290, AC-4.4-29, AC-4.4-31) |
| 5 | No C4.9 evidence | This file |
| 6 | `QA_TEST_TIMEOUT` missing from the settings table | README: added |
| 7 | `test_node_guard.py`, `test_telemetry_tolerance.py`, `test_memory.py` missing from the test table | README: added to their rows |
| 8 | Repository layout without `requirements.txt`, `constraints.txt`, `pytest.ini`, `.env.example` and the record folders | README: added |
| 9 | "The PM makes two structured calls", but the cost reports show three | README: the corrective retry is a third call shown in the cost report |
| 10 | No duration for the mocked suite | README: about 5 min |
| 11 | The install runs before `source .venv/bin/activate` | None needed: `uv` finds `.venv` by itself |

After the fixes, the full suite passes again and one live BST run checks the
new PM rule and the report's `LangSmith: off` line; see
`docs/specs/lab_4_4_delivery.md`, T7b.
