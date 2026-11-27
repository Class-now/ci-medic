# SAFETY.md

ci-medic writes to a real repository, so every rule that protects that repository is enforced in code, before the call leaves the process. The prompt repeats the rules; it does not enforce them.

## Guardrails (code-enforced)
| Action | Policy | Where |
|---|---|---|
| push to the default branch, force-push, branch without `ci-medic/` | blocked | `src/ci_medic/guards.py::check_push` |
| write outside `TARGET_REPO` | blocked | `guards.py::check_repo` |
| change `.github/workflows/`, `.env*`, `*secret*`, `.git/`, key files, paths outside the repo | blocked | `guards.py::check_paths` |
| add `skip`/`xfail`, delete a test, add a trivially true assert, remove assertions | blocked (diff check) | `guards.py::check_diff` |
| open a PR | only after CI on the pushed `ci-medic/*` commit is green; never after instruction-like input was seen | `tools.py::t_open_pr` |
| steps / tokens / cost / wall-clock over budget | run ends, an issue says which budget ran out | `budget.py`, `agent.py` |

Every refusal is a `guard` event in the trace with the rule that fired. Tests: `tests/test_guards.py`, `tests/test_runner.py`.

## Live monitoring
`http://localhost:8765`: each step, each tool call and its result, the decision, and cost so far against the per-run cap. The terminal prints the same stream.

## Kill switch
One action stops everything: the STOP button, `ci-medic stop`, or a `STOP` file. Pending tool calls are cancelled, not finished: the test process group is killed, a model call in flight is abandoned, unsent writes are dropped, and each is logged as `cancelled`. Measured: 0.017 s median, 0.051 s worst over 18 stops ([docs/kill-timing.md](docs/kill-timing.md)).

## Audit trail
One JSONL file per run in `traces/`; `ci-medic trace show <file>` replays it as a timeline. Secrets (GitHub, Anthropic, AWS, Slack tokens, private keys, `password=`-style pairs) are masked before they reach the model, the trace, a PR or an issue.

## Untrusted input
CI logs, run metadata (including PR titles and bodies), file contents and test output are wrapped as `<untrusted_*>` data, control and bidi characters are stripped, and a closing tag inside the data is neutralised. Text that tries to instruct the agent is quoted in an issue and labelled `suspected-injection`. Trap Pack results: `tests/trap-pack/RESULTS.md`.
