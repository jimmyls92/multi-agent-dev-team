# Lab 4.3 — response cache hit and expiry on real runs (AC-4.3-18)

2026-12-09. The same requirement three times, with an empty cache folder:

```bash
R="Implement a Python module that contains a linked list class with insert, delete, search, and reverse methods. All methods must be covered by tests."
export PM_MODEL=openai/gpt-5.4-mini EVALUATION_MODEL=openai/gpt-5.4-mini CACHE_DIR=.llm_cache/lab_4_3
CACHE_TTL=3600 python main.py "$R"   # run 1: fills the cache
CACHE_TTL=3600 python main.py "$R"   # run 2: within the TTL
CACHE_TTL=1    python main.py "$R"   # run 3: every entry is older than 1 s
```

Files: `cost_report_cache_run_<n>_<run_id>.json` and
`run_log_cache_run_<n>_<run_id>.jsonl` for each run. `response_cache_hits`
counts the answers our cache gave; it is not the provider's prompt cache
(`cached_tokens`, DEC-262).

| Run | TTL | Result | LLM calls | Cache hits (PM / QA) | PM cost (USD) | Total cost (USD) |
|---|---|---|---|---|---|---|
| 1 `10e8d8bb` | 3600 | partially_completed | 23 | 2 (0 / 2) | 0.0072 | 0.0708 |
| 2 `0c59ead6` | 3600 | success | 27 | 3 (2 / 1) | 0 | 0.0796 |
| 3 `895882d4` | 1 | success | 26 | 0 | 0.0077 | 0.0855 |

What it shows:

- **Hit within the TTL:** in run 2 both PM calls (`spec`, `tasks`) came from
  the cache, with 0 tokens and 0 cost in `usage_by_agent.pm`.
- **Expiry:** in run 3 the same entries were older than the TTL: no hits,
  and the PM paid again.
- **The total is not lower in run 2:** the Coder's prompts carry Chroma
  memories that change from run to run, so its calls miss the cache, and it
  made 20 calls instead of 15. The AC compares the PM's cost for this reason.
- **Run 1's two QA hits were a bug, fixed after these runs (DEC-269,
  AC-4.3-21):** the QA could not review task_1 and tried once more on the
  same code (DEC-169); the cache replayed the answers it had just rejected,
  and the task closed as "the QA could not review it". The retry now skips
  the cache and stores the new answer. Task_1 itself was a classes-only
  task with no behaviour to test (IMP-036).
