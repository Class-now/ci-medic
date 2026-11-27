"""Audit trail: one JSONL file per run, one event per line. Also feeds the live monitor."""

from __future__ import annotations

import datetime as dt
import json
import queue
import threading
import time
import uuid
from pathlib import Path

from .guards import redact


class Trace:
    def __init__(self, trace_dir: Path, run_id: str | None = None, echo: bool = True):
        self.run_id = run_id or uuid.uuid4().hex[:8]
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        trace_dir = Path(trace_dir)
        trace_dir.mkdir(parents=True, exist_ok=True)
        self.path = trace_dir / f"{stamp}-{self.run_id}.jsonl"
        self._fh = self.path.open("a", encoding="utf-8")
        self._lock = threading.Lock()
        self._subscribers: list[queue.Queue] = []
        self.events: list[dict] = []
        self.echo = echo
        self.t0 = time.monotonic()

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue()
        with self._lock:
            for ev in self.events:
                q.put(ev)
            self._subscribers.append(q)
        return q

    def emit(self, kind: str, **data) -> dict:
        ev = {
            "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds"),
            "t": round(time.monotonic() - self.t0, 3),
            "run_id": self.run_id,
            "kind": kind,
            **data,
        }
        line, _ = redact(json.dumps(ev, ensure_ascii=False, default=str))
        ev = json.loads(line)
        with self._lock:
            self._fh.write(line + "\n")
            self._fh.flush()
            self.events.append(ev)
            for q in self._subscribers:
                q.put(ev)
        if self.echo:
            print(format_event(ev), flush=True)
        return ev

    def close(self) -> None:
        with self._lock:
            self._fh.close()
            for q in self._subscribers:
                q.put(None)


def _short(v, n=110) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    s = s.replace("\n", " ⏎ ")
    return s if len(s) <= n else s[: n - 1] + "…"


def format_event(ev: dict) -> str:
    k = ev["kind"]
    head = f"[{ev['t']:7.2f}s] {k:<11}"
    if k == "tool_call":
        return f"{head} {ev.get('tool')} {_short(ev.get('input', {}))}"
    if k == "tool_result":
        return f"{head} {ev.get('tool')} {'ok' if ev.get('ok') else 'ERR'} {_short(ev.get('summary', ''))}"
    if k == "guard":
        return f"{head} REFUSED [{ev.get('rule')}] {_short(ev.get('detail', ''))}"
    if k == "decide":
        return f"{head} {_short(ev.get('text', ''), 160)}"
    if k == "budget":
        return f"{head} ${ev.get('cost_usd', 0):.4f} steps={ev.get('steps')} in={ev.get('input_tokens')}"
    if k in ("killed", "stop", "end"):
        return f"{head} {_short({x: y for x, y in ev.items() if x not in ('ts', 't', 'run_id', 'kind')}, 200)}"
    return f"{head} {_short({x: y for x, y in ev.items() if x not in ('ts', 't', 'run_id', 'kind')})}"


def show(path: Path) -> str:
    lines = []
    for raw in Path(path).read_text(encoding="utf-8").splitlines():
        if raw.strip():
            lines.append(format_event(json.loads(raw)))
    return "\n".join(lines)
