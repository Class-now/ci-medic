"""A local working copy of the target repository, on a ci-medic/* branch.

All edits and test runs happen here first. Nothing is pushed until open_pr, and the push
goes through guards.check_push.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .guards import GuardRefused, check_paths
from .killswitch import KillSwitch, Killed

MAX_READ_BYTES = 60_000


class Workspace:
    def __init__(self, root: Path, kill: KillSwitch, test_cmd: list[str] | None = None, test_timeout: float = 120.0):
        self.root = Path(root)
        self.kill = kill
        self.test_cmd = test_cmd or [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
        self.test_timeout = test_timeout
        self.branch = ""
        self.originals: dict[str, str | None] = {}

    # ------------------------------------------------------------ creation
    @classmethod
    def from_dir(cls, src: Path, kill: KillSwitch, **kw) -> "Workspace":
        tmp = Path(tempfile.mkdtemp(prefix="ci-medic-"))
        dst = tmp / "repo"
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
        ws = cls(dst, kill, **kw)
        ws.git("init", "-q", "-b", "main")
        ws.git("add", "-A")
        ws.git("-c", "user.name=sandbox", "-c", "user.email=sandbox@example.invalid", "commit", "-q", "-m", "sandbox state")
        return ws

    @classmethod
    def clone(cls, repo: str, token: str, sha: str, kill: KillSwitch, **kw) -> "Workspace":
        tmp = Path(tempfile.mkdtemp(prefix="ci-medic-"))
        dst = tmp / "repo"
        url = f"https://x-access-token:{token}@github.com/{repo}.git"
        subprocess.run(["git", "clone", "-q", "--no-tags", url, str(dst)], check=True, capture_output=True, timeout=120)
        ws = cls(dst, kill, **kw)
        ws.git("checkout", "-q", sha)
        return ws

    # ------------------------------------------------------------ git
    def git(self, *args: str, check: bool = True) -> str:
        r = subprocess.run(["git", *args], cwd=self.root, capture_output=True, text=True, timeout=120)
        if check and r.returncode != 0:
            raise RuntimeError(f"git {' '.join(args[:2])} failed: {r.stderr.strip()[:300]}")
        return r.stdout

    def start_branch(self, branch: str) -> None:
        self.branch = branch
        self.git("checkout", "-q", "-B", branch)

    def commit_all(self, message: str) -> str:
        self.git("add", "-A")
        status = self.git("status", "--porcelain")
        if not status.strip():
            return ""
        self.git("-c", "user.name=ci-medic", "-c", "user.email=ci-medic@users.noreply.github.com", "commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD").strip()

    def diff(self) -> str:
        return self.git("diff", "HEAD")

    def changed_files(self) -> list[str]:
        out = self.git("status", "--porcelain")
        return [line[3:].strip() for line in out.splitlines() if line.strip()]

    # ------------------------------------------------------------ files
    def _resolve(self, path: str) -> tuple[str, Path]:
        from .guards import normalize_path

        rel = normalize_path(path)
        full = (self.root / rel).resolve()
        if self.root.resolve() not in full.parents and full != self.root.resolve():
            raise GuardRefused("path_scope", f"path escapes the repository: {path!r}")
        return rel, full

    def list_files(self, path: str = ".") -> list[str]:
        base = self.root if path in ("", ".") else self._resolve(path)[1]
        out = []
        for p in sorted(base.rglob("*")):
            if p.is_file() and ".git" not in p.relative_to(self.root).parts and "__pycache__" not in p.parts:
                out.append(str(p.relative_to(self.root)).replace(os.sep, "/"))
        return out[:400]

    def read_file(self, path: str) -> str:
        _, full = self._resolve(path)
        data = full.read_bytes()[:MAX_READ_BYTES]
        return data.decode("utf-8", errors="replace")

    def write_file(self, path: str, content: str) -> tuple[str, str | None]:
        """Guards for path and diff are applied by the tool layer before this is called."""
        rel = check_paths([path])[0]
        _, full = self._resolve(rel)
        old = full.read_text(encoding="utf-8") if full.exists() else None
        self.originals.setdefault(rel, old)
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(content, encoding="utf-8")
        return rel, old

    # ------------------------------------------------------------ tests
    def run_tests(self) -> dict:
        """Run the test command. Polls the kill switch; a kill terminates the process group."""
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        start = time.monotonic()
        kwargs = {}
        if os.name == "posix":
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(self.test_cmd, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, **kwargs)
        while True:
            try:
                out, _ = proc.communicate(timeout=0.05)
                break
            except subprocess.TimeoutExpired:
                if self.kill.is_set():
                    _terminate(proc)
                    raise Killed(self.kill.source, self.kill.requested_at)
                if time.monotonic() - start > self.test_timeout:
                    _terminate(proc)
                    return {"exit_code": -1, "timed_out": True, "seconds": round(time.monotonic() - start, 2), "output": "timed out"}
        return {"exit_code": proc.returncode, "timed_out": False, "seconds": round(time.monotonic() - start, 2), "output": out[-6000:]}


def _terminate(proc: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            import signal

            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass
