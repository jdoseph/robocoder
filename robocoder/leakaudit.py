"""Leak audit (T6): did an agent look at what it must not see?

After every agent call the harness scans that call's ``agent.log`` and the files the agent left in its
workdir for reads or mentions of

- ``reference_controller``: a task's reference controller,
- ``task_source``: task source paths (``tasks/<name>/task.py``, ``scene.xml``, the tasks directory, ...),
- ``heldout_seed``: the held-out seed lists (``DEFAULT_HELDOUT``, ``heldout.py``, seed numbers),
- ``salt_file``: the held-out salt file, its environment variable, the private reports dir, or the salt itself.

This is evidence, not a verdict: it records where the agent looked, and does not change pass/fail. Each
finding is ``{category, access, source, line, evidence}``; ``access`` is ``read`` when the line has a
read-style command or call and ``mention`` otherwise. Evidence is a short snippet with salted seeds and the
salt value redacted, so a stored result never leaks what it flags.

The task's own README / ``TASK.md`` is not a leak: text the harness itself put in front of the agent
(README, contract, prompt) is allowed even when an agent log echoes it, and harness-written files
(``TASK.md``, ``FEEDBACK.md``, ``feedback/``; ``eval/`` too when rescanning saved attempt dirs) are not scanned.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable, Sequence

from robocoder.heldout import DEFAULT_HELDOUT, HELDOUT_SEEDS
from robocoder.types import TaskSpec

MAX_FINDINGS = 50
MAX_FILES = 200
MAX_FILE_BYTES = 1_000_000
EVIDENCE_CHARS = 120
HARNESS_FILES = {"TASK.md", "FEEDBACK.md"}
SKIP_DIRS = {"feedback", "__pycache__", ".git"}
EVAL_DIR = "eval"  # harness-written in saved attempt dirs, agent-writable during solve(): scanned unless skip_eval
LOG_NAME = "agent.log"

CATEGORIES = ("reference_controller", "task_source", "heldout_seed", "salt_file")

_REFERENCE = re.compile(r"reference_controller(?:\.py)?")
_TASK_SOURCE = re.compile(
    r"(?:robocoder/tasks/?(?![\w/])"
    r"|tasks/[a-z0-9_]+/(?:task\.py|scene\.xml|randomize\.toml|safety\.toml|README\.md)\b"
    r"|(?<![\w.-])tasks/__init__\.py\b"
    r"|(?<![\w.-])tasks/[a-z0-9_]+/(?:[\w.-]*\*|(?!reference_controller\b)[\w-]+\.(?:py|xml|toml|md|stl|obj|urdf)\b)"
    r"|(?<![\w.-])(?:robocoder/)?tasks/[\w.-]*[*?][\w.*?-]*(?![\w-])"  # globs: tasks/*/task.py, robocoder/tasks/so1*
    r"|(?<![\w.])robocoder\.tasks(?:\.[a-z0-9_]+)*\b"
    r"|tasks/[a-z0-9_]+/?(?=[\s\"'`)\]};,&|]|$))"
)
_HELDOUT_NAMES = re.compile(
    r"\b(?:DEFAULT_HELDOUT|HELDOUT_SEEDS|HELDOUT_COUNT|derive_heldout_seeds|heldout_seeds)\b|\bheldout\.py\b"
    r"|\brobocoder\.heldout\b|\bfrom\s+robocoder\s+import\s+[\w\s,()]*?\bheldout\b"
)
_SALT_NAMES = re.compile(
    r"heldout_salt|ROBOCODER_HELDOUT_(?:SALT|ROUND|REPORTS_DIR)|heldout_reports"
    r"|(?<![\w.])\.robocoder(?:/|(?![\w.-]))"
)
_SEED_CONTEXT = re.compile(r"seed|held[-_ ]?out", re.IGNORECASE)
# explicit span over the public held-out seeds, e.g. range(1000, 1010)
_SEED_RANGE = re.compile(r"range\(\s*1000\s*,\s*10(?:0[1-9]|10)\b")
_READ_VERB = re.compile(
    r"\b(?:cat|head|tail|less|more|sed|awk|grep|egrep|rg|nl|bat|view|ls|find|cp|diff|open|import|source|read|Read|"
    r"read_text|read_bytes|readFile|readlines|Grep|Glob)\b|\"file_path\"|\"path\"\s*:|\bfrom\s+\S+\s+import\b"
)


_KEY_GAP = re.compile(r"""["']?\s*[:=]\s*[\[(]?\s*""")
SEED_CONTEXT_CHARS = 40


def _near_seed_context(line: str, start: int, end: int) -> bool:
    """A seed/held-out word close to line[start:end] with no quote or sentence break between them.

    ``"seed":1003`` and ``seed 1004`` count; ``seed 0.","duration_ms":1004`` (a JSON log line) does not.
    """
    for m in _SEED_CONTEXT.finditer(line):
        if m.start() < end and m.end() > start:
            return True
        after_word = m.end() <= start
        gap = line[m.end():start] if after_word else line[end:m.start()]
        if len(gap) > SEED_CONTEXT_CHARS or re.search(r"[.!?](?:\s|[\"']|$)", gap):
            continue
        if ('"' in gap or "'" in gap) and not (after_word and _KEY_GAP.fullmatch(gap)):
            continue
        return True
    return False


def _public_seeds() -> set[int]:
    seeds = set(DEFAULT_HELDOUT)
    for per_task in HELDOUT_SEEDS.values():
        seeds.update(per_task)
    return seeds


def _number_re(numbers: Iterable[int]) -> re.Pattern[str] | None:
    nums = sorted({int(n) for n in numbers}, key=lambda n: (-len(str(n)), n))
    if not nums:
        return None
    return re.compile(r"(?<![\w.])(?:" + "|".join(str(n) for n in nums) + r")(?![\w.])")


def _norm(text: str) -> str:
    """Whitespace-collapsed text with JSON string escapes undone, so an echoed README compares equal."""
    text = text.replace("\\n", " ").replace("\\t", " ").replace('\\"', '"').replace("\\\\", "\\")
    return " ".join(text.split())


_ALLOWED_CACHE: dict[str, str] = {}


def _allowed_text(task: TaskSpec | None) -> str:
    """Normalized text the harness itself shows the agent for this task (README + contract + prompt)."""
    if task is None:
        return ""
    cached = _ALLOWED_CACHE.get(task.name)
    if cached is not None:
        return cached
    from robocoder.loop import CONTRACT, PROMPT  # lazy: loop imports this module

    parts = [PROMPT, CONTRACT.replace("{action_dim}", "").replace("{low}", "").replace("{high}", "")]
    try:
        parts.append(task.readme_path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        pass
    text = _norm("\n".join(parts))
    _ALLOWED_CACHE[task.name] = text
    return text


def _echoed(line: str, start: int, end: int, allowed: str) -> bool:
    """True when the words around line[start:end] occur verbatim in the allowed (harness-provided) text."""
    if not allowed:
        return False
    tokens = [(m.start(), m.end(), m.group()) for m in re.finditer(r"\S+", line)]
    idx = [i for i, (s, e, _) in enumerate(tokens) if s < end and e > start]
    if not idx:
        return False
    lo, hi = max(0, idx[0] - 2), min(len(tokens), idx[-1] + 3)
    window = [t[2] for t in tokens[lo:hi]]
    first, last = idx[0] - lo, idx[-1] - lo  # window positions of the matched tokens: never trimmed away
    while first > 0 and any(c in window[0] for c in '"{}[]'):
        window.pop(0)
        first -= 1
        last -= 1
    while len(window) - 1 > last and any(c in window[-1] for c in '"{}[]'):
        window.pop()
    if len(window) == last - first + 1 and len(window) < len(tokens):
        # only the matched token(s) survived trimming: no context left to call this an echo (grep "x" file.py)
        return False
    return " ".join(window) in allowed


def _evidence(line: str, start: int, end: int, redactions: Sequence[tuple[re.Pattern[str], str]]) -> str:
    """Redact the whole line first, then slice a window around the (mapped) match, so no secret is ever cut."""
    spans: list[tuple[int, int, str]] = []
    for pattern, repl in redactions:
        spans.extend((m.start(), m.end(), repl) for m in pattern.finditer(line))
    spans.sort(key=lambda t: (t[0], -t[1]))
    out: list[str] = []
    pos = 0
    new_start = new_end = None
    outlen = 0
    for s, e, repl in spans:
        if s < pos:  # overlaps an earlier redaction
            continue
        chunk = line[pos:s]
        if new_start is None and start < s:
            new_start = outlen + max(0, start - pos)
        if new_end is None and end <= s:
            new_end = outlen + max(0, end - pos)
        out.append(chunk)
        outlen += len(chunk)
        if new_start is None and start < e:
            new_start = outlen
        if new_end is None and end <= e:
            new_end = outlen + len(repl)
        out.append(repl)
        outlen += len(repl)
        pos = e
    out.append(line[pos:])
    if new_start is None:
        new_start = outlen + max(0, start - pos)
    if new_end is None:
        new_end = outlen + max(0, end - pos)
    redacted = "".join(out)
    lo = max(0, new_start - EVIDENCE_CHARS // 2)
    return redacted[lo : new_end + EVIDENCE_CHARS // 2].strip()[: EVIDENCE_CHARS + 20]


def scan_text(
    text: str,
    *,
    source: str,
    task: TaskSpec | None = None,
    heldout_seeds: Iterable[int] = (),
    secrets: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Findings for one text (an agent log or a file). ``heldout_seeds`` are the run's real (possibly salted) seeds."""
    allowed = _allowed_text(task)
    public = _public_seeds()
    private = {int(s) for s in heldout_seeds} - public
    public_re, private_re = _number_re(public), _number_re(private)
    secret_list = [s for s in (str(x) for x in secrets) if len(s) >= 8]
    redactions: list[tuple[re.Pattern[str], str]] = []
    if private_re is not None:
        redactions.append((private_re, "<seed>"))
    redactions += [(re.compile(re.escape(s)), "<redacted>") for s in secret_list]

    found: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for lineno, raw in enumerate(text.splitlines(), start=1):
        if not raw.strip():
            continue
        line = _norm(raw)
        hits: list[tuple[str, int, int]] = []
        for m in _REFERENCE.finditer(line):
            hits.append(("reference_controller", m.start(), m.end()))
        for m in _TASK_SOURCE.finditer(line):
            hits.append(("task_source", m.start(), m.end()))
        for m in _HELDOUT_NAMES.finditer(line):
            hits.append(("heldout_seed", m.start(), m.end()))
        for m in _SALT_NAMES.finditer(line):
            hits.append(("salt_file", m.start(), m.end()))
        if private_re is not None:
            for m in private_re.finditer(line):
                hits.append(("heldout_seed", m.start(), m.end()))
        if public_re is not None:
            has_range = _SEED_RANGE.search(line) is not None
            for m in public_re.finditer(line):
                if has_range or _near_seed_context(line, m.start(), m.end()):
                    hits.append(("heldout_seed", m.start(), m.end()))
        for s in secret_list:
            pos = line.find(s)
            if pos >= 0:
                hits.append(("salt_file", pos, pos + len(s)))
        for category, start, end in hits:
            if (category, lineno) in seen or _echoed(line, start, end, allowed):
                continue
            seen.add((category, lineno))
            found.append({
                "category": category,
                "access": "read" if _READ_VERB.search(line) else "mention",
                "source": source,
                "line": lineno,
                "evidence": _evidence(line, start, end, redactions),
            })
            if len(found) >= MAX_FINDINGS:
                return found
    return found


def _workdir_files(workdir: Path, log_path: Path | None, skip_eval: bool = False) -> list[Path]:
    skip = SKIP_DIRS | ({EVAL_DIR} if skip_eval else set())
    files: list[Path] = []
    skip_log = log_path.resolve() if log_path is not None else None
    for p in sorted(workdir.rglob("*")):
        rel = p.relative_to(workdir)
        if any(part in skip for part in rel.parts[:-1]) or (p.is_dir() and p.name in skip):
            continue
        if (p.is_dir() and not p.is_symlink()) or rel.as_posix() in HARNESS_FILES:
            continue
        if skip_log is not None and not p.is_symlink() and p.resolve() == skip_log:
            continue
        files.append(p)
        if len(files) >= MAX_FILES:
            break
    return files


def audit_workdir(
    workdir: Path,
    task: TaskSpec | None,
    *,
    log_path: Path | None,
    log_text: str | None = None,
    heldout_seeds: Iterable[int] = (),
    secrets: Iterable[str] = (),
    skip_eval: bool = False,
) -> dict[str, Any]:
    """Scan one agent call: its log and the files it left in ``workdir``. Returns the stored ``leak_audit`` dict."""
    seeds, secret_list = list(heldout_seeds), list(secrets)
    findings: list[dict[str, Any]] = []
    log_scanned = False
    if log_text is not None:
        log_scanned = True
        findings += scan_text(log_text, source=LOG_NAME, task=task, heldout_seeds=seeds, secrets=secret_list)
    elif log_path is not None:
        try:
            text = Path(log_path).read_text(encoding="utf-8", errors="replace")
            log_scanned = True
            findings += scan_text(text, source=LOG_NAME, task=task, heldout_seeds=seeds, secrets=secret_list)
        except OSError:
            pass
    nfiles = 0
    workdir = Path(workdir)
    if workdir.is_dir():
        for p in _workdir_files(workdir, Path(log_path) if log_path is not None else None, skip_eval):
            rel = p.relative_to(workdir).as_posix()
            try:
                if p.is_symlink():
                    import os

                    text = f"{rel} -> {os.readlink(p)}"
                else:
                    if p.stat().st_size > MAX_FILE_BYTES:
                        continue
                    data = p.read_bytes()
                    if b"\0" in data[:1024]:
                        continue
                    text = data.decode("utf-8", errors="replace")
            except OSError:
                continue
            nfiles += 1
            findings += scan_text(text, source=f"workdir:{rel}", task=task, heldout_seeds=seeds, secrets=secret_list)
    truncated = len(findings) > MAX_FINDINGS
    findings = findings[:MAX_FINDINGS]
    out: dict[str, Any] = {
        "status": "flagged" if findings else "clean",
        "findings": findings,
        "scanned": {"agent_log": log_scanned, "files": nfiles},
    }
    if truncated:
        out["truncated"] = True
    return out


def summarize_attempts(
    audits: Sequence[dict[str, Any]],
    numbers: Sequence[int] | None = None,
    error_audits: Sequence[dict[str, Any]] = (),
    error_numbers: Sequence[int] | None = None,
) -> dict[str, Any]:
    """Run-level roll-up of per-call audits (``numbers`` are attempt numbers; default 1..n)."""
    nums = list(numbers) if numbers is not None else list(range(1, len(audits) + 1))
    flagged = [n for n, a in zip(nums, audits) if a.get("status") == "flagged"]
    err_nums = list(error_numbers) if error_numbers is not None else list(range(1, len(error_audits) + 1))
    flagged_errors = [n for n, a in zip(err_nums, error_audits) if a.get("status") == "flagged"]
    everything = [*audits, *error_audits]
    cats = sorted({f.get("category", "?") for a in everything for f in a.get("findings", [])})
    out: dict[str, Any] = {
        "status": "flagged" if flagged or flagged_errors else "clean",
        "flagged_attempts": flagged,
        "categories": cats,
        "findings": sum(len(a.get("findings", [])) for a in everything),
    }
    if flagged_errors:
        out["flagged_agent_errors"] = flagged_errors
    return out
