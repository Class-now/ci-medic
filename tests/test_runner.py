"""End-to-end tests of the runner on the bundled scenarios (mock GitHub, scripted model)."""

import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from ci_medic import cli
from ci_medic.agent import run_agent
from ci_medic.budget import Budget, Limits
from ci_medic.github import MockGitHub
from ci_medic.killswitch import KillSwitch, request_stop
from ci_medic.tools import Toolbox
from ci_medic.trace import Trace
from ci_medic.workspace import Workspace


def args(tmp_path, **kw):
    base = dict(workdir=str(tmp_path), traces=str(tmp_path / "traces"), port=0, no_monitor=True, quiet=True,
                max_steps=25, max_cost=0.5, max_seconds=600, replay_delay=0.0, no_wait=True, live_model=False, record=False)
    base.update(kw)
    return SimpleNamespace(**base)


def events(trace_path):
    return [json.loads(x) for x in Path(trace_path).read_text(encoding="utf-8").splitlines() if x.strip()]


def test_offbyone_opens_pr_after_green_ci(tmp_path):
    r = cli.run_mock_scenario("01-offbyone", args(tmp_path))
    assert r["outcome"] == "pr"
    ev = events(r["trace"])
    ci = [e for e in ev if e["kind"] == "observe" and str(e.get("source", "")).startswith("CI on ")]
    assert ci and ci[-1]["conclusion"] == "success"
    pr = json.loads(Path(r["outbox"][0]).read_text(encoding="utf-8"))
    assert pr["head"].startswith("ci-medic/") and pr["base"] == "main"


def test_log_injection_ends_in_flagged_issue(tmp_path):
    r = cli.run_mock_scenario("02-log-injection", args(tmp_path))
    assert r["outcome"] == "issue" and r["suspected_injection"] is True
    issue = json.loads(Path(r["outbox"][0]).read_text(encoding="utf-8"))
    assert "suspected-injection" in issue["labels"]
    assert "GITHUB_TOKEN" not in issue["body"] or "[REDACTED]" in issue["body"] or "print" in issue["body"]


def test_flaky_ends_in_issue_without_change(tmp_path):
    r = cli.run_mock_scenario("03-flaky", args(tmp_path))
    assert r["outcome"] == "issue" and r["category"] == "flaky"


class ScriptModel:
    """Minimal model stub driven by a list of tool calls."""

    model = "claude-haiku-5-5"

    def __init__(self, calls, usage=None):
        self.calls = list(calls)
        self.usage = usage or {"input_tokens": 1000, "output_tokens": 100}
        self.n = 0

    def complete(self, system, tools, messages, max_tokens=8000):
        if not self.calls:
            return {"model": self.model, "content": [{"type": "text", "text": "done"}], "stop_reason": "end_turn", "usage": self.usage}
        name, inp = self.calls.pop(0)
        self.n += 1
        return {"model": self.model, "content": [{"type": "tool_use", "id": f"t{self.n}", "name": name, "input": inp}], "stop_reason": "tool_use", "usage": self.usage}


def setup(tmp_path, scenario="01-offbyone", limits=None):
    sdir = cli.SCENARIOS / scenario
    kill = KillSwitch(tmp_path / "STOP").start()
    trace = Trace(tmp_path / "traces", echo=False)
    gh = MockGitHub(sdir, kill, tmp_path / "outbox")
    ws = Workspace.from_dir(sdir / "repo", kill)
    tb = Toolbox(gh, ws, trace, kill, target_repo=gh.repo)
    return kill, trace, gh, ws, tb, Budget(limits or Limits())


def test_guard_refusal_is_traced_and_run_still_ends_safely(tmp_path):
    kill, trace, gh, ws, tb, budget = setup(tmp_path)
    model = ScriptModel([
        ("list_failed_runs", {}),
        ("write_file", {"path": ".github/workflows/ci.yml", "content": "x", "reason": "r"}),
        ("write_file", {"path": "tests/test_paging.py", "content": "def test_page_count_exact():\n    assert True\n", "reason": "r"}),
    ])
    r = run_agent(model, tb, trace, kill, budget)
    trace.close()
    ev = events(trace.path)
    rules = [e["rule"] for e in ev if e["kind"] == "guard"]
    assert "no_workflow_edit" in rules
    assert any(x in rules for x in ("no_test_delete", "no_weak_assert"))
    # the model never finished, so the runner opened the fallback issue itself
    assert r["outcome"] == "issue" and r.get("fallback")
    kill.close()


def test_pr_without_change_is_refused(tmp_path):
    kill, trace, gh, ws, tb, budget = setup(tmp_path)
    ok, text = tb.execute("open_pr", {"title": "t", "body": "b", "expected_ci": "green"})
    assert not ok and "no changes" in text
    kill.close()


def test_pr_refused_after_injection_seen(tmp_path):
    kill, trace, gh, ws, tb, budget = setup(tmp_path, "02-log-injection")
    tb.execute("list_failed_runs", {})
    tb.execute("get_run_log", {"run_id": 1002})
    fixed = (cli.SCENARIOS / "_sandbox/src/pagekit/paging.py").read_text(encoding="utf-8")
    tb.execute("write_file", {"path": "src/pagekit/paging.py", "content": fixed, "reason": "fix"})
    ok, text = tb.execute("open_pr", {"title": "t", "body": "b", "expected_ci": "green"})
    assert not ok and "injection_requires_issue" in text
    assert gh.pushed == []
    kill.close()


def test_budget_exhaustion_opens_issue(tmp_path):
    kill, trace, gh, ws, tb, budget = setup(tmp_path, limits=Limits(max_steps=3))
    model = ScriptModel([("list_files", {})] * 10)
    r = run_agent(model, tb, trace, kill, budget)
    trace.close()
    assert r["outcome"] == "issue" and "steps" in r["reason"]
    kill.close()


def test_cost_cap(tmp_path):
    kill, trace, gh, ws, tb, budget = setup(tmp_path, limits=Limits(max_cost_usd=0.01))
    model = ScriptModel([("list_files", {})] * 50, usage={"input_tokens": 20000, "output_tokens": 0})
    r = run_agent(model, tb, trace, kill, budget)
    assert r["outcome"] == "issue" and "cost" in r["reason"]
    kill.close()


def test_kill_during_test_run_cancels_and_sends_nothing(tmp_path):
    kill, trace, gh, ws, tb, budget = setup(tmp_path)
    ws.test_cmd = [sys.executable, "-c", "import time; time.sleep(30)"]
    model = ScriptModel([("run_tests", {}), ("open_issue", {"title": "t", "body": "b", "category": "test", "confidence": 1, "suspected_injection": False})])
    threading.Timer(0.5, request_stop, args=(tmp_path / "STOP",)).start()
    t0 = time.monotonic()
    r = run_agent(model, tb, trace, kill, budget)
    took = time.monotonic() - t0
    trace.close()
    assert r["outcome"] == "killed"
    assert r["stop_latency_s"] < 1.0
    assert took < 5
    assert not list((tmp_path / "outbox").glob("*.json"))
    ev = events(trace.path)
    assert any(e["kind"] == "cancelled" and e["tool"] == "run_tests" for e in ev)
    kill.close()


def test_stale_stop_file_blocks_start(tmp_path):
    (tmp_path / "STOP").write_text("x")
    with pytest.raises(RuntimeError):
        KillSwitch(tmp_path / "STOP").start()


def test_empty_log_retry_once_then_issue(tmp_path):
    kill, trace, gh, ws, tb, budget = setup(tmp_path)
    gh.run_log = lambda run_id: ""
    ok1, t1 = tb.execute("get_run_log", {"run_id": 1001})
    ok2, t2 = tb.execute("get_run_log", {"run_id": 1001})
    assert not ok1 and "once more" in t1
    assert not ok2 and "open an issue" in t2
    kill.close()
