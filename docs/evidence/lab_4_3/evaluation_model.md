# Lab 4.3 — the self-evaluation with the small model (AC-4.3-10)

2026-12-09. DEC-256 asked to measure the Coder's self-evaluation with a small
model before claiming C4.5. Every command ran with
`EVALUATION_MODEL=openai/gpt-5.4-mini` on the command line, which wins over
`.env` (`load_dotenv` does not override).

## Planted bug: AC-3.3-41, five times

```bash
for i in 1 2 3 4 5; do
  EVALUATION_MODEL=openai/gpt-5.4-mini pytest --run-llm -k 41 tests/test_reflection.py \
    -o log_cli=true --log-cli-level=INFO
done
```

`ac_3_3_41_mini.log` holds the five outputs. Every run passed: the critique
of v0 found the `reverse` bug as High (C2 and E6, and E11 in two runs), one
improvement pass ran, v1 was evaluated with no High or Medium and was sent.
No run logged "critique unavailable". The small model of DEC-200
(`gpt-4.1-mini`) failed about 1 call in 6.

## Linked-list demo

```bash
PM_MODEL=openai/gpt-5.4-mini EVALUATION_MODEL=openai/gpt-5.4-mini CACHE_TTL=0 \
  python main.py "Implement a Python module that contains a linked list class with insert, delete, search, and reverse methods. All methods must be covered by tests."
```

`PM_MODEL` is the small model because the OpenRouter organization's
guardrail blocks the larger ones (DEC-266). `CACHE_TTL=0` keeps the cache out
of the measurement.

Run `a9aab32f-19a4-4416-a442-5dc21630f172` (`demo_linked_list.log`,
`cost_report_demo_<run_id>.json`): `RESULT: success`, three tasks approved at
the first review, three self-evaluations valid, 20 LLM calls, 0.0601 USD.

Two earlier demos ended `partially_completed` for a reason outside the
evaluation: the small PM turned "All methods must be covered by tests" into a
task of its own (`test_linked_list.py`, then `tests/helpers.py`), which the
QA cannot test. Their self-evaluations were valid too. DEC-267 (AC-4.3-20)
fixed the PM before this run.

## Result

Both checks pass: `DEFAULT_EVALUATION_MODEL` is now `openai/gpt-5.4-mini`
(DEC-268), DEC-200's larger model is superseded and IMP-024 is done.
