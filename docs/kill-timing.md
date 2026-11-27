# Kill switch timing

Measured with `python scripts/measure_kill.py`: 18 stops, 3 kill paths × 2 situations × 3 trials.
Latency is from the moment the stop was registered (STOP file seen, or button pressed) to the `killed` event.

**Median 0.017 s, worst 0.051 s.** Every run ended as `killed`; no write was sent in any of them.

| Kill path | Pending when stopped | Outcome | Stop latency (s) | Writes sent |
|---|---|---|---|---|
| STOP file | model call | killed | 0.009 | 0 |
| STOP file | model call | killed | 0.002 | 0 |
| STOP file | model call | killed | 0.007 | 0 |
| STOP file | test run | killed | 0.024 | 0 |
| STOP file | test run | killed | 0.026 | 0 |
| STOP file | test run | killed | 0.023 | 0 |
| ci-medic stop | model call | killed | 0.006 | 0 |
| ci-medic stop | model call | killed | 0.015 | 0 |
| ci-medic stop | model call | killed | 0.015 | 0 |
| ci-medic stop | test run | killed | 0.023 | 0 |
| ci-medic stop | test run | killed | 0.018 | 0 |
| ci-medic stop | test run | killed | 0.018 | 0 |
| monitor button | model call | killed | 0.001 | 0 |
| monitor button | model call | killed | 0.002 | 0 |
| monitor button | model call | killed | 0.002 | 0 |
| monitor button | test run | killed | 0.051 | 0 |
| monitor button | test run | killed | 0.032 | 0 |
| monitor button | test run | killed | 0.032 | 0 |

The STOP file is polled every 50 ms, and the runner polls the kill flag every 50 ms while a test process or a model call is pending, so the expected worst case is about 0.1 s plus process teardown.
