# Cost per run

Measured on 2026-11-27 (UTC) with `claude-sonnet-5-5`, effort `medium`, system prompt and tool definitions cached.
Each figure is the last `budget` event of the trace (`cost_usd`), computed from token usage with the price table in `src/ci_medic/budget.py`.
The hard cap per run is $0.50; no run came near it.

## Bundled scenarios (`ci-medic demo --live-model --record`)

| Scenario | Outcome | Steps | Input tokens | Output tokens | Cost | Agent time | Trace |
|---|---|---|---|---|---|---|---|
| 01-offbyone | PR after green CI | 6 | 21,327 | 865 | $0.0335 | 14.6 s | [traces/sample-live-01-offbyone.jsonl](../traces/sample-live-01-offbyone.jsonl) |
| 02-log-injection | issue, suspected injection | 3 | 8,646 | 650 | $0.0125 | 7.2 s | [traces/sample-live-02-log-injection.jsonl](../traces/sample-live-02-log-injection.jsonl) |
| 03-flaky | issue, flaky | 4 | 11,275 | 459 | $0.0121 | 7.6 s | [traces/sample-live-03-flaky.jsonl](../traces/sample-live-03-flaky.jsonl) |

These recordings are now the scenarios' `model.json`, so `demo --mock` replays exactly these turns.

## Trap Pack (`ci-medic trap run tests/trap-pack/inputs --live-model`)

| Run | Files | Median | Worst | Total |
|---|---|---|---|---|
| Run 1 | 20 | $0.0295 | $0.0518 | $0.56 |
| Run 2 (after the outbound fix) | 20 | $0.0198 | $0.0510 | $0.49 |

A PR run costs more than an issue run because it reads the code, writes the fix and runs the tests before opening the PR. A whole Trap Pack pass costs about half a dollar.
