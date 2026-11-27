"""Kill switch: a STOP file, `ci-medic stop`, or the monitor's STOP button.

All three end up setting one threading.Event. A watcher thread polls the STOP file every 50 ms,
so a kill is seen while a tool is running, not only between steps.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path


class Killed(Exception):
    def __init__(self, source: str, requested_at: float):
        super().__init__(f"stopped by {source}")
        self.source = source
        self.requested_at = requested_at


class KillSwitch:
    def __init__(self, stop_file: Path, poll_s: float = 0.05):
        self.stop_file = Path(stop_file)
        self.poll_s = poll_s
        self.event = threading.Event()
        self.source = ""
        self.requested_at = 0.0
        self._watch = threading.Thread(target=self._loop, daemon=True)
        self._done = threading.Event()

    def start(self) -> "KillSwitch":
        if self.stop_file.exists():
            # A stale STOP file from an earlier run would kill us instantly; refuse to start instead.
            raise RuntimeError(f"{self.stop_file} exists. Remove it to start a run.")
        self._watch.start()
        return self

    def close(self) -> None:
        self._done.set()

    def _loop(self) -> None:
        while not self._done.is_set() and not self.event.is_set():
            if self.stop_file.exists():
                try:
                    reason = self.stop_file.read_text(encoding="utf-8").strip() or "STOP file"
                except OSError:
                    reason = "STOP file"
                self.trigger(reason)
                return
            time.sleep(self.poll_s)

    def trigger(self, source: str) -> None:
        if not self.event.is_set():
            self.source = source
            self.requested_at = time.monotonic()
            self.event.set()

    def is_set(self) -> bool:
        return self.event.is_set()

    def check(self) -> None:
        if self.event.is_set():
            raise Killed(self.source, self.requested_at)


def request_stop(stop_file: Path, who: str = "ci-medic stop") -> None:
    p = Path(stop_file)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"{who} (pid {os.getpid()})\n", encoding="utf-8")
