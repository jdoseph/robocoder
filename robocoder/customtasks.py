"""Registry that lets any process find a compiled custom task again (playground; design: docs/design/playground.md).

compile_task() builds custom_<hash12> in-process only and never touches robocoder.tasks.TASKS, so a later process
(replay, eval, ``--task custom_x``, leaderboard staleness, spawned ``--workers`` processes) has nothing to look up. The
registry persists each spec's canonical JSON as ``<registry dir>/custom_<hash12>.json``; the default registry dir is
``results/custom_specs`` (override: ROBOCODER_CUSTOM_SPECS_DIR). The filename is derived only from the spec hash.

Everything read here is untrusted: the name must match NAME_RE, files must be regular non-symlink files under a size
limit, the content is re-parsed through CustomTaskSpec.from_json, and the recomputed hash must equal the name.
"""

from __future__ import annotations

import errno
import os
import re
import stat
import tempfile
from pathlib import Path

from robocoder.spec import CustomTaskSpec, SpecError, compile_task, spec_hash, validate_gate
from robocoder.types import TaskSpec

NAME_RE = re.compile(r"custom_[0-9a-f]{12}")
MAX_SPEC_BYTES = 64 * 1024
REGISTRY_ENV = "ROBOCODER_CUSTOM_SPECS_DIR"
REGISTRY_SUBDIR = "custom_specs"


class CustomTaskError(ValueError):
    """A custom task spec or registry entry could not be read, was rejected, or does not match its name."""


def is_custom_name(name: str) -> bool:
    return NAME_RE.fullmatch(name) is not None


def default_registry_dir() -> Path:
    env = os.environ.get(REGISTRY_ENV, "").strip()
    return Path(env) if env else Path("results") / REGISTRY_SUBDIR


def registry_for_results(results_dir: Path) -> Path:
    """Registry belonging to a results directory (an explicit env override still wins)."""
    env = os.environ.get(REGISTRY_ENV, "").strip()
    return Path(env) if env else Path(results_dir) / REGISTRY_SUBDIR


def read_spec_text(path: Path, *, limit: int = MAX_SPEC_BYTES) -> str:
    """Read a spec file safely: refuses symlinks, non-regular files and anything over `limit` bytes."""
    path = Path(path)
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as exc:
        if exc.errno == errno.ELOOP or path.is_symlink():
            raise CustomTaskError(f"{path}: refusing to read a symlink") from None
        raise CustomTaskError(f"{path}: {exc.strerror or exc}") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise CustomTaskError(f"{path}: not a regular file")
        if st.st_size > limit:
            raise CustomTaskError(f"{path}: spec file too large ({st.st_size} bytes, limit {limit})")
        with os.fdopen(fd, "rb", closefd=False) as fh:
            data = fh.read(limit + 1)
    finally:
        os.close(fd)
    if len(data) > limit:
        raise CustomTaskError(f"{path}: spec file too large (limit {limit} bytes)")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CustomTaskError(f"{path}: not valid UTF-8: {exc}") from None


def load_spec_file(path: Path, *, gate: bool = True) -> CustomTaskSpec:
    """Parse + validate (and by default run the zero-action gate on) a user spec file. Raises CustomTaskError."""
    text = read_spec_text(path)
    try:
        spec = CustomTaskSpec.from_json(text)
        if gate:
            validate_gate(spec)
    except SpecError as exc:
        raise CustomTaskError(str(exc)) from None
    return spec


def _check_registry_dir(reg: Path) -> None:
    """Refuse a registry directory, or its immediate parent (normally ``results``), that is a symlink.

    Known limit: higher ancestors are not checked, and a path swapped between this check and the write is not defended
    against; the registry is a local single-user directory, so this blocks accidental/planted links, not a racing local attacker.
    """
    for d in (reg, reg.parent):
        if d.is_symlink():
            raise CustomTaskError(f"{d}: registry directory (or its parent) is a symlink")


def custom_name(spec: CustomTaskSpec) -> str:
    return f"custom_{spec_hash(spec)[:12]}"


def register_spec(spec: CustomTaskSpec, registry_dir: Path | None = None) -> tuple[TaskSpec, Path]:
    """Persist the canonical spec JSON under its hash name and return (compiled task, registry file)."""
    reg = Path(registry_dir) if registry_dir is not None else default_registry_dir()
    name = custom_name(spec)
    _check_registry_dir(reg)
    reg.mkdir(parents=True, exist_ok=True)
    target = reg / f"{name}.json"
    text = spec.to_json()
    if target.is_symlink():
        raise CustomTaskError(f"{target}: registry entry is a symlink")
    current: str | None
    try:
        current = read_spec_text(target)
    except CustomTaskError:
        current = None
    if current != text:  # missing, or tampered/corrupt: rewrite the canonical content (the name is the hash)
        fd, tmp = tempfile.mkstemp(prefix=".custom_spec_", suffix=".tmp", dir=reg)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp, target)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    return compile_task(spec), target


def load_registered(name: str, registry_dir: Path | None = None, *, gate: bool = True) -> TaskSpec:
    """Compile the registered custom task `name`. Raises CustomTaskError on any problem (missing, tampered, mismatch,
    or a spec the zero-action gate rejects: the registry is untrusted input, so entries are re-gated on every load)."""
    if not is_custom_name(name):
        raise CustomTaskError(f"{name!r} is not a custom task name (expected custom_ followed by 12 hex digits)")
    reg = Path(registry_dir) if registry_dir is not None else default_registry_dir()
    _check_registry_dir(reg)
    path = reg / f"{name}.json"
    if not path.exists() and not path.is_symlink():
        raise CustomTaskError(f"custom task {name!r} is not registered (no {path}); run it once with `robocoder run --spec PATH`")
    spec = load_spec_file(path, gate=gate)
    actual = custom_name(spec)
    if actual != name:
        raise CustomTaskError(f"{path}: spec hashes to {actual}, not {name}; the registry entry was modified")
    return compile_task(spec)


def resolve_task(name: str, registry_dir: Path | None = None) -> TaskSpec:
    """Built-in task by name, else a registered custom task. KeyError for unknown built-ins, CustomTaskError for custom."""
    from robocoder.tasks import TASKS, get_task

    if name in TASKS or not is_custom_name(name):
        return get_task(name)
    return load_registered(name, registry_dir)


def find_task(name: str, registry_dir: Path | None = None) -> TaskSpec | None:
    """resolve_task that returns None instead of raising (for replay/regrade/leaderboard bookkeeping)."""
    try:
        return resolve_task(name, registry_dir)
    except (KeyError, CustomTaskError):
        return None
