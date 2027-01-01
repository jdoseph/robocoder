"""Registry that lets any process find a compiled custom task again (playground; design: docs/design/playground.md).

compile_task() builds custom_<hash12> in-process only and never touches robocoder.tasks.TASKS, so a later process
(replay, eval, ``--task custom_x``, leaderboard staleness, spawned ``--workers`` processes) has nothing to look up. The
registry persists each spec's canonical JSON as ``<registry dir>/custom_<hash12>.json``; the default registry dir is
``results/custom_specs`` (override: ROBOCODER_CUSTOM_SPECS_DIR). The filename is derived only from the spec hash.

Everything read here is untrusted: the name must match NAME_RE, files must be regular non-symlink files under a size
limit, the content is re-parsed through CustomTaskSpec.from_json, and the recomputed hash must equal the name.

A task may have a display name, as plain text in ``custom_<hash12>.name`` beside its spec. It is a label for the web app and the CLI:
no id, hash or file name depends on it, and nothing that runs or grades a task reads it.
"""

from __future__ import annotations

import errno
import os
import re
import secrets
import stat
import unicodedata
from pathlib import Path

from robocoder.menagerie import MenagerieError, MenagerieStore
from robocoder.spec import MENAGERIE_PREFIX, CustomTaskSpec, SpecError, compile_task, spec_hash, validate_gate
from robocoder.types import TaskSpec

NAME_RE = re.compile(r"custom_[0-9a-f]{12}")
MAX_SPEC_BYTES = 64 * 1024
MAX_NAME_LEN = 60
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
        return _read_fd(fd, path, limit)
    finally:
        os.close(fd)


def _read_fd(fd: int, path: Path, limit: int) -> str:
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        raise CustomTaskError(f"{path}: not a regular file")
    if st.st_size > limit:
        raise CustomTaskError(f"{path}: spec file too large ({st.st_size} bytes, limit {limit})")
    with os.fdopen(fd, "rb", closefd=False) as fh:
        data = fh.read(limit + 1)
    if len(data) > limit:
        raise CustomTaskError(f"{path}: spec file too large (limit {limit} bytes)")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CustomTaskError(f"{path}: not valid UTF-8: {exc}") from None


def load_spec_file(path: Path, *, gate: bool = True) -> CustomTaskSpec:
    """Parse + validate (and by default run the zero-action gate on) a user spec file. Raises CustomTaskError.

    Downloads the Menagerie robot the spec names if it is not cached yet; no other function here does."""
    text = read_spec_text(path)
    try:
        spec = CustomTaskSpec.from_json(text)
        if spec.rig.startswith(MENAGERIE_PREFIX):
            MenagerieStore().ensure(spec.rig.removeprefix(MENAGERIE_PREFIX))  # the only place a spec starts a download
        if gate:
            validate_gate(spec)
    except (SpecError, MenagerieError) as exc:
        raise CustomTaskError(str(exc)) from None
    return spec


def _compile(spec: CustomTaskSpec) -> TaskSpec:
    try:
        return compile_task(spec)
    except SpecError as exc:  # e.g. a Menagerie robot that is not downloaded
        raise CustomTaskError(str(exc)) from None


def custom_name(spec: CustomTaskSpec) -> str:
    return f"custom_{spec_hash(spec)[:12]}"


def _not_a_directory(path: Path, mode: int | None) -> CustomTaskError:
    """Error for `path`, which has to be a directory; `mode` is its lstat mode, None if it could not be read."""
    kinds = ((stat.S_ISREG, "a regular file"), (stat.S_ISFIFO, "a FIFO"), (stat.S_ISSOCK, "a socket"), (stat.S_ISCHR, "a device"), (stat.S_ISBLK, "a device"))
    what = "a symlink" if mode is not None and stat.S_ISLNK(mode) else "not a directory"
    for is_kind, kind in kinds:
        if mode is not None and is_kind(mode):
            what = f"{kind}, not a directory"
    return CustomTaskError(f"{path}: registry directory (or an ancestor) is {what}")


def _open_registry_dir(reg: Path, *, create: bool) -> int | None:
    """Open the registry directory and return an fd, walking every component with O_NOFOLLOW from ``/`` (openat chain).

    Every ancestor is checked at open time and later file operations go through the returned fd, so swapping a
    component for a symlink after this call cannot redirect them (no check-then-use window). Symlinks owned by root
    (e.g. /tmp -> /private/tmp, /var) are system plumbing and are followed; any other symlink is refused.
    Returns None when the directory does not exist and ``create`` is false.
    """
    parts = list(Path(os.path.abspath(reg)).parts[1:])
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open("/", flags)
    walked = Path("/")
    hops = 0
    try:
        while parts:
            name = parts.pop(0)
            if name in ("", "."):
                continue
            if name == "..":  # abspath collapsed these; never walk upwards
                raise CustomTaskError(f"{reg}: path contains '..'")
            try:
                nxt = os.open(name, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    return None
                try:
                    os.mkdir(name, 0o755, dir_fd=fd)
                except FileExistsError:
                    pass
                nxt = os.open(name, flags, dir_fd=fd)
            except OSError as exc:
                st = None
                try:
                    st = os.lstat(name, dir_fd=fd)
                except OSError:
                    pass
                if st is not None and stat.S_ISLNK(st.st_mode) and st.st_uid == 0 and hops < 8:
                    hops += 1
                    target = os.path.normpath(os.path.join(str(walked), os.readlink(name, dir_fd=fd)))
                    parts = list(Path(target).parts[1:]) + parts
                    os.close(fd)  # restart from / so every component of the resolved path is re-checked
                    fd = os.open("/", flags)
                    walked = Path("/")
                    continue
                if exc.errno in (errno.ELOOP, errno.ENOTDIR) or (st is not None and stat.S_ISLNK(st.st_mode)):
                    raise _not_a_directory(walked / name, st.st_mode if st is not None else None) from None
                raise CustomTaskError(f"{walked / name}: {exc.strerror or exc}") from None
            os.close(fd)
            fd, walked = nxt, walked / name
        out, fd = fd, -1
        return out
    finally:
        if fd >= 0:
            os.close(fd)


def _read_entry(dir_fd: int, name: str, label: Path) -> str | None:
    """Text of regular file `name` in the registry (O_NOFOLLOW, size-capped); None when absent."""
    try:
        fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0), dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise CustomTaskError(f"{label}: registry entry is a symlink") from None
        raise CustomTaskError(f"{label}: {exc.strerror or exc}") from None
    try:
        return _read_fd(fd, label, MAX_SPEC_BYTES)
    finally:
        os.close(fd)


def _write_entry(dir_fd: int, name: str, text: str) -> None:
    """Atomic write: exclusive temp file in the registry, fsync, then rename over the target (both via the dir fd)."""
    for _ in range(100):
        tmp = f".custom_spec_{os.getpid()}_{secrets.token_hex(6)}.tmp"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644, dir_fd=dir_fd)
            break
        except FileExistsError:
            continue
    else:  # pragma: no cover
        raise CustomTaskError("could not create a temporary registry file")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        try:
            os.unlink(tmp, dir_fd=dir_fd)
        except OSError:
            pass
        raise


def register_spec(spec: CustomTaskSpec, registry_dir: Path | None = None, *, dir_fd: int | None = None) -> tuple[TaskSpec, Path]:
    """Persist the canonical spec JSON under its hash name and return (compiled task, registry file).

    Safe to call concurrently from many processes for the same spec: writes are temp+rename of identical content.
    `dir_fd`: the registry directory if the caller has it open; `registry_dir` is then only its name in errors.
    """
    reg = Path(registry_dir) if registry_dir is not None else default_registry_dir()
    name = custom_name(spec)
    text = spec.to_json()
    task = _compile(spec)  # first: a spec that cannot run here is not registered
    dir_fd = _open_registry_dir(reg, create=True) if dir_fd is None else os.dup(dir_fd)
    try:
        try:
            current = _read_entry(dir_fd, f"{name}.json", reg / f"{name}.json")
        except CustomTaskError:
            current = None
            try:
                mode = os.lstat(f"{name}.json", dir_fd=dir_fd).st_mode
            except OSError:
                mode = stat.S_IFREG
            if stat.S_ISDIR(mode) or stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode):
                raise CustomTaskError(f"{reg / (name + '.json')}: registry entry is not a regular file")
        if current != text:  # missing, or tampered/corrupt: rewrite the canonical content (the name is the hash)
            st = None
            try:
                st = os.lstat(f"{name}.json", dir_fd=dir_fd)
            except OSError:
                pass
            if st is not None and stat.S_ISLNK(st.st_mode):
                raise CustomTaskError(f"{reg / (name + '.json')}: registry entry is a symlink")
            _write_entry(dir_fd, f"{name}.json", text)
    finally:
        os.close(dir_fd)
    return task, reg / f"{name}.json"


def _read_registered(dir_fd: int, name: str, path: Path) -> CustomTaskSpec | None:
    """The spec saved for the task `name` in the open registry directory; None when absent. CustomTaskError if it is not valid
    or does not hash to `name`."""
    text = _read_entry(dir_fd, f"{name}.json", path)
    if text is None:
        return None
    try:
        spec = CustomTaskSpec.from_json(text)
    except SpecError as exc:
        raise CustomTaskError(str(exc)) from None
    actual = custom_name(spec)
    if actual != name:
        raise CustomTaskError(f"{path}: spec hashes to {actual}, not {name}; the registry entry was modified")
    return spec


def list_registered(registry_dir: Path | None = None, *, limit: int | None = None, with_spec: bool = False,
                    dir_fd: int | None = None) -> tuple[list[tuple], list[tuple[str, str]]]:
    """Saved custom tasks as (id, display name or None, rig, time the spec file was written), and the entries that are not valid
    as (id, reason), both in id order. Nothing is compiled, so a task is listed also when its Menagerie robot is not downloaded.
    A name that cannot be read counts as no name, like one that is not valid.
    Raises CustomTaskError or OSError if the registry directory cannot be read; a missing one has no tasks.
    `limit`: read only the first `limit` task files in id order, those that are not valid included.
    `with_spec`: each task has its CustomTaskSpec as a fifth item. `dir_fd`: as in register_spec()."""
    reg = Path(registry_dir) if registry_dir is not None else default_registry_dir()
    tasks: list[tuple] = []
    bad: list[tuple[str, str]] = []
    dir_fd = _open_registry_dir(reg, create=False) if dir_fd is None else os.dup(dir_fd)
    if dir_fd is None:
        return tasks, bad
    try:
        names = sorted(f.removesuffix(".json") for f in os.listdir(dir_fd) if f.endswith(".json"))
        for name in [n for n in names if is_custom_name(n)][:limit]:
            try:
                written = os.lstat(f"{name}.json", dir_fd=dir_fd).st_mtime
                spec = _read_registered(dir_fd, name, reg / f"{name}.json")
            except FileNotFoundError:  # deleted meanwhile
                continue
            except (CustomTaskError, OSError) as exc:
                bad.append((name, str(exc)))
                continue
            if spec is None:
                continue
            try:
                display = read_display_name(dir_fd, name)
            except OSError:  # e.g. an I/O error
                display = None
            task = (name, display, spec.rig, written)
            tasks.append((*task, spec) if with_spec else task)
    finally:
        os.close(dir_fd)
    return tasks, bad


def read_registered_spec(name: str, registry_dir: Path | None = None, *, dir_fd: int | None = None) -> CustomTaskSpec:
    """Validate and return the saved spec for custom task `name` without compiling it (works even when a Menagerie robot
    is not downloaded). Raises CustomTaskError on missing, tampered, or invalid entries."""
    if not is_custom_name(name):
        raise CustomTaskError(f"{name!r} is not a custom task name (expected custom_ followed by 12 hex digits)")
    reg = Path(registry_dir) if registry_dir is not None else default_registry_dir()
    path = reg / f"{name}.json"
    missing = CustomTaskError(f"custom task {name!r} is not registered (no {path}); run it once with `robocoder run --spec PATH`")
    dir_fd = _open_registry_dir(reg, create=False) if dir_fd is None else os.dup(dir_fd)
    if dir_fd is None:
        raise missing
    try:
        spec = _read_registered(dir_fd, name, path)
    finally:
        os.close(dir_fd)
    if spec is None:
        raise missing
    return spec


def load_registered(name: str, registry_dir: Path | None = None, *, gate: bool = True, dir_fd: int | None = None) -> TaskSpec:
    """Compile the registered custom task `name`. Raises CustomTaskError on any problem (missing, tampered, mismatch,
    or a spec the zero-action gate rejects: the registry is untrusted input, so entries are re-gated on every load).
    `dir_fd`: as in register_spec()."""
    spec = read_registered_spec(name, registry_dir, dir_fd=dir_fd)
    try:
        if gate:
            validate_gate(spec)
    except SpecError as exc:
        raise CustomTaskError(str(exc)) from None
    return _compile(spec)


def escape_unprintable(text: str) -> str:
    """`text` with a backslash escape for each character that is not printable: control characters, line breaks, invisible and
    text-direction characters. For text from a file that a terminal shows."""
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode("ascii") for c in text)


def clean_display_name(raw: object) -> str:
    """`raw` with plain spaces for other kinds (U+3000, U+00A0), and none around it ("": no name). CustomTaskError unless it is a string of at most MAX_NAME_LEN characters,
    all printable: control characters, line breaks, invisible and text-direction characters are refused."""
    name = "".join(" " if unicodedata.category(c) == "Zs" else c for c in raw).strip(" ") if isinstance(raw, str) else None
    if name is None or len(name) > MAX_NAME_LEN or not name.isprintable():
        raise CustomTaskError(f"a name has at most {MAX_NAME_LEN} characters, all of them visible or spaces")
    return name


def read_display_name(dir_fd: int, name: str) -> str | None:
    """Display name of the task `name` in the open registry directory. None without one, or if its file is not valid."""
    try:
        return clean_display_name(_read_entry(dir_fd, f"{name}.name", Path(f"{name}.name")) or "") or None
    except CustomTaskError:
        return None


def write_display_name(dir_fd: int, name: str, display: str) -> None:
    """Save `display`, a result of clean_display_name(), for the task `name`; "" removes the name. Raises OSError."""
    if display:
        return _write_entry(dir_fd, f"{name}.name", display)
    try:
        os.unlink(f"{name}.name", dir_fd=dir_fd)
    except FileNotFoundError:
        pass


def is_registered(dir_fd: int, name: str) -> bool:
    """Whether the open registry directory has a regular file for the task `name` (a symlink is not one). Raises OSError."""
    try:
        return is_custom_name(name) and stat.S_ISREG(os.lstat(f"{name}.json", dir_fd=dir_fd).st_mode)
    except FileNotFoundError:
        return False


def delete_registered(dir_fd: int, name: str) -> bool:
    """Delete the task `name` and its display name from the open registry directory. False if there is no such regular file
    (a symlink is not one). Raises OSError."""
    if not is_registered(dir_fd, name):
        return False
    display = read_display_name(dir_fd, name)
    write_display_name(dir_fd, name, "")  # first: a name left behind would come back when the task is saved again
    try:
        os.unlink(f"{name}.json", dir_fd=dir_fd)
    except OSError:
        write_display_name(dir_fd, name, display or "")  # the task is still there
        raise
    return True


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
