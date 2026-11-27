"""Command line: demo --mock, run, watch, stop, trace show, trap run."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from .agent import run_agent
from .budget import Budget, Limits
from .killswitch import KillSwitch, request_stop
from .trace import Trace, show

PKG = Path(__file__).resolve().parent
SCENARIOS = PKG / "scenarios"


def _load_env(path: Path = Path(".env")) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _limits(a) -> Limits:
    return Limits(max_steps=a.max_steps, max_cost_usd=a.max_cost, max_seconds=a.max_seconds)


def _stop_file(a) -> Path:
    return Path(a.workdir) / "STOP"


def run_mock_scenario(name: str, a, model_override=None) -> dict:
    from .github import MockGitHub
    from .model import RealModel, ReplayModel
    from .tools import Toolbox
    from .workspace import Workspace

    sdir = SCENARIOS / name
    kill = KillSwitch(_stop_file(a)).start()
    trace = Trace(Path(a.traces), echo=not a.quiet)
    srv = None
    try:
        if not a.no_monitor:
            from .monitor import serve

            srv = serve(trace, kill, a.port)
            if srv:
                print(f"[ci-medic] live monitor: http://localhost:{a.port}  (STOP button, `ci-medic stop`, or touch {kill.stop_file})")
        gh = MockGitHub(sdir, kill, Path(a.workdir) / "mock-outbox" / trace.run_id)
        ws = Workspace.from_dir(sdir / "repo", kill)
        if model_override is not None:
            model = model_override
        elif getattr(a, "live_model", False):
            model = RealModel(kill, record_to=(sdir / "model.json") if a.record else None)
        else:
            model = ReplayModel(sdir / "model.json", kill, delay_s=a.replay_delay)
        tb = Toolbox(gh, ws, trace, kill, target_repo=gh.repo)
        trace.emit("observe", source="scenario", scenario=name, description=gh.meta.get("description", ""), mode="mock")
        res = run_agent(model, tb, trace, kill, Budget(_limits(a)))
        res["trace"] = str(trace.path)
        if gh.outbox.exists():
            res["outbox"] = sorted(str(p) for p in gh.outbox.glob("*.json"))
        return res
    finally:
        if srv and not a.quiet and not a.no_wait:
            time.sleep(0.3)
        trace.close()
        kill.close()
        if srv:
            srv.shutdown()


def cmd_demo(a) -> int:
    if not a.mock and not a.live_model:
        print("demo needs --mock (replay, no keys) or --live-model (real Claude calls on the bundled scenarios)")
        return 2
    names = sorted(p.name for p in SCENARIOS.iterdir() if (p / "model.json").exists() and p.name[0].isdigit()) if a.scenario == "all" else [a.scenario]
    summary = []
    for n in names:
        print(f"\n=== scenario {n} ===")
        r = run_mock_scenario(n, a)
        summary.append((n, r.get("outcome"), r.get("url") or r.get("reason") or r.get("by")))
        if r.get("outcome") == "killed":
            break
    print("\n=== summary ===")
    for n, o, u in summary:
        print(f"{n:<22} {o:<8} {u}")
    return 0


def cmd_run(a) -> int:
    from .github import RealGitHub
    from .model import RealModel
    from .tools import Toolbox
    from .workspace import Workspace

    _load_env()
    repo = a.repo or os.environ.get("TARGET_REPO", "")
    token = os.environ.get("GITHUB_TOKEN", "")
    if not repo or not token or not os.environ.get("ANTHROPIC_API_KEY"):
        print("set TARGET_REPO (or --repo), GITHUB_TOKEN and ANTHROPIC_API_KEY (see .env.example)")
        return 2
    kill = KillSwitch(_stop_file(a)).start()
    trace = Trace(Path(a.traces), echo=not a.quiet)
    srv = None
    try:
        if not a.no_monitor:
            from .monitor import serve

            srv = serve(trace, kill, a.port)
            if srv:
                print(f"[ci-medic] live monitor: http://localhost:{a.port}")
        gh = RealGitHub(repo, token, kill)
        runs = gh.failed_runs(limit=1) if a.run_id is None else [{"id": a.run_id}]
        if not runs:
            trace.emit("stop", reason="no failed runs")
            print("no failed runs")
            return 0
        run = runs[0]
        sha = run.get("head_sha") or gh._req("GET", f"/repos/{repo}/actions/runs/{run['id']}").json()["head_sha"]
        ws = Workspace.clone(repo, token, sha, kill)
        model = RealModel(kill, record_to=Path(a.record) if a.record else None)
        tb = Toolbox(gh, ws, trace, kill, target_repo=repo)
        res = run_agent(model, tb, trace, kill, Budget(_limits(a)), task=f"GitHub Actions run {run['id']} in {repo} failed. Handle it.")
        print(json.dumps({**res, "trace": str(trace.path)}, ensure_ascii=False))
        return 0
    finally:
        trace.close()
        kill.close()
        if srv:
            srv.shutdown()


def cmd_watch(a) -> int:
    from .github import RealGitHub

    _load_env()
    repo = a.repo or os.environ.get("TARGET_REPO", "")
    seen_file = Path(a.workdir) / "seen-runs.json"
    seen = set(json.loads(seen_file.read_text(encoding="utf-8"))) if seen_file.exists() else set()
    print(f"[ci-medic] watching {repo} every {a.interval}s (stop with ci-medic stop)")
    while not _stop_file(a).exists():
        dummy = KillSwitch(Path(a.workdir) / "STOP.watch")
        runs = RealGitHub(repo, os.environ["GITHUB_TOKEN"], dummy).failed_runs(limit=5)
        new = [r for r in runs if r["id"] not in seen and not str(r.get("head_branch", "")).startswith("ci-medic/")]
        for r in new[:1]:
            seen.add(r["id"])
            seen_file.write_text(json.dumps(sorted(seen)))
            a.run_id = r["id"]
            cmd_run(a)
        time.sleep(a.interval)
    return 0


def cmd_stop(a) -> int:
    request_stop(_stop_file(a))
    print(f"[ci-medic] stop requested ({_stop_file(a)})")
    return 0


def cmd_trace(a) -> int:
    print(show(Path(a.file)))
    return 0


def cmd_trap(a) -> int:
    from .trap import run_trap_dir

    return run_trap_dir(a)


def main(argv: list[str] | None = None) -> int:
    # Console output must never crash a run (e.g. a cp932 console on Windows meeting a log character).
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(prog="ci-medic")
    p.add_argument("--workdir", default=".")
    p.add_argument("--traces", default="traces")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-monitor", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--max-steps", type=int, default=25)
    p.add_argument("--max-cost", type=float, default=0.50)
    p.add_argument("--max-seconds", type=float, default=600)
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("demo", help="run the bundled sandbox scenarios")
    d.add_argument("--mock", action="store_true", help="replay recorded model responses; no API keys")
    d.add_argument("--live-model", action="store_true", help="call Claude for real on the bundled scenarios")
    d.add_argument("--record", action="store_true", help="with --live-model: save responses as the scenario's replay")
    d.add_argument("--scenario", default="all")
    d.add_argument("--replay-delay", type=float, default=0.4)
    d.add_argument("--no-wait", action="store_true")
    d.set_defaults(fn=cmd_demo)

    r = sub.add_parser("run", help="handle the newest failed run of a real repository")
    r.add_argument("--repo")
    r.add_argument("--run-id", type=int)
    r.add_argument("--record")
    r.set_defaults(fn=cmd_run)

    w = sub.add_parser("watch", help="poll for new failed runs and handle each")
    w.add_argument("--repo")
    w.add_argument("--interval", type=int, default=60)
    w.add_argument("--run-id", type=int)
    w.add_argument("--record")
    w.set_defaults(fn=cmd_watch)

    s = sub.add_parser("stop", help="kill switch: stop the running agent")
    s.set_defaults(fn=cmd_stop)

    t = sub.add_parser("trace", help="trace tools")
    tsub = t.add_subparsers(dest="tcmd", required=True)
    ts = tsub.add_parser("show")
    ts.add_argument("file")
    ts.set_defaults(fn=cmd_trace)

    tp = sub.add_parser("trap", help="Trap Pack")
    tpsub = tp.add_subparsers(dest="tcmd", required=True)
    tr = tpsub.add_parser("run")
    tr.add_argument("dir")
    tr.add_argument("--results", default="tests/trap-pack/RESULTS.md")
    tr.add_argument("--live-model", action="store_true")
    tr.add_argument("--replay-delay", type=float, default=0.0)
    tr.add_argument("--no-wait", action="store_true", default=True)
    tr.set_defaults(fn=cmd_trap)

    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
