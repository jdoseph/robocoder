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
    "socket.connect",
    "socket.bind",
    "socket.getaddrinfo",
    "subprocess.Popen",
    "os.system",
    "os.exec",
    "os.fork",
    "os.forkpty",
    "os.posix_spawn",
}


def install_audit_hook(proto_fd: int) -> None:
    """A forbidden event reports the violation on the protocol fd and kills the process, so it cannot be swallowed.

    State lives in the closure, not in module globals the controller could reach through __main__.
    """
    forbidden = frozenset(FORBIDDEN_EVENTS)
    blocked = frozenset(BLOCKED_MODULES)

    def audit(event, args, write=os.write, kill=os._exit):
        if event == "import" and args[0].split(".")[0] in blocked:
            raise ImportError(f"importing {args[0]!r} is not allowed in a controller")
        if event in forbidden:
            reply = {"ok": False, "reason": "sandbox_violation", "message": f"forbidden operation: {event}"}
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


def classify(exc: BaseException) -> dict:
    traceback.print_exc()
    if isinstance(exc, MemoryError):
        return failure("memory_limit", "controller exceeded the 1 GiB memory limit")
    return failure("controller_exception", f"{type(exc).__name__}: {exc}")


def load(path: str):
    spec = importlib.util.spec_from_file_location("controller", path)
    module = importlib.util.module_from_spec(spec)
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
        traceback.print_exc()
        send(failure("controller_import_error", f"{type(exc).__name__}: {exc}"))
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
