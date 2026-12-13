"""Dependency lock parsing and installed-environment verification (O3)."""

from __future__ import annotations

import importlib.metadata
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal, Mapping, Sequence

Status = Literal["ok", "mismatch", "missing", "unlocked"]

CORE_PACKAGES: tuple[str, ...] = ("mujoco", "numpy", "imageio", "pillow")

_COMMENT_RE = re.compile(r"(^|\s+)#.*$")

_DIST_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
_EXTRAS = rf"(?:\[\s*{_DIST_NAME}(?:\s*,\s*{_DIST_NAME})*\s*\])?"
_PEP440_VERSION = (
    r"v?"
    r"(?:[0-9]+!)?"
    r"[0-9]+(?:\.[0-9]+)*"
    r"(?:[-_.]?(?:a|b|c|rc|alpha|beta|pre|preview)[-_.]?[0-9]*)?"
    r"(?:-[0-9]+|[-_.]?(?:post|rev|r)[-_.]?[0-9]*)?"
    r"(?:[-_.]?dev[-_.]?[0-9]*)?"
    r"(?:\+[A-Za-z0-9]+(?:[-_.][A-Za-z0-9]+)*)?"
)
_PIN_RE = re.compile(
    rf"^\s*({_DIST_NAME})\s*{_EXTRAS}\s*==\s*({_PEP440_VERSION})\s*$",
    re.IGNORECASE,
)


class LockFileError(ValueError):
    """Raised when a requirements.lock file cannot be parsed."""


@dataclass(frozen=True)
class LockCheckEntry:
    package: str
    locked: str | None
    installed: str | None
    status: Status

    def to_dict(self) -> dict[str, str | None]:
        return asdict(self)


def normalize_name(name: str) -> str:
    """PEP 503 canonical distribution name (case-, underscore-, hyphen-, and dot-insensitive)."""
    return re.sub(r"[-_.]+", "-", name.strip()).lower()


def default_lock_path() -> Path:
    """Resolve requirements.lock from cwd first, falling back to the repo root."""
    cwd_lock = Path("requirements.lock")
    if cwd_lock.exists():
        return cwd_lock
    repo_lock = Path(__file__).resolve().parent.parent / "requirements.lock"
    if repo_lock.is_file():
        return repo_lock
    return cwd_lock


def parse_lock_text(text: str, source: str = "<lock>") -> list[tuple[str, str]]:
    """Parse exact name==version pins from lock file text."""
    entries: list[tuple[str, str]] = []
    seen: dict[str, int] = {}
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = _COMMENT_RE.sub("", raw).strip()
        if not line:
            continue
        if ";" in line:
            raise LockFileError(
                f"{source}: line {lineno}: environment markers (';') are not supported in lock files: {raw.strip()!r}"
            )
        match = _PIN_RE.match(line)
        if not match:
            raise LockFileError(
                f"{source}: line {lineno}: expected 'package==version' (PEP 440), got {raw.strip()!r}"
            )
        pkg, version = match.group(1), match.group(2)
        norm = normalize_name(pkg)
        if norm in seen:
            raise LockFileError(
                f"{source}: line {lineno}: duplicate package {pkg!r} (first seen on line {seen[norm]})"
            )
        seen[norm] = lineno
        entries.append((pkg, version))
    if not entries:
        raise LockFileError(f"{source}: lock file contains no package pins")
    return entries


def parse_lock(path: Path | str) -> list[tuple[str, str]]:
    """Read and parse a requirements.lock file."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"lock file not found: {p}")
    if not p.is_file():
        raise LockFileError(f"lock path is not a regular file: {p}")
    try:
        text = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise LockFileError(f"could not read lock file {p}: {exc}") from exc
    return parse_lock_text(text, source=str(p))


def installed_versions() -> dict[str, str]:
    """Return {normalized_name: version} for installed distributions via importlib.metadata."""
    versions: dict[str, str] = {}
    for dist in importlib.metadata.distributions():
        name = None
        if dist.metadata is not None and "Name" in dist.metadata:
            name = dist.metadata["Name"]
        if not name:
            name = getattr(dist, "name", None)
        if name:
            versions.setdefault(normalize_name(name), dist.version)
    return versions


def _versions_equal(locked: str, installed: str) -> bool:
    """PEP 440 equality when `packaging` is importable; plain string equality otherwise."""
    if locked == installed:
        return True
    try:
        from packaging.version import InvalidVersion, Version
    except ImportError:
        return False
    try:
        return Version(locked) == Version(installed)
    except InvalidVersion:
        return False


def compare_lock(
    locked: Sequence[tuple[str, str]],
    installed: Mapping[str, str] | None = None,
    *,
    tracked: Sequence[str] = CORE_PACKAGES,
    include_unlocked: bool = False,
) -> list[LockCheckEntry]:
    """Compare locked (package, version) pins against installed package versions."""
    raw_installed = installed_versions() if installed is None else installed
    norm_installed: dict[str, str] = {}
    orig_names: dict[str, str] = {}
    for name, ver in raw_installed.items():
        norm = normalize_name(name)
        norm_installed.setdefault(norm, ver)
        orig_names.setdefault(norm, name)

    results: list[LockCheckEntry] = []
    seen_norms: set[str] = set()
    for pkg, locked_ver in locked:
        norm = normalize_name(pkg)
        seen_norms.add(norm)
        inst_ver = norm_installed.get(norm)
        if inst_ver is None:
            status: Status = "missing"
        elif _versions_equal(locked_ver, inst_ver):
            status = "ok"
        else:
            status = "mismatch"
        results.append(LockCheckEntry(pkg, locked_ver, inst_ver, status))

    for pkg in tracked:
        norm = normalize_name(pkg)
        if norm not in seen_norms and norm in norm_installed:
            seen_norms.add(norm)
            results.append(LockCheckEntry(pkg, None, norm_installed[norm], "unlocked"))

    if include_unlocked:
        for norm in sorted(norm_installed):
            if norm not in seen_norms:
                seen_norms.add(norm)
                results.append(LockCheckEntry(orig_names[norm], None, norm_installed[norm], "unlocked"))

    return results


def check_lock(
    path: Path | str | None = None,
    *,
    installed: Mapping[str, str] | None = None,
    tracked: Sequence[str] = CORE_PACKAGES,
    include_unlocked: bool = False,
) -> list[LockCheckEntry]:
    """Load a lock file and compare it with installed versions."""
    lock_path = default_lock_path() if path is None else Path(path)
    locked = parse_lock(lock_path)
    return compare_lock(locked, installed=installed, tracked=tracked, include_unlocked=include_unlocked)


def all_locked_ok(entries: Sequence[LockCheckEntry]) -> bool:
    """True when no pin mismatches/is missing and no core package is installed but absent from the lock.

    Extra (non-core) ``unlocked`` entries never fail the check.
    """
    core = {normalize_name(c) for c in CORE_PACKAGES}
    return not any(
        e.status in ("mismatch", "missing") or (e.status == "unlocked" and normalize_name(e.package) in core)
        for e in entries
    )


def unlocked_core(entries: Sequence[LockCheckEntry]) -> list[str]:
    """Names of core packages that are installed but missing from the lock."""
    core = {normalize_name(c) for c in CORE_PACKAGES}
    return [e.package for e in entries if e.status == "unlocked" and normalize_name(e.package) in core]


def format_table(entries: Sequence[LockCheckEntry]) -> str:
    """Format lock check entries as a plain-text aligned table."""
    pkg_w = max([len("package"), *(len(e.package) for e in entries)])
    lock_w = max([len("locked"), *(len(e.locked or "-") for e in entries)])
    inst_w = max([len("installed"), *(len(e.installed or "-") for e in entries)])
    lines = [f"{'package':<{pkg_w}}  {'locked':<{lock_w}}  {'installed':<{inst_w}}  status"]
    for e in entries:
        lines.append(
            f"{e.package:<{pkg_w}}  {(e.locked or '-'):<{lock_w}}  {(e.installed or '-'):<{inst_w}}  {e.status}"
        )
    return "\n".join(lines)
