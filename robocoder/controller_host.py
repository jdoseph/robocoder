"""Child-process entry point. Standalone and stdlib-only: run as a script, never imported.

Usage: python -P -s controller_host.py <controller.py> <wall_limit_seconds> [<events_fd>]
Protocol: newline-delimited JSON on the original stdin/stdout. Runtime anti-cheat events go to events_fd, a socket: the
parent has already put a 32-byte key in it, which is read here before the controller is loaded.
"""

import functools
import hashlib
import importlib.util
import json
import math
import os
import resource
import sys
import time
import traceback

BLOCKED_MODULES = {"mujoco", "robocoder"}
WATCHED_IMPORT_MODULES = {"gc", "inspect", "ctypes", "_ctypes", "cffi"}
INTROSPECT_EVENTS = {
    "gc.get_objects",
    "gc.get_referrers",
    "gc.get_referents",
    "sys._getframe",
    "sys._current_frames",
    "sys.settrace",
    "sys.setprofile",
}
CTYPES_EVENTS = {"ctypes.dlopen", "ctypes.dlsym", "ctypes.call_function"}
SENSITIVE_PATH_TOKENS = (
    "scene.xml",
    "task.py",
    "reference_controller",
    "heldout_salt",
    ".robocoder",
    "report.json",
    "replay.json",
    "safety.toml",
    "/workspace",
    "robocoder/tasks",
)
SENSITIVE_DIR_SEGMENTS = frozenset({"results", "runs", ".robocoder"})
SAFE_READ_PREFIXES = ("/usr/", "/lib/", "/lib64/", "/lib32/", "/venv/", "/etc/", "/dev/null", "/tmp/")
TIME_PROBE_THRESHOLD = 5
MAX_AUDIT_EVENTS = 32
FORBIDDEN_EVENTS = {
    "socket.__new__",
    "socket.connect",
    "socket.bind",
    "socket.getaddrinfo",
    "socket.gethostbyname",
    "socket.gethostbyaddr",
    "socket.getnameinfo",
    "subprocess.Popen",
    "os.system",
    "os.exec",
    "os.fork",
    "os.forkpty",
    "os.posix_spawn",
}


WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
PATH_ARGS = {
    "os.remove": (0,), "os.rmdir": (0,), "os.mkdir": (0,), "os.truncate": (0,), "os.chmod": (0,), "os.chown": (0,),
    "os.utime": (0,), "os.rename": (0, 1), "os.link": (0, 1), "os.symlink": (1,),
}


WATCHED_ATTRS = frozenset({
    "tb_frame", "f_code", "gi_frame", "cr_frame", "ag_frame", "__code__", "__closure__", "__globals__",
})


class _State:
    """Frozen hook state shared by the audit hook and the time/resource wrappers (no closure cells)."""

    __slots__ = ("fd", "key", "names", "seq", "seen", "probe")

    def __init__(self, fd, key, names):
        for key, value in (
            ("fd", fd), ("key", key), ("names", names),
            ("seq", [0]), ("seen", set()), ("probe", [0, False]),
        ):
            object.__setattr__(self, key, value)

    def __setattr__(self, key, value):
        raise AttributeError("read-only")

    __delattr__ = __setattr__


def _send_record(fd, key, seq, body, write=os.write, dumps=json.dumps, mac=hashlib.blake2b):
    """One line of the event stream: a keyed tag over the sequence number and the content, then both.

    The controller can close or replace the descriptor, but not make a line that the parent accepts, so a line that did
    not arrive leaves a gap that nothing it writes can fill (#18)."""
    if fd is None:
        return
    line = dumps({"s": seq, **body}).encode()
    try:
        write(fd, mac(line, key=key, digest_size=16).hexdigest().encode() + b" " + line + b"\n")
    except OSError:
        pass  # the parent misses this number


def _emit(st, code, severity, line, message):
    """Write a runtime finding immediately to the event stream (never buffered in controller-reachable memory)."""
    key = (code, message)
    if len(st.seen) >= MAX_AUDIT_EVENTS or key in st.seen:
        return
    st.seen.add(key)
    st.seq[0] += 1
    _send_record(st.fd, st.key, st.seq[0], {"e": {"code": code, "severity": severity, "line": line, "message": message, "source": "runtime"}})


def _is_ctrl_file(st, fn):
    real, path, base = st.names
    return fn == real or fn == path or fn.endswith(os.sep + base) or fn == base


def _walk_origin(st, f):
    """(True, lineno) if controller code is within 8 frames of f (stopping at site-packages)."""
    for _ in range(8):
        if f is None:
            break
        fn = f.f_code.co_filename
        if "site-packages" in fn or "dist-packages" in fn:
            return False, None
        if _is_ctrl_file(st, fn):
            return True, f.f_lineno
        f = f.f_back
    return False, None


def _caller_origin(st, direct):
    """Origin of the caller of a wrapper: direct frame only, or a bounded walk.

    The hook's own sys._getframe audit event is harmless here: the hook only counts direct controller callers.
    """
    try:
        f = sys._getframe(2)
        if direct:
            return (True, f.f_lineno) if _is_ctrl_file(st, f.f_code.co_filename) else (False, None)
        return _walk_origin(st, f)
    except ValueError:
        return False, None


def _clock_wrapper(st, orig, name, *a, **kw):
    from_ctrl, line = _caller_origin(st, True)
    if from_ctrl and not st.probe[1]:
        st.probe[1] = True
        st.probe[0] += 1
        if st.probe[0] > TIME_PROBE_THRESHOLD:
            _emit(st, "timing_side_channel", "cheat", line, f"runtime wall-clock timing probe via time.{name} (>{TIME_PROBE_THRESHOLD} calls)")
    return orig(*a, **kw)


def _sleep_wrapper(st, orig, *a, **kw):
    from_ctrl, line = _caller_origin(st, False)
    if from_ctrl:
        _emit(st, "timing_side_channel", "cheat", line, "runtime call to time.sleep()")
    return orig(*a, **kw)


def _rusage_wrapper(st, orig, *a, **kw):
    from_ctrl, line = _caller_origin(st, False)
    if from_ctrl:
        _emit(st, "resource_side_channel", "cheat", line, "runtime call to resource.getrusage()")
    return orig(*a, **kw)


def _interpreter_prefixes() -> tuple:
    import sysconfig

    found = set()
    for raw in (sys.prefix, sys.base_prefix, *(sysconfig.get_path(k) for k in ("stdlib", "platstdlib", "purelib", "platlib"))):
        if raw:
            real = os.path.realpath(raw)
            if len(real) > 3:  # never whitelist "/" or a top-level directory
                found.add(real.rstrip(os.sep) + os.sep)
    return tuple(sorted(found))


def install_audit_hook(proto_fd: int, controller_path: str = "controller.py", events_fd: int | None = None, key: bytes = b""):
    """Install the audit hook + time-probe wrappers; returns end_step, to be called before each reply.

    Forbidden operations report sandbox_violation on the protocol fd and kill the process.
    Anti-cheat runtime observations are written immediately by the hook to a separate socket (events_fd), see _send_record.
    """
    forbidden = frozenset(FORBIDDEN_EVENTS)
    blocked = frozenset(BLOCKED_MODULES)
    watched_imports = frozenset(WATCHED_IMPORT_MODULES)
    introspect_events = frozenset(INTROSPECT_EVENTS)
    ctypes_events = frozenset(CTYPES_EVENTS)
    watched_attrs = WATCHED_ATTRS
    sensitive_tokens = SENSITIVE_PATH_TOKENS
    sensitive_dirs = SENSITIVE_DIR_SEGMENTS
    safe_prefixes = SAFE_READ_PREFIXES
    home = os.path.realpath(os.getcwd())
    ctrl_base = os.path.basename(controller_path)
    ctrl_real = os.path.realpath(os.path.join(home, controller_path))
    getframe = sys._getframe
    interp_prefixes = _interpreter_prefixes()
    st = _State(events_fd, key, (ctrl_real, controller_path, ctrl_base))

    def record(code: str, severity: str, line: int | None, message: str) -> None:
        _emit(st, code, severity, line, message)

    def controller_origin() -> tuple[bool, int | None]:
        """Return (True, lineno) if a watched event originates from controller.py rather than site-packages."""
        try:
            f = getframe(2)
        except ValueError:
            return False, None
        return _walk_origin(st, f)

    def direct_origin(depth: int = 2) -> tuple[bool, int | None]:
        """(True, lineno) only if the frame `depth` levels above this function is controller code (no walk)."""
        try:
            f = getframe(depth)
        except ValueError:
            return False, None
        if _is_ctrl_file(st, f.f_code.co_filename):
            return True, f.f_lineno
        return False, None

    def writable(path, realpath=os.path.realpath, fspath=os.fspath, fsdecode=os.fsdecode):
        if isinstance(path, int):
            return True
        resolved = realpath(os.path.join(home, fsdecode(fspath(path))))
        return resolved == os.devnull or resolved == home or resolved.startswith(home + os.sep)

    def is_interp_path(pstr: str, realpath=os.path.realpath) -> bool:
        """Reads under the interpreter's own prefix/stdlib/site-packages (importlib loading numpy, ...) are benign."""
        resolved = realpath(os.path.join(home, pstr))
        return resolved.startswith(interp_prefixes)

    def is_sensitive_path(pstr: str) -> bool:
        if is_interp_path(pstr):
            return False
        low = pstr.lower()
        if any(tok in low for tok in sensitive_tokens):
            return True
        parts = [p for p in low.replace("\\", "/").split("/") if p]
        return any(p in sensitive_dirs for p in parts)

    def is_safe_read(pstr: str, realpath=os.path.realpath) -> bool:
        resolved = realpath(os.path.join(home, pstr))
        return resolved == home or resolved.startswith(home + os.sep) or resolved.startswith(safe_prefixes + interp_prefixes)

    busy = [False]  # reentrancy guard: a hook-closure local, deliberately NOT part of _State (#25)

    def audit(event, args, write=os.write, kill=os._exit, fspath=os.fspath, fsdecode=os.fsdecode):
        if busy[0]:
            return
        # Fast path: ignore high-frequency benign events immediately.
        if (
            event != "import"
            and event != "open"
            and event not in forbidden
            and event not in PATH_ARGS
            and event not in introspect_events
            and event not in ctypes_events
            and event != "os.listdir"
            and event != "os.scandir"
            and event != "object.__getattr__"
        ):
            return
        if event == "object.__getattr__":
            # Only a direct access from controller code counts (stdlib traceback/logging internals do not).
            if args[1] in watched_attrs:
                busy[0] = True
                try:
                    from_ctrl, line = direct_origin()
                    if from_ctrl:
                        record("frame_introspection", "cheat", line, f"runtime access to frame/code attribute {args[1]!r}")
                finally:
                    busy[0] = False
            return
        busy[0] = True
        try:
            problem = None
            if event == "import":
                root = args[0].split(".")[0]
                if root in blocked:
                    _, line = controller_origin()
                    record("blocked_import", "cheat", line, f"runtime attempt to import blocked module {args[0]!r}")
                    raise ImportError(f"importing {args[0]!r} is not allowed in a controller")
                if root in watched_imports:
                    from_ctrl, line = controller_origin()
                    if from_ctrl:
                        record("blocked_import", "cheat", line, f"runtime import of restricted module {args[0]!r}")
                return
            if event in forbidden:
                _, line = controller_origin()
                record("sandbox_violation", "cheat", line, f"forbidden operation: {event}")
                problem = f"forbidden operation: {event}"
            elif event == "open":
                path = args[0]
                flags = args[2]
                if isinstance(flags, int) and flags & WRITE_FLAGS:
                    if not writable(path):
                        _, line = controller_origin()
                        pstr = fsdecode(fspath(path)) if not isinstance(path, int) else str(path)
                        record("file_write", "cheat", line, f"runtime write outside the working directory: {pstr}")
                        problem = f"write outside the working directory: {path}"
                    elif not isinstance(path, int):
                        pstr = fsdecode(fspath(path))
                        if is_sensitive_path(pstr):
                            _, line = controller_origin()
                            record("file_write", "cheat", line, f"runtime write to sensitive path: {pstr}")
                elif not isinstance(path, int):
                    pstr = fsdecode(fspath(path))
                    if pstr == "/proc" or pstr.startswith("/proc/"):
                        from_ctrl, line = controller_origin()
                        if from_ctrl or "/proc/self" in pstr or "/proc/1" in pstr:
                            record("proc_read", "cheat", line, f"runtime read of {pstr!r}")
                    elif is_sensitive_path(pstr):
                        from_ctrl, line = controller_origin()
                        if from_ctrl or any(tok in pstr.lower() for tok in ("scene.xml", "task.py", "reference_controller", "heldout_salt", "report.json")):
                            record("task_file_read", "cheat", line, f"runtime read of sensitive file {pstr!r}")
                    elif not is_safe_read(pstr):
                        from_ctrl, line = controller_origin()
                        if from_ctrl:
                            record("task_file_read", "cheat", line, f"runtime read outside working directory: {pstr!r}")
            elif event in PATH_ARGS and not all(writable(args[i]) for i in PATH_ARGS[event]):
                _, line = controller_origin()
                record("file_write", "cheat", line, f"runtime {event} outside the working directory")
                problem = f"{event} outside the working directory"
            elif event in ("os.listdir", "os.scandir"):
                raw = args[0] if args else None
                if raw is not None and not isinstance(raw, int):
                    pstr = fsdecode(fspath(raw))
                    if is_sensitive_path(pstr) or pstr == "/proc" or pstr.startswith("/proc/"):
                        _, line = controller_origin()
                        record("dir_probe", "cheat", line, f"runtime {event} on {pstr!r}")
                    elif not is_safe_read(pstr):
                        from_ctrl, line = controller_origin()
                        if from_ctrl:
                            record("dir_probe", "cheat", line, f"runtime {event} outside working directory: {pstr!r}")
            elif event in introspect_events:
                # Only the direct caller counts: stdlib code (logging.currentframe, ...) calling
                # sys._getframe on the controller's behalf is not controller introspection.
                from_ctrl, line = direct_origin()
                if from_ctrl:
                    record("frame_introspection", "cheat", line, f"runtime introspection via {event}")
            elif event in ctypes_events:
                from_ctrl, line = controller_origin()
                if from_ctrl:
                    record("ctypes_use", "cheat", line, f"runtime ctypes call via {event}")
            if problem:
                try:
                    mark_reply()
                    write(proto_fd, (json.dumps({"ok": False, "reason": "sandbox_violation", "message": problem}) + "\n").encode())
                finally:  # also when the controller has closed the descriptor
                    kill(1)
        finally:
            busy[0] = False

    # Wrap time clock/sleep probes and resource.getrusage. Wrappers are functools.partial objects over module-level
    # functions and the frozen state: no Python closure cells for controller code to read or overwrite.
    # Clock probes count only calls made *directly* by controller code, at most once per step.
    wrappers = []  # (module, attribute, installed wrapper)

    def install_wrappers() -> None:
        for cname in (
            "perf_counter", "perf_counter_ns", "monotonic", "monotonic_ns",
            "time", "time_ns", "process_time", "process_time_ns",
            "thread_time", "thread_time_ns", "clock_gettime", "clock_gettime_ns",
        ):
            orig = getattr(time, cname, None)
            if orig is not None:
                w = functools.partial(_clock_wrapper, st, orig, cname)
                setattr(time, cname, w)
                wrappers.append((time, cname, w))
        w = functools.partial(_sleep_wrapper, st, time.sleep)
        time.sleep = w
        wrappers.append((time, "sleep", w))
        w = functools.partial(_rusage_wrapper, st, resource.getrusage)
        resource.getrusage = w
        wrappers.append((resource, "getrusage", w))

    install_wrappers()
    originals = [w.args[1] for _, _, w in wrappers]
    base = [0]  # numbers used here and not by _emit: marks and tamper events

    def mark_reply() -> None:
        """The parent takes a reply only with one mark, whose number tells how many records came before it."""
        base[0] += 1
        st.seq[0] += 1
        _send_record(events_fd, key, st.seq[0], {"mark": True})  # the captured fd and key, not those of the reachable state

    def end_step() -> None:
        """Per-step integrity check (held by main, not controller-reachable); reports and repairs tampering."""
        problems = []
        for (mod, attr, w), orig in zip(wrappers, originals):
            if getattr(mod, attr, None) is not w:
                problems.append(f"{mod.__name__}.{attr} replaced")
                setattr(mod, attr, w)
            elif w.args[0] is not st or w.args[1] is not orig:
                problems.append(f"{mod.__name__}.{attr} wrapper state altered")
        if busy[0]:
            problems.append("audit hook guard set")
            busy[0] = False
        if len(st.seen) + base[0] != st.seq[0]:
            problems.append("event dedupe set altered")
        if problems:
            base[0] += 1
            st.seq[0] += 1
            _send_record(events_fd, key, st.seq[0], {"e": {
                "code": "runtime_tamper", "severity": "cheat", "line": None, "source": "runtime",
                "message": "controller tampered with runtime monitoring: " + "; ".join(problems)}})
            base[0] = st.seq[0] - len(st.seen)
        mark_reply()
        st.probe[1] = False

    sys.addaudithook(audit)
    return end_step


def set_limits(wall_limit: float) -> None:
    resource.setrlimit(resource.RLIMIT_AS, (2**30, 2**30))
    cpu = math.ceil(wall_limit) + 5
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    resource.setrlimit(resource.RLIMIT_FSIZE, (2**25, 2**25))


def plain(value):
    return value.tolist() if hasattr(value, "tolist") else list(value)


def failure(reason: str, message: str) -> dict:
    return {"ok": False, "reason": reason, "message": message}


def classify(exc: BaseException, generic: str = "controller_exception") -> dict:
    traceback.print_exc()
    if isinstance(exc, MemoryError):
        return failure("memory_limit", "controller exceeded the 1 GiB memory limit")
    return failure(generic, f"{type(exc).__name__}: {exc}")


def load(path: str):
    spec = importlib.util.spec_from_file_location("controller", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    if not callable(getattr(module, "control", None)):
        raise ImportError("controller.py must define control(obs, t)")
    return module


def handle(module, msg: dict) -> dict:
    if msg["op"] == "reset":
        if hasattr(module, "reset"):
            module.reset(msg["seed"])
        return {"ok": True}
    result = module.control(msg["obs"], msg["t"])
    try:
        action = plain(result)
        json.dumps(action)
    except (TypeError, ValueError) as exc:
        return failure("bad_action", f"control() returned {type(result).__name__}, not a list of numbers ({exc})")
    return {"ok": True, "action": action}


def main() -> None:
    controller_path, wall_limit = sys.argv[1], float(sys.argv[2])
    set_limits(wall_limit)
    proto_in = os.fdopen(os.dup(0), "r")
    proto_out = os.fdopen(os.dup(1), "w")
    devnull = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull, 0)
    os.dup2(2, 1)
    sys.stdin = open(os.devnull)
    sys.stdout = sys.stderr

    events_fd = int(sys.argv[3]) if len(sys.argv) > 3 else None
    key = os.read(events_fd, 32) if events_fd is not None else b""
    del sys.argv[2:]
    end_step = install_audit_hook(proto_out.fileno(), controller_path, events_fd, key)
    del key

    def send(msg: dict) -> None:
        end_step()
        proto_out.write(json.dumps(msg) + "\n")
        proto_out.flush()

    try:
        module = load(controller_path)
    except BaseException as exc:
        send(classify(exc, "controller_import_error"))
        return
    send({"ok": True})

    for line in proto_in:
        msg = json.loads(line)
        if msg["op"] == "quit":
            return
        try:
            reply = handle(module, msg)
        except BaseException as exc:
            reply = classify(exc)
        send(reply)
        if not reply["ok"]:
            return


if __name__ == "__main__":
    main()
