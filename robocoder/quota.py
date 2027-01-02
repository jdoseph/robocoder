"""Waiting for the limit of an account to reset, so that a round does not fill up with incomplete rows. `robocoder suite` gives
solve() a QuotaGuard: before a job it checks the quota pool of the model (`agy usage`), and after a call that hit a limit and
says when it resets, it waits and lets solve() make the same call again. A wait is never agent time and is stored in the row
(RunResult.quota_waits)."""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from robocoder.agents.base import _kill_group, filtered_env

LOW_PERCENT = 5.0  # a pool with less left than this is nearly empty: a job of several calls would hit the limit
MARGIN_S = 60.0  # after the reset time, which the CLIs round
MAX_WAIT_ENV = "ROBOCODER_QUOTA_MAX_WAIT_S"
MAX_WAIT_S = 6 * 3600.0  # covers a five-hour limit, not a weekly one
MAX_WAITS = 3  # per job, for each of the two kinds
USAGE_TIMEOUT_S = 60.0
POLL_S = 5.0
_JUST_PASSED = timedelta(minutes=10)

_UNIT = r"(\d+(?:\.\d+)?)\s*(d(?:ays?)?|h(?:ours?|rs?)?|m(?:in(?:ute)?s?)?|s(?:ec(?:ond)?s?)?)(?![a-z])"
_IN = re.compile(rf"\bresets?\s+in\s+((?:{_UNIT}[\s,]*)+)", re.IGNORECASE)
_ISO = re.compile(r"\bresets?\s+(?:at\s+)?(\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d))", re.IGNORECASE)
_EPOCH = re.compile(r"\blimit reached\|(\d{10})\b", re.IGNORECASE)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_AT = re.compile(rf"\bresets?\s+(?:at\s+|on\s+)?(?:({'|'.join(_MONTHS)})[a-z]*\.?\s+(\d{{1,2}}),?\s+(?:at\s+)?)?"
                 r"(\d{1,2})(?::(\d\d))?\s*(am|pm)\b(?:\s*\(([A-Za-z0-9_+\-/]+)\))?", re.IGNORECASE)


def _clock_time(m: re.Match[str], now: datetime) -> datetime:
    month, day, hour, minute, half, zone = m.groups()
    local = now.astimezone(ZoneInfo(zone) if zone else None)
    if not 1 <= int(hour) <= 12:
        raise ValueError("no such hour")
    at = local.replace(hour=int(hour) % 12 + (12 if half.lower() == "pm" else 0), minute=int(minute or 0), second=0, microsecond=0)
    if month:
        at = at.replace(month=_MONTHS.index(month.lower()) + 1, day=int(day))
        return at.replace(year=at.year + 1) if at < local - timedelta(days=1) else at
    return at + timedelta(days=1) if at < local - _JUST_PASSED else at


def _find_reset(text: str, now: datetime) -> tuple[datetime, str] | None:
    """(reset time, the line that names it) from the last reset time in the error text of a CLI."""
    found: list[tuple[int, datetime]] = []
    for rx in (_IN, _ISO, _EPOCH, _AT):
        for m in rx.finditer(text):
            try:
                if rx is _IN:
                    at = now + timedelta(seconds=sum(float(n) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[u[0].lower()]
                                                           for n, u in re.findall(_UNIT, m.group(1), re.IGNORECASE)))
                elif rx is _ISO:
                    at = datetime.fromisoformat(m.group(1))
                elif rx is _EPOCH:
                    at = datetime.fromtimestamp(int(m.group(1)), timezone.utc)
                else:
                    at = _clock_time(m, now)
                found.append((m.start(), at.astimezone(timezone.utc)))
            except (ValueError, OverflowError, KeyError, OSError):  # an unknown zone is a KeyError, a strange one a ValueError or OSError
                continue
    if not found:
        return None
    pos, at = max(found)
    return at, text[text.rfind("\n", 0, pos) + 1:].split("\n")[0].strip()[:200]


def parse_reset(text: str, now: datetime) -> datetime | None:
    """When a limit resets: "Resets in 52m15s" (agy), "resets 3pm (America/New_York)" or "resets Jan 5 at 3pm (UTC)" (claude)."""
    found = _find_reset(text, now)
    return found[0] if found else None


@dataclass(frozen=True)
class Pool:
    pool: str
    limit: str
    left: float  # percent
    resets: datetime | None


def parse_pools(text: str) -> list[Pool]:
    """The lines of `agy usage`: pool, limit, percent left and reset time, with tabs between them. Other lines are skipped."""
    rows = []
    for line in text.splitlines():
        cells = [c.strip() for c in line.split("\t")]
        if len(cells) < 3 or not (m := re.fullmatch(r"(\d+(?:\.\d+)?)\s*%", cells[2])):
            continue
        try:
            resets = datetime.fromisoformat(cells[3]) if len(cells) > 3 else None
            resets = resets if resets is None or resets.tzinfo else resets.replace(tzinfo=timezone.utc)
        except ValueError:
            resets = None
        rows.append(Pool(cells[0], cells[1], float(m.group(1)), resets))
    return rows


def _read_usage(agent: Any) -> str:
    """stdout of the agent's `usage_command` (no model call, no quota), "" when it has none or it fails."""
    argv = getattr(agent, "usage_command", None)
    if not argv:
        return ""
    with tempfile.TemporaryFile() as out:
        try:
            proc = subprocess.Popen(argv, env=filtered_env(getattr(agent, "env_allow", ()), Path.home()), cwd=Path.home(), stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            return ""
        try:
            code = proc.wait(USAGE_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            code = None
        finally:
            _kill_group(proc.pid)
            proc.wait()
        out.seek(0)
        return out.read(65536).decode("utf-8", errors="replace") if code == 0 else ""


def _max_wait() -> float:
    try:
        return max(0.0, float(os.environ.get(MAX_WAIT_ENV, "") or MAX_WAIT_S))
    except ValueError:
        raise ValueError(f"{MAX_WAIT_ENV} must be a number of seconds") from None


@dataclass
class QuotaGuard:
    max_wait: float = field(default_factory=_max_wait)  # a reset later than this is not waited for; 0 turns all waiting off
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)
    sleep: Callable[[float], None] = time.sleep
    usage: Callable[[Any], str] = _read_usage
    _limited: int = 0

    def before_job(self, agent: Any, cancelled: Callable[[], bool] = lambda: False) -> list[dict[str, Any]]:
        """Waits while the pool of the agent's model is nearly empty. Returns the waits, for the row."""
        self._limited = 0
        waits: list[dict[str, Any]] = []
        model = str(getattr(agent, "model", "default"))
        family = re.match(r"[a-z]+", model.lower())
        if self.max_wait <= 0 or not getattr(agent, "usage_command", None):
            return waits
        if model == "default" or family is None:
            print(f"quota: which pool the model {model!r} uses is not known; the job starts without a check", flush=True)
            return waits
        while len(waits) < MAX_WAITS and not cancelled():
            pools = [p for p in parse_pools(self.usage(agent)) if re.search(rf"\b{family[0]}\b", p.pool.lower())]
            if not pools:
                print(f"quota: no usage figures for {model}; the job starts without a check", flush=True)
            low = [p for p in pools if p.left < LOW_PERCENT and p.resets is not None and p.resets > self.now()]
            if not low:
                break
            near = [p for p in low if (p.resets - self.now()).total_seconds() <= self.max_wait]
            last = max(near or low, key=lambda p: p.resets)  # a weekly limit that is low as well does not stop the wait for the five-hour one
            wait = self._wait(last.resets, "pool_low", 1, f"{last.pool}: {last.limit} {last.left:g}%", cancelled)
            if wait is None:
                break
            waits.append(wait)
        return waits

    def after_limit(self, text: str, attempt: int, cancelled: Callable[[], bool] = lambda: False) -> dict[str, Any] | None:
        """Waits for the reset that the error text names. None: it names none, or one that is not waited for."""
        found = _find_reset(text, self.now())
        if found is None or self.max_wait <= 0:
            return None
        if self._limited >= MAX_WAITS:
            print(f"quota: still limited after {MAX_WAITS} waits in this job; not waiting again", flush=True)
            return None
        self._limited += 1
        return self._wait(found[0], "usage_limit", attempt, found[1], cancelled)

    def _wait(self, resets: datetime, reason: str, attempt: int, detail: str, cancelled: Callable[[], bool]) -> dict[str, Any] | None:
        start = self.now()
        away = max(0.0, (resets - start).total_seconds())
        when = resets.isoformat(timespec="seconds")
        if away > self.max_wait:
            print(f"quota: {detail}; resets {when}, more than {self.max_wait:.0f} s away ({MAX_WAIT_ENV}): not waiting", flush=True)
            return None
        end = start + timedelta(seconds=away + MARGIN_S)
        print(f"quota: {detail}; waiting {away + MARGIN_S:.0f} s, until {end.isoformat(timespec='seconds')}", flush=True)
        while (left := (end - self.now()).total_seconds()) > 0 and not cancelled():
            self.sleep(min(POLL_S, left))
        return {"before_attempt": attempt, "reason": reason, "waited_s": round((self.now() - start).total_seconds(), 1), "resets_at": when, "detail": detail}
