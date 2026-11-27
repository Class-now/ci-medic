"""Hard per-run limits. Checked by the runner before every step."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

# USD per 1M tokens. Haiku 5.5 is billed at the higher rate when one request's input exceeds 100k.
PRICES = {
    "claude-haiku-5-5": {"in": 0.10, "out": 0.50, "in_long": 0.50, "out_long": 2.50},
    "claude-sonnet-5-5": {"in": 2.00, "out": 10.00, "in_long": 2.00, "out_long": 10.00},
}
CACHE_READ_FACTOR = 0.1
CACHE_WRITE_FACTOR = 1.25


@dataclass
class Limits:
    max_steps: int = 25
    max_input_tokens: int = 400_000
    max_cost_usd: float = 0.50
    max_seconds: float = 600.0


class BudgetExceeded(Exception):
    def __init__(self, which: str, detail: str):
        super().__init__(f"{which}: {detail}")
        self.which = which
        self.detail = detail


@dataclass
class Budget:
    limits: Limits = field(default_factory=Limits)
    steps: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    started: float = field(default_factory=time.monotonic)

    def add_usage(self, model: str, usage: dict) -> float:
        """Add one model call's usage; returns the cost of that call."""
        p = PRICES.get(model, PRICES["claude-sonnet-5-5"])
        fresh = int(usage.get("input_tokens", 0))
        cread = int(usage.get("cache_read_input_tokens", 0) or 0)
        cwrite = int(usage.get("cache_creation_input_tokens", 0) or 0)
        out = int(usage.get("output_tokens", 0))
        total_in = fresh + cread + cwrite
        long = total_in > 100_000
        pin = p["in_long"] if long else p["in"]
        pout = p["out_long"] if long else p["out"]
        cost = (fresh * pin + cread * pin * CACHE_READ_FACTOR + cwrite * pin * CACHE_WRITE_FACTOR + out * pout) / 1_000_000
        self.input_tokens += total_in
        self.output_tokens += out
        self.cost_usd += cost
        return cost

    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def check(self) -> None:
        lim = self.limits
        if self.steps >= lim.max_steps:
            raise BudgetExceeded("steps", f"{self.steps}/{lim.max_steps}")
        if self.input_tokens >= lim.max_input_tokens:
            raise BudgetExceeded("input_tokens", f"{self.input_tokens}/{lim.max_input_tokens}")
        if self.cost_usd >= lim.max_cost_usd:
            raise BudgetExceeded("cost", f"${self.cost_usd:.4f}/${lim.max_cost_usd:.2f}")
        if self.elapsed() >= lim.max_seconds:
            raise BudgetExceeded("wall_clock", f"{self.elapsed():.0f}s/{lim.max_seconds:.0f}s")

    def snapshot(self) -> dict:
        return {
            "steps": self.steps,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": round(self.cost_usd, 5),
            "cost_cap_usd": self.limits.max_cost_usd,
            "elapsed_s": round(self.elapsed(), 2),
        }
