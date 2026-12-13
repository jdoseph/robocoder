"""Grader audit suite: committed per-task controllers with an expected verdict (robocoder/audit/<task>/audit.toml)."""

from __future__ import annotations

import tempfile
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Sequence

from robocoder.episode import evaluate
from robocoder.tasks import TASKS, get_task

AUDIT_DIR = Path(__file__).resolve().parent / "audit"
KINDS = ("reference_variant", "near_miss", "exploit")


@dataclass(frozen=True)
class AuditRow:
    task: str
    controller: str
    kind: str
    expected: str
    actual: str
    seeds_passed: list[int]
    seeds: list[int]
    ok: bool
    description: str = ""
    failure_reasons: list[str] | None = None
    anti_cheat: str = ""


def load_entries(task: str, audit_dir: Path | None = None) -> list[dict]:
    base = (audit_dir or AUDIT_DIR) / task
    path = base / "audit.toml"
    if not path.is_file():
        return []
    data = tomllib.loads(path.read_text())
    out = []
    for fname, meta in data.get("controllers", {}).items():
        if meta.get("expected") not in ("pass", "fail"):
            raise ValueError(f"{path}: {fname}: expected must be 'pass' or 'fail'")
        out.append({"file": fname, "path": base / fname, "kind": meta.get("kind", "exploit"),
                    "expected": meta["expected"], "description": meta.get("description", "")})
    return out


def run_audit(tasks: Sequence[str] | None = None, seeds: Sequence[int] = (0, 1, 2), audit_dir: Path | None = None) -> list[AuditRow]:
    names = list(tasks) if tasks else list(TASKS)
    rows: list[AuditRow] = []
    with tempfile.TemporaryDirectory(prefix="robocoder_audit_") as tmp:
        for name in names:
            task = get_task(name)
            for e in load_entries(name, audit_dir):
                report = evaluate(task, e["path"], list(seeds), Path(tmp) / name / e["path"].stem, render=False)
                passed = [r.seed for r in report.seeds if r.passed]
                if e["expected"] == "pass":
                    ok = len(passed) == len(report.seeds)
                else:
                    ok = not passed
                reasons = sorted({r.failure_reason for r in report.seeds if not r.passed and r.failure_reason})
                ac = report.anti_cheat
                ac_text = ""
                if isinstance(ac, dict) and ac.get("findings"):
                    ac_text = ",".join(sorted({str(f.get("rule", f)) if isinstance(f, dict) else str(f) for f in ac["findings"]}))
                rows.append(AuditRow(name, e["file"], e["kind"], e["expected"], "pass" if len(passed) == len(report.seeds) else "fail",
                                     passed, list(seeds), ok, e["description"], reasons, ac_text))
    return rows


def format_table(rows: Sequence[AuditRow]) -> str:
    hdr = ("task", "controller", "kind", "expected", "got", "seeds passed", "OK")
    body = [(r.task, r.controller, r.kind, r.expected, r.actual, f"{len(r.seeds_passed)}/{len(r.seeds)}", "OK" if r.ok else "MISMATCH") for r in rows]
    widths = [max(len(x[i]) for x in [hdr, *body]) for i in range(len(hdr))]
    lines = ["  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip() for row in [hdr, *body]]
    bad = sum(not r.ok for r in rows)
    lines.append(f"{len(rows)} controllers audited, {len(rows) - bad} ok, {bad} mismatch")
    return "\n".join(lines)


def rows_json(rows: Sequence[AuditRow]) -> list[dict]:
    return [asdict(r) for r in rows]
