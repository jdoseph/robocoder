"""Child-process entry point. Standalone and stdlib-only: run as a script, never imported.

Usage: python -P -s controller_host.py <controller.py> <wall_limit_seconds>
Protocol: newline-delimited JSON on the original stdin/stdout.
"""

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


def install_audit_hook(proto_fd: int, controller_path: str = "controller.py"):
    """Install the audit hook + time-probe wrappers and return a drain_events() callback.

    Forbidden operations report sandbox_violation on the protocol fd and kill the process.
    Anti-cheat runtime observations are recorded in closure state (never module globals) and drained on replies.
    """
    forbidden = frozenset(FORBIDDEN_EVENTS)
    blocked = frozenset(BLOCKED_MODULES)
    watched_imports = frozenset(WATCHED_IMPORT_MODULES)
    introspect_events = frozenset(INTROSPECT_EVENTS)
    ctypes_events = frozenset(CTYPES_EVENTS)
    sensitive_tokens = SENSITIVE_PATH_TOKENS
    sensitive_dirs = SENSITIVE_DIR_SEGMENTS
    safe_prefixes = SAFE_READ_PREFIXES
    home = os.path.realpath(os.getcwd())
    ctrl_base = os.path.basename(controller_path)
    ctrl_real = os.path.realpath(os.path.join(home, controller_path))
    getframe = sys._getframe
    events: list[dict] = []
    seen: set[tuple[str, str]] = set()
    in_hook = False

    def record(code: str, severity: str, line: int | None, message: str) -> None:
        if len(events) >= MAX_AUDIT_EVENTS:
            return
        key = (code, message)
        if key not in seen:
            seen.add(key)
            events.append({"code": code, "severity": severity, "line": line, "message": message, "source": "runtime"})

    def drain_events() -> list[dict]:
        if not events:
            return []
        out = list(events)
        events.clear()
        return out

    def controller_origin() -> tuple[bool, int | None]:
        """Return (True, lineno) if a watched event originates from controller.py rather than site-packages."""
        try:
            f = getframe(2)
        except ValueError:
            return False, None
        for _ in range(8):
            if f is None:
                break
            fn = f.f_code.co_filename
            if "site-packages" in fn or "dist-packages" in fn:
                return False, None
            if fn == ctrl_real or fn == controller_path or fn.endswith(os.sep + ctrl_base) or fn == ctrl_base:
                return True, f.f_lineno
            f = f.f_back
        return False, None

    def is_ctrl_file(fn: str) -> bool:
        return fn == ctrl_real or fn == controller_path or fn.endswith(os.sep + ctrl_base) or fn == ctrl_base

    def direct_origin(depth: int = 2) -> tuple[bool, int | None]:
        """(True, lineno) only if the frame `depth` levels above this function is controller code (no walk)."""
        try:
            f = getframe(depth)
        except ValueError:
            return False, None
        if is_ctrl_file(f.f_code.co_filename):
            return True, f.f_lineno
        return False, None

    def guarded(fn, *a):
        """Run a hook-internal frame lookup without the audit hook attributing its sys._getframe to the controller."""
        nonlocal in_hook
        prev = in_hook
        in_hook = True
        try:
            return fn(*a)
        finally:
            in_hook = prev

    def writable(path, realpath=os.path.realpath, fspath=os.fspath, fsdecode=os.fsdecode):
        if isinstance(path, int):
            return True
        resolved = realpath(os.path.join(home, fsdecode(fspath(path))))
        return resolved == os.devnull or resolved == home or resolved.startswith(home + os.sep)

    def is_sensitive_path(pstr: str) -> bool:
        low = pstr.lower()
        if any(tok in low for tok in sensitive_tokens):
            return True
        parts = [p for p in low.replace("\\", "/").split("/") if p]
        return any(p in sensitive_dirs for p in parts)

    def is_safe_read(pstr: str, realpath=os.path.realpath) -> bool:
        resolved = realpath(os.path.join(home, pstr))
        return resolved == home or resolved.startswith(home + os.sep) or resolved.startswith(safe_prefixes)

    def audit(event, args, write=os.write, kill=os._exit, fspath=os.fspath, fsdecode=os.fsdecode):
        nonlocal in_hook
        if in_hook:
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
        ):
            return
        in_hook = True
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
                reply = {"ok": False, "reason": "sandbox_violation", "message": problem}
                evs = drain_events()
                if evs:
                    reply["audit_events"] = evs
                write(proto_fd, (json.dumps(reply) + "\n").encode())
                kill(1)
        finally:
            in_hook = False

    # Wrap time clock/sleep probes and resource.getrusage (zero overhead when unused by controller).
    # Timing probes: only clock calls made *directly* by controller code count, at most once per
    # step (protocol reply); a probe is flagged once more than TIME_PROBE_THRESHOLD steps probed.
    probe_steps = 0
    step_probed = False

    def drain_and_mark_step() -> list[dict]:
        nonlocal step_probed
        step_probed = False
        return drain_events()

    def wrap_clock(name: str, orig):
        def wrapper(*a, **kw):
            nonlocal probe_steps, step_probed
            from_ctrl, line = guarded(direct_origin, 3)
            if from_ctrl and not step_probed:
                step_probed = True
                probe_steps += 1
                if probe_steps > TIME_PROBE_THRESHOLD:
                    record("timing_side_channel", "cheat", line, f"runtime wall-clock timing probe via time.{name} (>{TIME_PROBE_THRESHOLD} calls)")
            return orig(*a, **kw)
        return wrapper

    for cname in (
        "perf_counter", "perf_counter_ns", "monotonic", "monotonic_ns",
        "time", "time_ns", "process_time", "process_time_ns",
        "thread_time", "thread_time_ns", "clock_gettime", "clock_gettime_ns",
    ):
        orig = getattr(time, cname, None)
        if orig is not None:
            setattr(time, cname, wrap_clock(cname, orig))

    orig_sleep = time.sleep

    def wrapped_sleep(*a, **kw):
        from_ctrl, line = guarded(controller_origin)
        if from_ctrl:
            record("timing_side_channel", "cheat", line, "runtime call to time.sleep()")
        return orig_sleep(*a, **kw)

    time.sleep = wrapped_sleep

    orig_getrusage = resource.getrusage

    def wrapped_getrusage(*a, **kw):
        from_ctrl, line = guarded(controller_origin)
        if from_ctrl:
            record("resource_side_channel", "cheat", line, "runtime call to resource.getrusage()")
        return orig_getrusage(*a, **kw)

    resource.getrusage = wrapped_getrusage

    sys.addaudithook(audit)
    return drain_and_mark_step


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

    drain_events = install_audit_hook(proto_out.fileno(), controller_path)

    def send(msg: dict) -> None:
        evs = drain_events()
        if evs:
            msg = {**msg, "audit_events": evs}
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
