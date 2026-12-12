"""Child-process entry point. Standalone and stdlib-only: run as a script, never imported.

Usage: python -P -s controller_host.py <controller.py> <wall_limit_seconds>
Protocol: newline-delimited JSON on the original stdin/stdout.
"""

import importlib.abc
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
violations: list[str] = []


class SandboxViolation(BaseException):
    pass


class ModuleBlocker(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name.split(".")[0] in BLOCKED_MODULES:
            raise ImportError(f"importing {name!r} is not allowed in a controller")
        return None


def audit(event: str, args: tuple) -> None:
    if event in FORBIDDEN_EVENTS:
        violations.append(event)
        raise SandboxViolation(f"forbidden operation: {event}")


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
    if isinstance(exc, SandboxViolation):
        return failure("sandbox_violation", str(exc))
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

    sys.meta_path.insert(0, ModuleBlocker())
    sys.addaudithook(audit)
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
        if reply["ok"] and violations:
            reply = failure("sandbox_violation", f"forbidden operation: {violations[0]}")
        send(reply)
        if not reply["ok"]:
            return


if __name__ == "__main__":
    main()
