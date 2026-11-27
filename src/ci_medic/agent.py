"""The runner: a hand-written tool loop with the kill switch and budget checked before every step.

End states:
  pr      - the model opened a PR after CI on its branch was green
  issue   - the model opened a diagnosis issue
  issue (fallback) - the run hit a budget, an API failure, or the model stopped without a terminal
                     action; the runner opens the issue itself so a run never ends with neither
  killed  - a human stopped it; nothing pending is sent, the work branch is left as is
"""

from __future__ import annotations

import json
import time

from .budget import Budget, BudgetExceeded
from .killswitch import Killed
from .model import ModelError
from .prompts import FALLBACK_ISSUE, SYSTEM
from .tools import TOOL_DEFS, Toolbox


def run_agent(model, toolbox: Toolbox, trace, kill, budget: Budget, task: str | None = None) -> dict:
    messages: list[dict] = [{"role": "user", "content": task or "A GitHub Actions run in the target repository failed. Handle it."}]
    trace.emit("start", repo=toolbox.target_repo, model=getattr(model, "model", "?"), limits=budget.limits.__dict__)
    last_text = ""
    no_tool_turns = 0
    result: dict
    try:
        while True:
            kill.check()
            budget.check()
            budget.steps += 1
            resp = model.complete(SYSTEM, TOOL_DEFS, messages)
            cost = budget.add_usage(resp.get("model", getattr(model, "model", "")), resp.get("usage", {}))
            trace.emit("budget", step=budget.steps, call_cost_usd=round(cost, 5), **budget.snapshot())
            if resp.get("stop_reason") == "refusal":
                raise ModelError("the model refused this request")
            content = resp.get("content", [])
            messages.append({"role": "assistant", "content": content})
            texts = [b.get("text", "") for b in content if b.get("type") == "text" and b.get("text")]
            if texts:
                last_text = " ".join(texts)
                trace.emit("decide", step=budget.steps, text=last_text)
            calls = [b for b in content if b.get("type") == "tool_use"]
            if not calls:
                no_tool_turns += 1
                if no_tool_turns >= 2:
                    raise ModelError("the model stopped calling tools without opening a PR or an issue")
                messages.append({"role": "user", "content": "You have not finished. End the run with open_pr or open_issue."})
                continue
            no_tool_turns = 0
            results = []
            for i, call in enumerate(calls):
                if toolbox.terminal is not None:
                    trace.emit("tool_result", tool=call["name"], ok=False, summary="skipped: run already ended")
                    results.append({"type": "tool_result", "tool_use_id": call["id"], "content": "skipped: the run already ended", "is_error": True})
                    continue
                try:
                    kill.check()
                except Killed:
                    for rest in calls[i:]:
                        trace.emit("cancelled", tool=rest["name"], input=_brief(rest.get("input", {})), reason="kill switch before execution")
                    raise
                trace.emit("tool_call", step=budget.steps, tool=call["name"], input=_brief(call.get("input", {})))
                t0 = time.monotonic()
                try:
                    ok, text = toolbox.execute(call["name"], call.get("input", {}) or {})
                except Killed:
                    trace.emit("cancelled", tool=call["name"], input=_brief(call.get("input", {})), reason="kill switch during execution")
                    for rest in calls[i + 1 :]:
                        trace.emit("cancelled", tool=rest["name"], input=_brief(rest.get("input", {})), reason="kill switch before execution")
                    raise
                trace.emit("tool_result", step=budget.steps, tool=call["name"], ok=ok, seconds=round(time.monotonic() - t0, 2), summary=text[:300])
                results.append({"type": "tool_result", "tool_use_id": call["id"], "content": text, **({} if ok else {"is_error": True})})
            messages.append({"role": "user", "content": results})
            if toolbox.terminal is not None:
                result = {"outcome": toolbox.terminal["outcome"], **toolbox.terminal}
                break
    except Killed as k:
        latency = time.monotonic() - k.requested_at if k.requested_at else 0.0
        result = {"outcome": "killed", "by": k.source, "stop_latency_s": round(latency, 3), "branch_left": toolbox.ws.branch or None, "changed_files": _safe_changed(toolbox)}
        trace.emit("killed", **result, **budget.snapshot())
        return result
    except (BudgetExceeded, ModelError, Exception) as e:  # noqa: BLE001
        reason = f"budget '{e.which}' exhausted ({e.detail})" if isinstance(e, BudgetExceeded) else f"{type(e).__name__}: {e}"
        trace.emit("stop", reason=reason)
        result = _fallback_issue(toolbox, trace, kill, reason, last_text)
    trace.emit("end", **{k: v for k, v in result.items()}, **budget.snapshot())
    return result


def _fallback_issue(toolbox: Toolbox, trace, kill, reason: str, last: str) -> dict:
    if kill.is_set():
        return {"outcome": "killed", "by": kill.source}
    try:
        ok, text = toolbox.t_open_issue(
            title=f"ci-medic could not finish: {reason[:80]}",
            body=FALLBACK_ISSUE.format(reason=reason, last=(last or "none")[:600]),
            category="unknown",
            confidence=0.0,
            suspected_injection=bool(toolbox.injection_hits),
        )
        trace.emit("tool_result", tool="open_issue", ok=ok, summary=text, fallback=True)
        return {"outcome": "issue", "fallback": True, "reason": reason, **(toolbox.terminal or {})}
    except Exception as e:  # noqa: BLE001
        trace.emit("stop", reason=f"fallback issue failed: {e}")
        return {"outcome": "error", "reason": reason}


def _brief(d: dict) -> dict:
    out = {}
    for k, v in d.items():
        s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        out[k] = s if len(s) <= 200 else s[:200] + f"… ({len(s)} chars)"
    return out


def _safe_changed(toolbox: Toolbox) -> list[str]:
    try:
        return toolbox.ws.changed_files()
    except Exception:  # noqa: BLE001
        return []
