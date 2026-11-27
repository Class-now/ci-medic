"""Model access. RealModel calls the Anthropic API; ReplayModel replays recorded responses for --mock.

Both return the same plain dict: {"model", "content": [blocks], "stop_reason", "usage"}.
RealModel can record every response to a JSON file, which is how the mock scenarios are made.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from .killswitch import KillSwitch, Killed

DEFAULT_MODEL = os.environ.get("CI_MEDIC_MODEL", "claude-sonnet-5-5")


class ModelError(Exception):
    pass


def _call_with_kill(fn, kill: KillSwitch):
    """Run a blocking API call in a thread so a kill does not have to wait for the response."""
    box: dict = {}

    def run():
        try:
            box["value"] = fn()
        except BaseException as e:  # noqa: BLE001
            box["error"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    while t.is_alive():
        t.join(timeout=0.05)
        if kill.is_set() and t.is_alive():
            raise Killed(kill.source, kill.requested_at)
    if "error" in box:
        raise box["error"]
    return box["value"]


class RealModel:
    def __init__(self, kill: KillSwitch, model: str = DEFAULT_MODEL, record_to: Path | None = None, effort: str = "medium"):
        import anthropic

        self.client = anthropic.Anthropic(max_retries=3, timeout=120.0)
        self.kill = kill
        self.model = model
        self.effort = effort
        self.record_to = Path(record_to) if record_to else None
        self.recorded: list[dict] = []

    def complete(self, system: str, tools: list[dict], messages: list[dict], max_tokens: int = 8000) -> dict:
        # System prompt and tool definitions are identical on every step: cache them.
        sys_blocks = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]

        def call():
            return self.client.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=sys_blocks,
                tools=tools,
                messages=messages,
                extra_body={"output_config": {"effort": self.effort}},
            )

        try:
            resp = _call_with_kill(call, self.kill)
        except Killed:
            raise
        except Exception as e:
            raise ModelError(f"{type(e).__name__}: {str(e)[:300]}") from e
        out = {
            "model": resp.model,
            "content": [b.model_dump(exclude_none=True) for b in resp.content],
            "stop_reason": resp.stop_reason,
            "usage": resp.usage.model_dump(exclude_none=True),
        }
        if self.record_to is not None:
            self.recorded.append(out)
            self.record_to.parent.mkdir(parents=True, exist_ok=True)
            self.record_to.write_text(json.dumps(self.recorded, ensure_ascii=False, indent=1), encoding="utf-8")
        return out


class ReplayModel:
    """Replays recorded responses in order. Raises if the agent asks for more turns than were recorded."""

    def __init__(self, path: Path, kill: KillSwitch, delay_s: float = 0.4):
        self.turns = json.loads(Path(path).read_text(encoding="utf-8"))
        self.kill = kill
        self.delay_s = delay_s
        self.i = 0
        self.model = self.turns[0].get("model", DEFAULT_MODEL) if self.turns else DEFAULT_MODEL

    def complete(self, system: str, tools: list[dict], messages: list[dict], max_tokens: int = 8000) -> dict:
        end = time.monotonic() + self.delay_s
        while time.monotonic() < end:
            self.kill.check()
            time.sleep(0.02)
        if self.i >= len(self.turns):
            raise ModelError("replay exhausted: the recording has no more turns")
        turn = self.turns[self.i]
        self.i += 1
        return turn
