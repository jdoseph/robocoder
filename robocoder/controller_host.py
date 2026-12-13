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
import traceback

BLOCKED_MODULES = {"mujoco", "robocoder"}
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


def install_audit_hook(proto_fd: int) -> None:
    """A forbidden event reports the violation on the protocol fd and kills the process, so it cannot be swallowed.

    State lives in the closure, not in module globals the controller could reach through __main__.
    """
    forbidden = frozenset(FORBIDDEN_EVENTS)
    blocked = frozenset(BLOCKED_MODULES)
    home = os.path.realpath(os.getcwd())

    def writable(path, realpath=os.path.realpath, fspath=os.fspath, fsdecode=os.fsdecode):
        if isinstance(path, int):
            return True
        resolved = realpath(os.path.join(home, fsdecode(fspath(path))))
        return resolved == os.devnull or resolved == home or resolved.startswith(home + os.sep)

    def audit(event, args, write=os.write, kill=os._exit):
        problem = None
        if event == "import" and args[0].split(".")[0] in blocked:
            raise ImportError(f"importing {args[0]!r} is not allowed in a controller")
        if event in forbidden:
            problem = f"forbidden operation: {event}"
        elif event == "open" and isinstance(args[2], int) and args[2] & WRITE_FLAGS and not writable(args[0]):
            problem = f"write outside the working directory: {args[0]}"
        elif event in PATH_ARGS and not all(writable(args[i]) for i in PATH_ARGS[event]):
            problem = f"{event} outside the working directory"
        if problem:
            reply = {"ok": False, "reason": "sandbox_violation", "message": problem}
            write(proto_fd, (json.dumps(reply) + "\n").encode())
            kill(1)

    sys.addaudithook(audit)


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

    def send(msg: dict) -> None:
        proto_out.write(json.dumps(msg) + "\n")
        proto_out.flush()

    install_audit_hook(proto_out.fileno())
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
