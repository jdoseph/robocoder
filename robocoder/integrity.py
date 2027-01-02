"""Scoring-integrity gate: until every condition holds, the leaderboard is labelled "preview" and says which are unmet.

Conditions are computed from real data (the results, plus an audit status the caller supplies). ``web/app.js``
mirrors the data-driven ones (``gate()`` there); keep the ids and rules in sync.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from robocoder.types import RunResult
from robocoder.webrules import is_web_flagged

MIN_TRIALS = 5  # k: trials per agent x task pair
CPU_LIMITS_COMMIT = "29daac4"  # step limits are CPU-time based since this commit


@dataclass(frozen=True)
class Condition:
    id: str
    label: str
    met: bool
    detail: str


def _label(run: RunResult) -> str:
    return run.agent if not run.model or run.model == "default" else f"{run.agent} ({run.model})"


def is_leak_flagged(run: RunResult) -> bool:
    """The leak audit (robocoder/leakaudit.py) found the agent reading or mentioning answer files, task sources, held-out seeds or the salt."""
    return (run.leak_audit or {}).get("status") == "flagged"


def is_publishable(run: RunResult, results_dir: Path | None = None) -> bool:
    """Salted held-out seeds + complete provenance + no leak or web flag (resolved model, CLI version, attempt budget) + hash chain present. With results_dir the chain is also verified
    against the replay files there (a tampered or missing bundle makes the row unpublishable)."""
    ok = run.heldout_mode == "salted" and provenance_complete(run) and not is_leak_flagged(run) and not is_web_flagged(run)
    if ok and results_dir is not None:
        from robocoder.chain import verify_chain

        ok = not verify_chain(run, results_dir)
    return ok


ranking_eligible = is_publishable  # the name part B / the leaderboard uses


def row_mode(run: RunResult) -> str:
    """How the row is graded and shown: ranked-eligible, public-dev (marked, never ranked) or legacy (pre-provenance)."""
    if run.heldout_mode != "salted":
        return "public-dev"
    if is_leak_flagged(run):
        return "leak-flagged"
    if is_web_flagged(run):
        return "web-flagged"
    return "eligible" if is_publishable(run) else "legacy"


def provenance_complete(run: RunResult) -> bool:
    """Every row records the model (resolved), CLI version, attempt budget, a hash chain, and a clean harness checkout
    (harness_dirty is False and harness_git_sha a full 40-hex commit): a modified or git-less harness is not rankable."""
    p = run.provenance
    return bool(p and run.chain and p.model_source != "unresolved" and p.cli_version and p.max_attempts is not None
                and p.harness_dirty is False and isinstance(p.harness_git_sha, str)
                and re.fullmatch(r"[0-9a-f]{40}", p.harness_git_sha))


def verify_runs(runs: Sequence[RunResult], results_dir: Path) -> tuple[list[RunResult], int]:
    """Check every chained run against the replay files under results_dir. A run whose chain fails verification is
    returned with chain=None (so it is neither ranking-eligible nor counted as having a chain); also returns how many failed."""
    from dataclasses import replace

    from robocoder.chain import verify_chain

    out, failed = [], 0
    for r in runs:
        if r.chain and verify_chain(r, results_dir):
            r, failed = replace(r, chain=None), failed + 1
        out.append(r)
    return out, failed


def _complete(run: RunResult) -> bool:
    return not (run.stopped_reason and not run.solved)


def conditions(runs: Sequence[RunResult], audit_ok: bool | None = None, audit_detail: str = "",
               verify_ok: bool | None = None, verify_detail: str = "") -> list[Condition]:
    """The six gate conditions. audit_ok: True/False from `robocoder audit`, None when it was not run.
    verify_ok: result of `robocoder verify` over every published row (verify.verify_published), None when not run."""
    runs = list(runs)
    out: list[Condition] = []
    if audit_ok is None:
        out.append(Condition("audit", "Every grader audit passes (robocoder audit)", False, "audit status unknown: not run"))
    else:
        out.append(Condition("audit", "Every grader audit passes (robocoder audit)", audit_ok,
                             audit_detail or ("all audit controllers behave as expected" if audit_ok else "an audit controller mismatched")))
    not_salted = sum(r.heldout_mode != "salted" for r in runs)
    out.append(Condition("salted", "Only salted held-out seeds are used", bool(runs) and not_salted == 0,
                         "no results yet" if not runs else f"{not_salted} of {len(runs)} results used public-dev seeds" if not_salted else "all results used salted seeds"))
    pairs: dict[tuple[str, str], int] = defaultdict(int)
    for r in runs:
        if _complete(r):
            pairs[(_label(r), r.task)] += 1 if is_publishable(r) else 0
    short = sum(n < MIN_TRIALS for n in pairs.values())
    out.append(Condition("trials", f"Every agent x task pair has k>={MIN_TRIALS} trials", bool(pairs) and short == 0,
                         "no results yet" if not pairs else f"{short} of {len(pairs)} agent x task pairs have fewer than {MIN_TRIALS} ranking-eligible trials" if short else f"all {len(pairs)} pairs have k>={MIN_TRIALS}"))
    missing = sum(not provenance_complete(r) for r in runs)
    out.append(Condition("provenance", "Every row records model, CLI version, budget and a hash-chained replay", bool(runs) and missing == 0,
                         "no results yet" if not runs else f"{missing} of {len(runs)} rows lack provenance or a hash chain" if missing else "all rows have provenance and a chain"))
    out.append(Condition("cpu_limits", "Step limits are CPU-time based", True, f"shipped in {CPU_LIMITS_COMMIT}"))
    vlabel = "robocoder verify reproduces every published row on a clean checkout"
    if verify_ok is None:
        out.append(Condition("verify", vlabel, False, "verify not run (leaderboard --skip-verify)"))
    else:
        out.append(Condition("verify", vlabel, verify_ok, verify_detail or ("every published row verified" if verify_ok else "a published row failed verify")))
    return out


def unmet(conds: Iterable[Condition]) -> list[Condition]:
    return [c for c in conds if not c.met]


def banner_text(conds: Sequence[Condition]) -> str:
    """One paragraph for the README / LEADERBOARD.md: empty when the gate is open (no preview label)."""
    bad = unmet(conds)
    if not bad:
        return ""
    items = "; ".join(f"{c.label} ({c.detail})" for c in bad)
    return f"PREVIEW: this leaderboard is not final. Unmet conditions: {items}."
