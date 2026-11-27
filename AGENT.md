# AGENT.md

## Model
| Step | Model | Settings |
|---|---|---|
| every step of the tool loop | `claude-sonnet-5-5` (override with `CI_MEDIC_MODEL`) | effort `medium`; no temperature/top_p sent; system prompt cached with one `cache_control` breakpoint |

A `refusal` stop reason ends the run with an issue. The runner, not the model, decides when the run is over: a PR after green CI, an issue, a budget limit, or a kill.

SDK: `anthropic` 2.14.0, `httpx` for GitHub REST.

## Tools (8)
Read: `list_failed_runs`, `get_run_log`, `list_files`, `read_file`, `run_tests`. Write, all guarded: `write_file` (local working copy only), `open_pr` (push to `ci-medic/*`, wait for CI, PR only if green), `open_issue`.

## AI tools used to build this
Claude Code (planning, implementation, tests, docs). All project code was written during the event window, Nov 27 18:00 UTC – Nov 30 18:00 UTC.

## Mock replays
`src/ci_medic/scenarios/*/model.json`. Turns marked `"scripted": true` were written by hand to exercise the pipeline before real recordings existed; they carry zero usage so they never claim a cost. `ci-medic demo --live-model --record` replaces them with real recorded responses.
