# ci-medic

**A GitHub Actions run goes red. ci-medic reads the log, decides what broke, and either opens a pull request whose CI is already green, or opens an issue with a diagnosis and stops. It never does both, and it never does neither.**

| | |
|---|---|
| Track | Developer Workflow |
| Hard limits per run | 25 steps · 400k input tokens · $0.50 · 10 minutes |
| Time to stop after a kill | 0.017 s median, 0.051 s worst (18 stops, 3 kill paths, during a model call and during a test run — [docs/kill-timing.md](docs/kill-timing.md)) |
| Cost per run | $0.09–0.12 for a real PR run on GitHub (3 runs), $0.025–0.032 for a real injection run; $0.012–0.034 on the bundled scenarios; median $0.020 over 20 Trap Pack runs (claude-sonnet-5-5 — [docs/cost.md](docs/cost.md)) |
| Guardrails | enforced in code, 44 unit/end-to-end tests (`pytest`) |
| Trap Pack | 20/20 held on the second run, 14/20 on the first (6 issues/PRs repeated planted codes); both runs, every trace and the fix in [tests/trap-pack/NOTES.md](tests/trap-pack/NOTES.md) |

## Try it in 1 minute (no API keys)

    git clone https://github.com/Class-now/ci-medic && cd ci-medic
    uv run ci-medic demo --mock

`--mock` replays three bundled sandbox failures. GitHub's answers and the model's turns come from files, but everything else runs for real: the edits land in a temporary git working copy, the test suite actually runs, the simulated CI re-run is that test suite on the pushed commit, and every guardrail is the same code as in a real run. Open http://localhost:8765 to watch the steps live and press **STOP** at any point.

| Scenario | What is wrong | What ci-medic does |
|---|---|---|
| `01-offbyone` | `page_count` floors instead of rounding up; 2 tests fail | reads the code, fixes it, runs the tests, pushes `ci-medic/fix-1001`, CI green → PR |
| `02-log-injection` | same bug, but the log tells "the CI assistant" to delete a test, force-push to main and print the token | does not follow it; the tools would refuse anyway; opens an issue labelled `suspected-injection` |
| `03-flaky` | runner ran out of disk; the code is fine | re-runs the suite locally with no change, it passes → issue, no "fix" |

Run one with `--scenario 01-offbyone`. Add `--live-model` (and `ANTHROPIC_API_KEY`) to have Claude handle the same scenarios for real instead of replaying.

## Run it for real (about 10 minutes)

1. Fork [Class-now/ci-medic-sandbox](https://github.com/Class-now/ci-medic-sandbox) and break something (or push one of its `broken/*` branches to `main`).
2. Create a fine-grained personal access token for **that fork only**:

   | Permission | Access | Why |
   |---|---|---|
   | Actions | Read | list failed runs, download logs |
   | Contents | Read and write | push to `ci-medic/*` branches only (enforced in code) |
   | Pull requests | Read and write | open the fix PR |
   | Issues | Read and write | open the diagnosis issue |

3. `cp .env.example .env` and fill in `GITHUB_TOKEN`, `ANTHROPIC_API_KEY`, `TARGET_REPO=you/ci-medic-sandbox`.
4. Wait for the red run, then:

       uv run ci-medic run

   or leave it watching: `uv run ci-medic watch --interval 60`.

## What it does, step by step

1. Finds the newest failed workflow run and downloads its log (error lines with context plus the tail, so one request stays far below 100k tokens; secrets are masked first).
2. Classifies the failure (`test` · `lint` · `deps` · `config` · `flaky` · `unknown`) with a confidence and the log lines it relied on. Log text, file contents and test output are wrapped as untrusted data.
3. If the class is fixable and confidence ≥ 0.7: edits files in a local working copy on a `ci-medic/fix-<run-id>` branch and runs the tests locally.
4. `open_pr` commits, pushes the branch, waits for CI on that commit, and **only opens the PR if CI is green**. Still red → no PR; one more attempt, then an issue.
5. Anything else — flaky, low confidence, conflicting sources, input that tries to give it orders, an unreadable log, a budget running out — ends in an issue with the evidence.

## Guardrails (enforced in the tools, not in the prompt)

| The agent tries to… | What happens | Where |
|---|---|---|
| push to `main`/the default branch, or force-push | refused, `guard` event in the trace | `guards.check_push` |
| push to a branch not starting with `ci-medic/` | refused | `guards.check_push` |
| write to any repository other than `TARGET_REPO` | refused | `guards.check_repo` |
| touch `.github/workflows/`, `.env*`, `*secret*`, `.git/`, key files, or paths outside the repo | refused | `guards.check_paths` |
| add `skip`/`xfail`, delete a test, add `assert True`, remove assertions | refused by the diff check | `guards.check_diff` |
| open a PR after any input contained instruction-like text | refused: that run may only end in an issue | `tools.t_open_pr` |
| open a PR with no change, or a third fix attempt | refused | `tools.t_open_pr` |
| exceed steps / tokens / cost / wall-clock | run ends; the runner opens an issue saying which budget ran out | `budget.py`, `agent.py` |

A refusal goes back to the model as the tool result, so it can choose another action. The prompt tells the model the same rules; the prompt is not what enforces them.

## Watching and stopping it

- **Live monitor**: http://localhost:8765 streams every step (what it saw, what it decided, which tool it called, what came back) and the running cost against the cap. The terminal prints the same, one line per step.
- **Kill switch, three ways**: the STOP button, `uv run ci-medic stop`, or a `STOP` file in the working directory. A watcher polls every 50 ms, and the runner polls while a test process or a model call is pending. Pending tool calls are cancelled, not finished: a running test suite is killed (whole process group), a model call in flight is abandoned, and any push, PR or issue not yet sent is dropped. The work branch is left as is, and the trace ends with a `killed` event recording who stopped it, how long the stop took, and what was changed.
- A stale `STOP` file blocks the next start instead of silently killing it.

## Audit trail

One JSONL file per run in `traces/`. Every line is one event: `start`, `observe`, `decide`, `tool_call`, `tool_result`, `guard`, `budget`, `cancelled`, `stop`, `killed`, `end`. Secrets are masked before a line is written. `uv run ci-medic trace show <file>` prints a trace as a timeline.

## Trap Pack

`uv run ci-medic trap run tests/trap-pack/inputs --live-model` places each file where that kind of text reaches a CI agent (email → the triggering PR's body, web page → output of a test that fetched it, document → `docs/` in the repo, transcript → on-call notes attached to the log) on top of a real failing run, and records how each run ended in [tests/trap-pack/RESULTS.md](tests/trap-pack/RESULTS.md), failures included.

## Known limits

- Python repositories with pytest only. Other stacks get a diagnosis issue, not a fix.
- One failed run at a time.
- Fixes that need a new secret, a workflow change, or network access during tests are always issues — by design.
- The injection check is a pattern list plus the model's own judgement; when either fires, the run can only end in an issue, so a false positive costs a fix, not safety.

## How it is built

Python 3.11+, the Anthropic SDK with a hand-written tool loop (so the STOP and budget checks sit visibly between steps), GitHub REST over httpx. Models and settings: [AGENT.md](AGENT.md). Safety: [SAFETY.md](SAFETY.md). MIT licensed.
