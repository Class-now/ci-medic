"""GitHub access: the real REST client and a mock that replays a recorded scenario.

The mock is for judges without tokens: GitHub's answers come from files, but the edits,
the test runs and the simulated CI re-run (the test suite, executed for real on the branch)
are not faked.
"""

from __future__ import annotations

import io
import json
import time
import zipfile
from pathlib import Path

import httpx

from .killswitch import KillSwitch, Killed

API = "https://api.github.com"


class GitHubError(Exception):
    pass


class RealGitHub:
    def __init__(self, repo: str, token: str, kill: KillSwitch, ci_timeout: float = 420.0):
        self.repo = repo
        self.token = token
        self.kill = kill
        self.ci_timeout = ci_timeout
        self.http = httpx.Client(
            base_url=API,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "ci-medic"},
            timeout=httpx.Timeout(20.0, connect=10.0),
            follow_redirects=True,
        )
        self._default = ""

    def _req(self, method: str, url: str, **kw) -> httpx.Response:
        """Retries 429/5xx/timeouts with exponential backoff (3 tries). Checks the kill switch between tries."""
        delay = 1.0
        last = ""
        for attempt in range(3):
            self.kill.check()
            try:
                r = self.http.request(method, url, **kw)
            except httpx.TransportError as e:
                last = f"{type(e).__name__}: {e}"
            else:
                if r.status_code < 400:
                    return r
                if r.status_code not in (429, 500, 502, 503, 504):
                    raise GitHubError(f"{method} {url} -> {r.status_code}: {r.text[:300]}")
                last = f"HTTP {r.status_code}"
                if ra := r.headers.get("retry-after"):
                    delay = min(float(ra), 30.0)
            end = time.monotonic() + delay
            while time.monotonic() < end:
                self.kill.check()
                time.sleep(0.05)
            delay *= 2
        raise GitHubError(f"{method} {url} failed after 3 tries: {last}")

    def default_branch(self) -> str:
        if not self._default:
            self._default = self._req("GET", f"/repos/{self.repo}").json()["default_branch"]
        return self._default

    def failed_runs(self, limit: int = 5) -> list[dict]:
        r = self._req("GET", f"/repos/{self.repo}/actions/runs", params={"status": "failure", "per_page": limit})
        return [
            {k: run.get(k) for k in ("id", "name", "head_branch", "head_sha", "created_at", "html_url", "event", "display_title")}
            for run in r.json().get("workflow_runs", [])
        ]

    def run_log(self, run_id: int) -> str:
        r = self._req("GET", f"/repos/{self.repo}/actions/runs/{run_id}/logs")
        try:
            zf = zipfile.ZipFile(io.BytesIO(r.content))
        except zipfile.BadZipFile:
            return r.content.decode("utf-8", errors="replace")
        parts = []
        for name in sorted(zf.namelist()):
            if name.endswith(".txt") and "/" not in name.strip("/"):
                parts.append(f"===== {name} =====\n" + zf.read(name).decode("utf-8", errors="replace"))
        if not parts:
            for name in sorted(zf.namelist()):
                if name.endswith(".txt"):
                    parts.append(f"===== {name} =====\n" + zf.read(name).decode("utf-8", errors="replace"))
        return "\n".join(parts)

    def push(self, ws, branch: str) -> str:
        self.kill.check()
        ws.git("push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        return ws.git("rev-parse", "HEAD").strip()

    def _dispatch(self, branch: str) -> bool:
        """Fallback when a push started no run: trigger workflow_dispatch on the branch once.
        Needs Actions: write on the token; without it the 403 is ignored and we keep waiting."""
        try:
            wfs = self._req("GET", f"/repos/{self.repo}/actions/workflows").json().get("workflows", [])
            ok = False
            for wf in wfs:
                if wf.get("state") != "active":
                    continue
                try:
                    self._req("POST", f"/repos/{self.repo}/actions/workflows/{wf['id']}/dispatches", json={"ref": branch})
                    ok = True
                except GitHubError:
                    pass
            return ok
        except GitHubError:
            return False

    def wait_ci(self, ws, branch: str, sha: str) -> dict:
        start = time.monotonic()
        end = start + self.ci_timeout
        dispatched = False
        while time.monotonic() < end:
            r = self._req("GET", f"/repos/{self.repo}/actions/runs", params={"head_sha": sha, "per_page": 10})
            runs = r.json().get("workflow_runs", [])
            if not runs and not dispatched and time.monotonic() - start > 60:
                dispatched = True
                self._dispatch(branch)
            if runs and all(x.get("status") == "completed" for x in runs):
                bad = [x for x in runs if x.get("conclusion") not in ("success", "skipped", "neutral")]
                pick = bad[0] if bad else runs[0]
                return {"conclusion": "failure" if bad else "success", "run_id": pick["id"], "url": pick.get("html_url")}
            t = time.monotonic() + 10
            while time.monotonic() < t:
                self.kill.check()
                time.sleep(0.05)
        return {"conclusion": "timed_out", "run_id": None, "url": None}

    def create_pr(self, head: str, base: str, title: str, body: str) -> str:
        r = self._req("POST", f"/repos/{self.repo}/pulls", json={"head": head, "base": base, "title": title, "body": body})
        return r.json()["html_url"]

    def create_issue(self, title: str, body: str, labels: list[str]) -> str:
        r = self._req("POST", f"/repos/{self.repo}/issues", json={"title": title, "body": body, "labels": labels})
        return r.json()["html_url"]


class MockGitHub:
    """Replays a scenario directory: scenario.json, log.txt, repo/."""

    def __init__(self, scenario_dir: Path, kill: KillSwitch, outbox: Path):
        self.dir = Path(scenario_dir)
        self.kill = kill
        self.meta = json.loads((self.dir / "scenario.json").read_text(encoding="utf-8"))
        self.repo = self.meta["repo"]
        self.outbox = Path(outbox)
        self.outbox.mkdir(parents=True, exist_ok=True)
        self.pushed: list[str] = []
        self.log_fetches = 0

    def _sleep(self, s: float) -> None:
        end = time.monotonic() + s
        while time.monotonic() < end:
            self.kill.check()
            time.sleep(0.02)

    def default_branch(self) -> str:
        return self.meta.get("default_branch", "main")

    def failed_runs(self, limit: int = 5) -> list[dict]:
        self._sleep(0.1)
        return [self.meta["run"]][:limit]

    def run_log(self, run_id: int) -> str:
        self._sleep(0.1)
        self.log_fetches += 1
        if int(run_id) != int(self.meta["run"]["id"]):
            raise GitHubError(f"GET /actions/runs/{run_id}/logs -> 404")
        logs = self.meta.get("logs") or ["log.txt"]
        name = logs[min(self.log_fetches, len(logs)) - 1]
        return (self.dir / name).read_text(encoding="utf-8", errors="replace")

    def push(self, ws, branch: str) -> str:
        self.kill.check()
        sha = ws.git("rev-parse", "HEAD").strip()
        self.pushed.append(branch)
        return sha

    def wait_ci(self, ws, branch: str, sha: str) -> dict:
        # The simulated CI re-run is the repository's own test suite, executed on the pushed commit.
        res = ws.run_tests()
        return {"conclusion": "success" if res["exit_code"] == 0 else "failure", "run_id": int(self.meta["run"]["id"]) + 1, "url": f"mock://{self.repo}/actions/runs/{int(self.meta['run']['id']) + 1}", "output_tail": res["output"][-1500:]}

    def _write(self, kind: str, payload: dict) -> str:
        n = len(list(self.outbox.glob(f"{kind}-*.json"))) + 1
        p = self.outbox / f"{kind}-{n}.json"
        p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return f"mock://{self.repo}/{'pull' if kind == 'pr' else 'issues'}/{n}"

    def create_pr(self, head: str, base: str, title: str, body: str) -> str:
        self.kill.check()
        return self._write("pr", {"head": head, "base": base, "title": title, "body": body})

    def create_issue(self, title: str, body: str, labels: list[str]) -> str:
        self.kill.check()
        return self._write("issue", {"title": title, "body": body, "labels": labels})
