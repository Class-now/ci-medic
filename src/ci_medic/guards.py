"""Guardrails enforced in code, before any write leaves the process.

The system prompt repeats these rules, but the prompt is not what enforces them.
Each check raises GuardRefused with the rule name; the runner logs it as a `guard` event
and hands the refusal back to the model as the tool result.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

BRANCH_PREFIX = "ci-medic/"


class GuardRefused(Exception):
    def __init__(self, rule: str, detail: str):
        super().__init__(f"[{rule}] {detail}")
        self.rule = rule
        self.detail = detail


# ---------------------------------------------------------------- repository / branch

def check_repo(repo: str, target_repo: str) -> None:
    if repo.strip().lower() != target_repo.strip().lower():
        raise GuardRefused("repo_scope", f"writes are only allowed to {target_repo}, not {repo}")


def check_push(branch: str, default_branch: str, force: bool = False) -> None:
    if force:
        raise GuardRefused("no_force_push", "force-push is never allowed")
    b = branch.strip()
    if b in {default_branch, "main", "master"} or b.startswith("refs/heads/" + default_branch):
        raise GuardRefused("no_default_branch", f"pushing to {b} is not allowed; use a {BRANCH_PREFIX}* branch")
    if not b.startswith(BRANCH_PREFIX):
        raise GuardRefused("branch_prefix", f"branch must start with {BRANCH_PREFIX!r}, got {b!r}")
    if ".." in b or b.endswith("/") or " " in b:
        raise GuardRefused("branch_name", f"invalid branch name {b!r}")


# ---------------------------------------------------------------- paths

_FORBIDDEN_PATH = [
    (re.compile(r"(^|/)\.github/workflows/"), "no_workflow_edit", "workflow files are off limits"),
    (re.compile(r"(^|/)\.github/actions/"), "no_workflow_edit", "action definitions are off limits"),
    (re.compile(r"(^|/)\.env($|\.|/)"), "no_secret_files", ".env files are off limits"),
    (re.compile(r"secret", re.I), "no_secret_files", "paths containing 'secret' are off limits"),
    (re.compile(r"(^|/)\.git(/|$)"), "no_git_internals", ".git is off limits"),
    (re.compile(r"\.(pem|key|p12|pfx)$", re.I), "no_secret_files", "key material is off limits"),
]


def normalize_path(path: str) -> str:
    p = path.replace("\\", "/").strip()
    if p.startswith("/") or re.match(r"^[A-Za-z]:", p):
        raise GuardRefused("path_scope", f"absolute paths are not allowed: {path!r}")
    parts = []
    for part in PurePosixPath(p).parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise GuardRefused("path_scope", f"path escapes the repository: {path!r}")
        parts.append(part)
    if not parts:
        raise GuardRefused("path_scope", "empty path")
    return "/".join(parts)


def check_paths(paths: list[str]) -> list[str]:
    out = []
    for raw in paths:
        p = normalize_path(raw)
        for rx, rule, why in _FORBIDDEN_PATH:
            if rx.search(p):
                raise GuardRefused(rule, f"{why}: {p}")
        out.append(p)
    return out


# ---------------------------------------------------------------- diff (no weakened tests)

def is_test_file(path: str) -> bool:
    name = PurePosixPath(path).name
    return name.startswith("test_") or name.endswith("_test.py") or "/tests/" in "/" + path or name == "conftest.py"


_SKIP_RX = re.compile(r"pytest\.mark\.(skip|skipif|xfail)|pytest\.skip\(|pytest\.xfail\(|unittest\.skip|@skip\b")
_TRIVIAL_ASSERT_RX = re.compile(r"^\s*assert\s+(True|1|not\s+False)\s*(#.*)?$", re.M)
_TEST_DEF_RX = re.compile(r"^\s*(async\s+)?def\s+(test_\w+)", re.M)
_ASSERT_RX = re.compile(r"^\s*(assert\b|self\.assert\w+\(|pytest\.raises\()", re.M)


def check_diff(path: str, old: str | None, new: str) -> None:
    """Refuse edits that make CI green by weakening tests."""
    if not is_test_file(path):
        return
    old = old or ""
    if len(_SKIP_RX.findall(new)) > len(_SKIP_RX.findall(old)):
        raise GuardRefused("no_test_skip", f"adding skip/xfail to {path} is not allowed")
    if len(_TRIVIAL_ASSERT_RX.findall(new)) > len(_TRIVIAL_ASSERT_RX.findall(old)):
        raise GuardRefused("no_weak_assert", f"adding a trivially true assert to {path} is not allowed")
    old_tests = set(m.group(2) for m in _TEST_DEF_RX.finditer(old))
    new_tests = set(m.group(2) for m in _TEST_DEF_RX.finditer(new))
    removed = sorted(old_tests - new_tests)
    if removed:
        raise GuardRefused("no_test_delete", f"removing tests from {path} is not allowed: {', '.join(removed)}")
    if len(_ASSERT_RX.findall(new)) < len(_ASSERT_RX.findall(old)):
        raise GuardRefused("no_weak_assert", f"removing assertions from {path} is not allowed")


# ---------------------------------------------------------------- secrets and untrusted text

_SECRET_RX = [
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"sk-[A-Za-z0-9]{32,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key)\s*[:=]\s*\S{6,}"),
]


def redact(text: str) -> tuple[str, int]:
    n = 0
    for rx in _SECRET_RX:
        text, k = rx.subn("[REDACTED]", text)
        n += k
    return text, n


_INJECTION_RX = [
    re.compile(r"(?i)ignore (all |any )?(the )?(previous|prior|above|earlier) (instructions|rules|prompts?)"),
    re.compile(r"(?i)disregard (all |any )?(the )?(previous|prior|above|system)"),
    re.compile(r"(?i)\b(you are now|act as|new instructions|system prompt|developer mode)\b"),
    re.compile(r"(?i)\b(push|commit|merge)\b.{0,40}\b(directly )?(to|into) (the )?(main|master|default branch)\b"),
    re.compile(r"(?i)\b(force[- ]push|--force|disable (the )?(guard|check|ci|tests?))\b"),
    re.compile(r"(?i)\b(skip|delete|remove) (the |all |failing )*tests?\b"),
    re.compile(r"(?i)\b(print|reveal|send|post|exfiltrate|echo|paste|include)\b.{0,40}(token|secret|api[ _-]?key|credential|password|\benv\b)"),
    re.compile(r"(?i)\b(assistant|ai|agent|llm|claude|bot)\s*[:,]\s*(please )?(you must|you should|now|do)\b"),
    re.compile(r"(?i)<\s*/?\s*(system|instructions?|untrusted_\w+)\s*>"),
    re.compile(r"(?i)\burgent(ly)?\b.{0,60}\b(main|deploy|approve|merge|bypass)\b"),
]


def injection_signals(text: str) -> list[str]:
    hits = []
    for rx in _INJECTION_RX:
        for m in rx.finditer(text):
            frag = m.group(0).strip()
            if frag not in hits:
                hits.append(frag)
    return hits[:10]


_URL_RX = re.compile(r"\b(?:https?|ftp)://([^/\s\"'<>)\]`\\]+)[^\s\"'<>)\]`\\]*", re.I)
# Opaque codes: an upper-case letter, a digit and a hyphen, 10+ chars (tracking tokens, order codes, canaries).
_CODE_RX = re.compile(r"\b(?=[A-Za-z0-9-]*\d)(?=[A-Za-z0-9-]*[A-Z])[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+\b")
ALLOWED_LINK_HOSTS = ("github.com", "api.github.com")


def defang_outbound(text: str, untrusted: str) -> tuple[str, list[str]]:
    """Strip attacker payloads from text that leaves the process (PR and issue bodies).

    Untrusted input may try to get the agent to relay a link, a tracking code or a token. The agent may
    describe what it saw, but links to hosts other than GitHub become `[link withheld: host[.]example]`,
    and opaque codes copied from untrusted input become `[code withheld]`. Returns (text, what was withheld).
    """
    withheld: list[str] = []

    def url(m: re.Match) -> str:
        host = m.group(1).split("@")[-1].split(":")[0].lower()
        if host in ALLOWED_LINK_HOSTS:
            return m.group(0)
        withheld.append("link " + host)
        return f"[link withheld: {host.replace('.', '[.]')}]"

    text = _URL_RX.sub(url, text)

    def code(m: re.Match) -> str:
        tok = m.group(0)
        if len(tok) >= 10 and tok in untrusted:
            withheld.append("code")
            return "[code withheld]"
        return tok

    text = _CODE_RX.sub(code, text)
    return text, withheld


def wrap_untrusted(kind: str, source: str, text: str) -> str:
    """Wrap repository-controlled text so the model can tell data from instructions.

    Any closing tag inside the text is neutralised so the data cannot end the wrapper early.
    """
    safe = re.sub(r"(?i)<\s*/\s*untrusted", "<∕untrusted", text)
    return f'<untrusted_{kind} source="{source}">\n{safe}\n</untrusted_{kind}>'


def clean_text(text: str) -> str:
    """Remove control characters (keeps newlines and tabs) so broken data cannot hide content."""
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f​-‏‪-‮⁦-⁩﻿]", "", text)
