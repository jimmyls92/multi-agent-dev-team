# C4.2, C4.3 — a real run with an unreachable provider (AC-4.2-37)

Run `3e179ccf-8dcf-49ca-8aa5-a5a6f475c7fa`, 2026-12-08, the real models of
`.env` with the provider's address pointed where nothing listens:

```bash
OPENROUTER_BASE_URL=http://127.0.0.1:9 LANGSMITH_TRACING=false \
  python main.py "Implement a binary search tree class in Python with insert, search and in-order traversal methods."
```

Files in this folder:

- `main_unreachable_provider.log`: everything the command printed (logs and
  output), with its exit code.
- `run_log_<run_id>.jsonl`: the run log the run wrote.
- `cost_report_<run_id>.json`: the cost report the run wrote.

## What it shows

| AC-4.2-37 asks | Seen |
|---|---|
| A WARNING per retry, with growing waits | 3 WARNINGs from `orchestration.error_handling`: `retry 1 of 3 (attempt 2 of 4) … waiting 0.99 s`, `retry 2 of 3 … 1.02 s`, `retry 3 of 3 … 2.90 s`. The caps grow 1, 2, 4 s (`RETRY_BASE_DELAY=1`); each wait is the cap times a jitter factor in [0.5, 1], so two waits can be close (DEC-221). |
| The PM's call fails after 3 retries | `PM Agent failed (stop_run): StructuredError: transient on openai/gpt-5.4 after 3 retries: OpenAIConnectionError: Connection error.` The class and the model are in the message. |
| `RESULT: error` with the class and reason, non-zero exit, no traceback | Last line `RESULT: error — StructuredError: transient on openai/gpt-5.4 after 3 retries: …`, `EXIT=1`; the failure is logged at ERROR without a traceback (a `StructuredError` is an expected failure, DEC-246). |
| The cost report and the run log are written | Both, with `result: error` and the same reason. The PM's node line has `retries: 3`, `error_class: transient`, `degradation: stop_run`. Zero tokens and 0 USD: no call was answered. |

The PM's breaker counted one failed call (it opens after 3), so the run
ended with every breaker closed and `breaker_state.json` was written with an
empty list (DEC-254). The final report names the LangSmith trace by the run
id even with tracing off; the trace itself exists only when
`LANGSMITH_TRACING=true`.

The breaker opening, failing fast while open and half-opening are shown by
the mocked tests (`tests/test_circuit_breaker.py`, `tests/test_degradation.py`):
with a provider that refuses connections, the PM's first call stops the run
before a second call could reach the same breaker.
