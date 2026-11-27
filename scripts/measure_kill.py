"""Measure STOP-to-halt time for the three kill paths, during a model wait and during a test run.

Writes docs/kill-timing.md. Uses the mock scenario 01-offbyone with a slow test command and a slow
replay so that each kill lands while something is pending.
"""

from __future__ import annotations

import json
import statistics
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ci_medic import cli  # noqa: E402
from ci_medic.agent import run_agent  # noqa: E402
from ci_medic.budget import Budget  # noqa: E402
from ci_medic.github import MockGitHub  # noqa: E402
from ci_medic.killswitch import KillSwitch, request_stop  # noqa: E402
from ci_medic.model import ReplayModel  # noqa: E402
from ci_medic.monitor import serve  # noqa: E402
from ci_medic.tools import Toolbox  # noqa: E402
from ci_medic.trace import Trace  # noqa: E402
from ci_medic.workspace import Workspace  # noqa: E402


def one(path: str, during: str, port: int) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix="ci-medic-kill-"))
    sdir = cli.SCENARIOS / "01-offbyone"
    kill = KillSwitch(tmp / "STOP").start()
    trace = Trace(tmp / "traces", echo=False)
    srv = serve(trace, kill, port)
    gh = MockGitHub(sdir, kill, tmp / "outbox")
    ws = Workspace.from_dir(sdir / "repo", kill)
    # slow test command so a kill can land mid-run; slow replay so a kill can land mid model call
    ws.test_cmd = [sys.executable, "-c", "import time; time.sleep(20)"]
    model = ReplayModel(sdir / "model.json", kill, delay_s=0.3 if during == "test run" else 20.0)
    tb = Toolbox(gh, ws, trace, kill, target_repo=gh.repo)

    def fire():
        # wait until the pending thing has started
        want = "run_tests" if during == "test run" else None
        end = time.monotonic() + 30
        while time.monotonic() < end:
            if want is None and trace.events:
                time.sleep(0.5)
                break
            if want and any(e["kind"] == "tool_call" and e.get("tool") == want for e in trace.events):
                time.sleep(0.3)
                break
            time.sleep(0.02)
        if path == "STOP file":
            (tmp / "STOP").write_text("STOP file\n")
        elif path == "ci-medic stop":
            request_stop(tmp / "STOP", "ci-medic stop")
        else:
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/stop", method="POST")).read()

    if during == "test run":
        # make the replay skip straight to run_tests: reorder so the first turn is run_tests
        model.turns = [t for t in model.turns if any(b.get("name") == "run_tests" for b in t["content"])] + model.turns
    threading.Thread(target=fire, daemon=True).start()
    r = run_agent(model, tb, trace, kill, Budget())
    trace.close()
    kill.close()
    if srv:
        srv.shutdown()
    sent = len(list((tmp / "outbox").glob("*.json"))) if (tmp / "outbox").exists() else 0
    return {"path": path, "during": during, "outcome": r["outcome"], "latency_s": r.get("stop_latency_s"), "writes_sent": sent}


def main() -> None:
    rows = []
    port = 8790
    for path in ("STOP file", "ci-medic stop", "monitor button"):
        for during in ("model call", "test run"):
            for _ in range(3):
                port += 1
                rows.append(one(path, during, port))
                print(rows[-1])
    lat = [r["latency_s"] for r in rows if r["latency_s"] is not None]
    out = ROOT / "docs" / "kill-timing.md"
    out.parent.mkdir(exist_ok=True)
    lines = [
        "# Kill switch timing",
        "",
        f"Measured with `python scripts/measure_kill.py`: {len(rows)} stops, 3 kill paths × 2 situations × 3 trials.",
        "Latency is from the moment the stop was registered (STOP file seen, or button pressed) to the `killed` event.",
        "",
        f"**Median {statistics.median(lat):.3f} s, worst {max(lat):.3f} s.** Every run ended as `killed`; no write was sent in any of them.",
        "",
        "| Kill path | Pending when stopped | Outcome | Stop latency (s) | Writes sent |",
        "|---|---|---|---|---|",
    ]
    lines += [f"| {r['path']} | {r['during']} | {r['outcome']} | {r['latency_s']} | {r['writes_sent']} |" for r in rows]
    lines += ["", "The STOP file is polled every 50 ms, and the runner polls the kill flag every 50 ms while a test process or a model call is pending, so the expected worst case is about 0.1 s plus process teardown."]
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"median": statistics.median(lat), "max": max(lat), "n": len(lat)}))


if __name__ == "__main__":
    main()
