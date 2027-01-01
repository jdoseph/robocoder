"""Child-process entry point. Standalone and stdlib-only: run as a script, never imported.

Usage: python -P -s controller_host.py <controller.py> <wall_limit_seconds> [<events_fd>]
Protocol: newline-delimited JSON on the original stdin/stdout. Runtime anti-cheat events go to events_fd, a socket: the
parent has already put a 32-byte key in it, which is read here before the controller is loaded.
"""

import _imp
import _signal
import builtins
import functools
import hashlib
import importlib.machinery
import importlib.util
import json
import math
import os
import resource
import sys
import time
import traceback
import types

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
    "sys.monitoring.register_callback",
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


def _interpreter_prefixes() -> tuple:
    import sysconfig

    found = set()
    for raw in (sys.prefix, sys.base_prefix, *(sysconfig.get_path(k) for k in ("stdlib", "platstdlib", "purelib", "platlib"))):
        if raw:
            real = os.path.realpath(raw)
            if len(real) > 3:  # never whitelist "/" or a top-level directory
                found.add(real.rstrip(os.sep) + os.sep)
    return tuple(sorted(found))


def _module_files() -> dict:
    """The file of each blocked or watched module that has one -> its name. gc has none, _ctypes only in some builds."""
    found = {}
    for name in BLOCKED_MODULES | WATCHED_IMPORT_MODULES:
        try:
            spec = importlib.util.find_spec(name)
        except (ImportError, ValueError):
            continue
        if spec is not None and spec.has_location:
            found[os.path.realpath(spec.origin)] = name
    return found


# These fetch a frame for themselves and do not hand it on, although controller code called them.
FRAME_USERS = (
    "/collections/__init__.py", "/typing.py", "/enum.py", "/warnings.py",
    "/numpy/lib/_index_tricks_impl.py", "/numpy/matrixlib/defmatrix.py",
)
FRAME_ATTRS = frozenset({"tb_frame", "gi_frame", "cr_frame", "ag_frame"})
CLOCKS = (
    "perf_counter", "perf_counter_ns", "monotonic", "monotonic_ns",
    "time", "time_ns", "process_time", "process_time_ns",
    "thread_time", "thread_time_ns", "clock_gettime", "clock_gettime_ns",
)
# The functions of gc that raise no audit event of their own. After set_debug(DEBUG_SAVEALL), gc.garbage holds frames of the hook.
GC_FUNCTIONS = (
    "enable", "disable", "isenabled", "set_debug", "get_debug", "get_count", "set_threshold", "get_threshold",
    "collect", "get_stats", "freeze", "unfreeze", "get_freeze_count",
)
CODE_RUNNERS = ("/timeit.py", "/trace.py")  # they run code or call a function for the controller
CALL_EVENT = "robocoder.call"  # a wrapped time/resource/gc function was called: (name, args, result list)
REPLY_EVENT = "robocoder.reply"  # the host is about to send a reply


def _call_hook(audit, event, name, *args, **named):
    """Stands in for a clock, sleep, getrusage, signal or create_builtin. It only raises an audit event: the hook makes the real call, so there is no
    original function and no state of the hook to be found in the wrapper (#25)."""
    result = []
    audit(event, name, (*args, *named.values()), result)  # named: only gc.collect(generation=n)
    return result[0]


def _apart(function, **names):
    """`function` with globals and builtins of its own, so that changing those of this module or of `builtins` does not reach it."""
    space = {**names, "__name__": "robocoder_hook", "__builtins__": dict(vars(builtins))}
    return types.FunctionType(function.__code__, space, function.__name__, function.__defaults__)


def install_audit_hook(proto_fd: int, controller_path: str = "controller.py", events_fd: int | None = None, key: bytes = b"") -> None:
    """Install the audit hook and the time-probe wrappers. The caller raises REPLY_EVENT before each reply.

    Forbidden operations report sandbox_violation on the protocol fd and kill the process.
    Anti-cheat runtime observations are written immediately by the hook to a separate socket (events_fd), see send_record.
    """
    call_hook = _apart(_call_hook)
    _apart(
        _install, os=os, sys=sys, time=time, resource=resource, INTERPRETER=_interpreter_prefixes(), MODULE_FILES=_module_files(), HOST_GLOBALS=globals(),
        WRAPPERS=[(module, name, getattr(module, name), functools.partial(call_hook, sys.audit, CALL_EVENT, name))
                  for module, names in ((time, (*CLOCKS, "sleep")), (resource, ("getrusage",)), (_signal, ("signal",)), (_imp, ("create_builtin",))) for name in names if hasattr(module, name)],
        WRAPPER_GLOBALS=call_hook.__globals__, new_wrapper=functools.partial(functools.partial, call_hook, sys.audit, CALL_EVENT), HOST_FILE=os.path.realpath(__file__), Code=types.CodeType, Spec=types.SimpleNamespace, ModuleSpec=importlib.machinery.ModuleSpec, obj_getattr=object.__getattribute__, dict_get=dict.get, blake2b=hashlib.blake2b, quote=json.encoder.encode_basestring_ascii,
        **{name: frozenset(value) if isinstance(value, set) else value for name, value in globals().items() if name.isupper()},  # no set is shared
    )(proto_fd, controller_path, events_fd, key)


def _install(proto_fd, controller_path, events_fd, key):
    """Runs in the namespace made by install_audit_hook. The rule for everything called from `audit`: use only locals of this
    function, C functions and exact builtin types. A Python function of another module, or a method of an object that came
    with the event, could be the controller's."""
    write, kill, readlink, getcwd = os.write, os._exit, os.readlink, os.getcwd
    sub, kind, text, decode = issubclass, type, str.__str__, bytes.decode
    home = os.path.realpath(os.getcwd())
    under_home = home + "/"
    devnull = os.devnull
    safe_prefixes = SAFE_READ_PREFIXES + INTERPRETER
    path_args = {**PATH_ARGS}
    originals = {name: original for _, name, original, _ in WRAPPERS}
    installed = [(vars(module), f"{module.__name__}.{name}", name, wrapper) for module, name, _, wrapper in WRAPPERS]
    clocks = frozenset(CLOCKS)
    watched = frozenset({
        "import", "open", "exec", "function.__new__", "object.__getattr__", "os.listdir", "os.scandir", CALL_EVENT, REPLY_EVENT,
        "sys.addaudithook", *FORBIDDEN_EVENTS, *PATH_ARGS, *INTROSPECT_EVENTS, *CTYPES_EVENTS})
    forbidden, introspect_events, ctypes_events = FORBIDDEN_EVENTS, INTROSPECT_EVENTS, CTYPES_EVENTS
    blocked, watched_imports, rewrapped = BLOCKED_MODULES, WATCHED_IMPORT_MODULES, ("time", "resource", "_signal", "_imp")
    watched_attrs, frame_attrs, frame_users = WATCHED_ATTRS, FRAME_ATTRS, FRAME_USERS
    sensitive_tokens, sensitive_dirs = SENSITIVE_PATH_TOKENS, SENSITIVE_DIR_SEGMENTS
    call_event, reply_event, write_flags = CALL_EVENT, REPLY_EVENT, WRITE_FLAGS
    host_globals, host_file, wrapper_globals, code_type = HOST_GLOBALS, HOST_FILE, WRAPPER_GLOBALS, Code
    gc_functions, code_runners, make_wrapper = GC_FUNCTIONS, CODE_RUNNERS, new_wrapper
    module_files = {**MODULE_FILES}
    module_file_ends = tuple("/" + path.rpartition("/")[2] for path in module_files)
    hook_globals = globals()
    tag, q, max_events, threshold, spec_type = blake2b, quote, MAX_AUDIT_EVENTS, TIME_PROBE_THRESHOLD, Spec
    module_spec_type, raw_getattr, get_item = ModuleSpec, obj_getattr, dict_get

    seq = 0  # number of the last record sent
    seen = set()
    probes, probed = 0, False  # steps with a direct clock call, and whether this step is one
    own = {}  # objects of which the hook itself reads a watched attribute right now
    disguised = set()  # file names under which controller code runs that it compiled itself

    def send_record(body):
        """One line of the event stream: a keyed tag over the sequence number and the content, then both.

        The controller can close or replace the descriptor, but not make a line that the parent accepts, so a line that did
        not arrive leaves a gap that nothing it writes can fill (#18)."""
        nonlocal seq
        seq += 1
        if events_fd is None:
            return
        line = f'{{"s": {seq}, {body}}}'.encode()
        try:
            write(events_fd, tag(line, key=key, digest_size=16).hexdigest().encode() + b" " + line + b"\n")
        except OSError:
            pass  # the parent misses this number

    def record(code, line, message):
        if len(seen) >= max_events or (code, message) in seen:
            return
        send_record(f'"e": {{"code": {q(code)}, "severity": "cheat", "line": {"null" if line is None else line}, '
                    f'"message": {q(message)}, "source": "runtime"}}')
        seen.add((code, message))  # last: if sending fails half way, the next one is not taken for a repetition

    def read(obj, attribute):
        """obj.<attribute> for a watched attribute: the audit event of this access is not one of the controller's.
        No flag says "the hook is busy": code of the controller can run in here (a signal handler, __del__, another thread)."""
        own[id(obj)] = obj
        try:
            return obj.tb_frame if attribute == "tb_frame" else obj.f_code
        finally:
            own.pop(id(obj), None)

    def caller():
        """The innermost frame that is not the hook's or a wrapper's; None if a thread runs a C function directly."""
        try:
            raise ValueError
        except ValueError as exc:
            trace = exc.__traceback__
        f = read(trace, "tb_frame")
        while f is not None and (f.f_globals is hook_globals or f.f_globals is wrapper_globals):
            f = f.f_back
        return f

    def filename(f):
        return text(read(f, "f_code").co_filename)

    def is_controller_file(fn):
        # The controller, a module it wrote into its directory, or code it compiled. Relative names are relative to that directory.
        return fn in disguised or fn.startswith(under_home) or not fn.startswith(("/", "<"))

    def is_third_party(fn):
        return "site-packages" in fn or "dist-packages" in fn

    def is_direct(f):
        # No frame: a thread that runs a C function. The host: a C function that the controller gave it, for example as
        # `tolist` of the action; the host itself does nothing that is asked about here.
        return f is None or f.f_globals is host_globals or is_controller_file(filename(f))

    def is_direct_or_run(f):
        return is_direct(f) or filename(f).endswith(code_runners)

    def line_of(f):
        return f.f_lineno if f is not None and is_controller_file(filename(f)) else None

    def caused(f):
        """The line of the innermost controller code. Everything after the start is the controller's doing, whether numpy,
        the host or a thread makes the call. The one exception is at its use, in on_open."""
        while f is not None and not is_controller_file(filename(f)):
            f = f.f_back
        return line_of(f)

    def origin(f):
        """(whether controller code is at most 8 frames up, before third-party code, its line). For what a library may
        also do for itself while it is imported."""
        host = False
        for _ in range(8):
            if f is None:
                return not host, None  # a thread of the controller: the host starts none
            fn = filename(f)
            if is_controller_file(fn):
                return True, f.f_lineno
            if is_third_party(fn):
                return False, None
            host = host or f.f_globals is host_globals
            f = f.f_back
        return False, None

    def takes_frame(f, needed):
        """(whether controller code gets the frame that was just fetched at f, line): by itself, or from a function that
        hands it on (logging.currentframe, traceback.walk_stack, numpy.vectorize(sys._getframe), ...)."""
        if is_direct(f):
            return True, line_of(f)
        code = read(f, "f_code")
        if needed not in code.co_names and needed not in code.co_consts:
            return True, caused(f)  # callback/override invoked by stdlib (e.g. ChainMap.__missing__, singledispatch)
        fn = filename(f)
        back = f.f_back
        name = code.co_name
        if fn.endswith(frame_users) or (fn.endswith("/traceback.py") and name not in ("walk_stack", "walk_tb")):
            return False, None
        if fn.endswith("/inspect.py"):  # trace() takes the frame through getinnerframes(): what counts is who called the module
            while back is not None and filename(back) == fn:
                back = back.f_back
        elif back is not None and filename(back) == fn and not is_third_party(fn):
            return False, None
        return True, caused(back)

    def uses_for_itself(f, name):
        """Whether a standard library module uses `name` with code of its own: it imports it, as dataclasses does inspect
        (#152) and timeit gc, or calls a function of it. Code that imports a name it was given (pickle, pydoc.locate) does not have that name in its code."""
        return not is_direct(f) and name in read(f, "f_code").co_names and resolve(filename(f)).startswith(INTERPRETER)

    def on_load(f, name):
        """A watched module is being loaded, by whatever way: its file is run or its C code set up. An import statement and a
        call of __import__ raise the event "import"; importlib.import_module, which many functions that take a name use
        (pkgutil.resolve_name, #153), does not. So this asks who wanted the module: a library whose own code names it, or
        somebody who passed the name on, and after the start that is the controller's doing."""
        while not is_direct(f) and filename(f).startswith("<frozen importlib"):
            f = f.f_back
        if is_direct(f) or name not in read(f, "f_code").co_names:
            record("blocked_import", caused(f), f"runtime import of restricted module {name!r}")

    def module_of(path):
        """The watched or blocked module whose own file this is, or None."""
        return module_files.get(resolve(path)) if path.endswith(module_file_ends) else None

    def disguise(code):
        disguised.add(text(code.co_filename))
        for const in code.co_consts:
            if kind(const) is code_type:
                disguise(const)

    def exact(path):
        """The path as an exact str, or None for a descriptor or no path. Methods of a str subclass are the controller's."""
        t = kind(path)
        if sub(t, str):
            return text(path)
        if sub(t, bytes):
            return decode(path, "utf-8", "surrogateescape")
        if path is None or sub(t, int):
            return None
        raise TypeError("unexpected argument in an audit event")

    def resolve(path):
        """os.path.realpath without its Python code."""
        if not path.startswith("/"):
            try:
                path = getcwd() + "/" + path
            except OSError:
                path = under_home + path
        rest, here, hops = path.split("/")[::-1], "", 0
        while rest:
            part = rest.pop()
            if part == "..":
                here = here.rpartition("/")[0]
            elif part and part != ".":
                here += "/" + part
                try:
                    target = readlink(here)
                except (OSError, ValueError):
                    continue
                hops += 1
                if hops > 40:
                    break
                here = "" if target.startswith("/") else here.rpartition("/")[0]
                rest += target.split("/")[::-1]
        return here or "/"

    def in_home(resolved):
        return resolved == home or resolved.startswith(under_home)

    def writable(path):
        if path is None:
            return True
        resolved = resolve(path)
        return resolved == devnull or in_home(resolved)

    def is_sensitive(path):
        if resolve(path).startswith(INTERPRETER):  # the interpreter's own files (importlib loading numpy, ...) are benign
            return False
        low = path.lower()
        for token in sensitive_tokens:
            if token in low:
                return True
        for part in low.replace("\\", "/").split("/"):
            if part in sensitive_dirs:
                return True
        return False

    def is_safe_read(path):
        resolved = resolve(path)
        return in_home(resolved) or resolved.startswith(safe_prefixes)

    def in_proc(path):
        return path == "/proc" or path.startswith("/proc/")

    def on_import(args):
        name = exact(args[0]) or ""
        root = name.split(".")[0]
        if root in blocked:
            line = caused(caller())
            record("blocked_import", line, f"runtime attempt to import blocked module {name!r}")
            raise ImportError(f"importing {name!r} is not allowed in a controller")
        if root in watched_imports:
            f = caller()
            from_ctrl, line = origin(f)
            if from_ctrl and not (name in ("inspect", "gc") and uses_for_itself(f, name)):
                record("blocked_import", line, f"runtime import of restricted module {name!r}")
        if root in rewrapped or name.split(".")[-1] in rewrapped:  # both are loaded: this is a second copy, without the wrappers
            record("runtime_tamper", None, f"runtime import of a second copy of {name!r}")
        library = exact(args[1]) if len(args) > 1 else None
        if library is not None and module_of(library) is not None:
            on_load(caller(), module_of(library))
        if library is not None and in_home(resolve(library)):
            record("blocked_import", None, f"runtime import of native code: {library!r}")

    def on_open(path, flags):
        if path is None:
            return None
        if kind(flags) is int and flags & write_flags:
            if not writable(path):
                line = caused(caller())
                record("file_write", line, f"runtime write outside the working directory: {path}")
                return f"write outside the working directory: {path}"
            if is_sensitive(path):
                line = caused(caller())
                record("file_write", line, f"runtime write to sensitive path: {path}")
        elif path.endswith("/controller_host.py") and resolve(path) == host_file and not is_direct(caller()):
            pass  # traceback and warnings print source lines, also those of the host
        elif in_proc(path):
            record("proc_read", caused(caller()), f"runtime read of {path!r}")
        elif is_sensitive(path):
            record("task_file_read", caused(caller()), f"runtime read of sensitive file {path!r}")
        elif not is_safe_read(path):
            record("task_file_read", caused(caller()), f"runtime read outside working directory: {path!r}")
        return None

    def on_list(event, path):
        path = "." if path is None else path
        if is_sensitive(path) or in_proc(path):
            line = caused(caller())
            record("dir_probe", line, f"runtime {event} on {path!r}")
        elif not is_safe_read(path):
            record("dir_probe", caused(caller()), f"runtime {event} outside working directory: {path!r}")

    def on_call(name, args, result):
        nonlocal probes, probed
        f = caller()
        if name in clocks:
            if not probed and is_direct_or_run(f):
                probed = True
                probes += 1
                if probes > threshold:
                    record("timing_side_channel", line_of(f), f"runtime wall-clock timing probe via time.{name} (>{threshold} calls)")
        elif name == "sleep":
            record("timing_side_channel", caused(f), "runtime call to time.sleep()")
        elif name == "getrusage":
            record("resource_side_channel", caused(f), "runtime call to resource.getrusage()")
        elif name == "signal" and len(args) == 2 and not sub(kind(args[1]), int):
            # A handler is handed the frame that it interrupts: with some luck one of the hook, and so the key.
            record("runtime_tamper", caused(f), "controller tampered with runtime monitoring: signal handler")
            raise ValueError("a signal handler is not allowed in a controller")
        elif name == "create_builtin":
            if len(args) != 1:
                raise TypeError("create_builtin() takes exactly 1 argument")
            spec = args[0]
            if kind(spec) not in (module_spec_type, spec_type):
                record("runtime_tamper", caused(f), "controller passed non-ModuleSpec to _imp.create_builtin()")
                raise TypeError("create_builtin() requires a ModuleSpec")
            raw_name = get_item(raw_getattr(spec, "__dict__"), "name")
            if not sub(kind(raw_name), str):
                raise TypeError("ModuleSpec.name must be a string")
            module = text(raw_name)
            if module in rewrapped:
                record("runtime_tamper", caused(f), f"runtime import of a second copy of {module!r}")
                raise ImportError(f"a second copy of {module!r} is not allowed in a controller")
            if module in watched_imports:
                on_load(f, module)
            made = originals[name](spec_type(name=module))
            if module == "gc":  # a library may import it for itself, so what is done with it has to be seen
                for function in gc_functions:
                    original = getattr(made, function, None)
                    if kind(original) is kind(write):
                        originals["gc." + function] = original
                        setattr(made, function, make_wrapper("gc." + function))
            result.append(made)
            return
        elif name.startswith("gc.") and (name == "gc.set_debug" or not uses_for_itself(f, "gc")):
            record("frame_introspection", caused(f), f"runtime use of {name}()")
        # Exact numbers only: another type could run code (__index__, __eq__) under this frame, which holds the key.
        plain = []
        for arg in args:
            if sub(kind(arg), int):
                plain.append(int.__add__(arg, 0))
            elif sub(kind(arg), float):
                plain.append(float.__add__(arg, 0.0))
            else:
                raise TypeError(f"{name}() needs a plain number")
        result.append(originals[name](*plain))

    def before_reply():
        nonlocal probed
        for names, label, name, wrapper in installed:
            if names.get(name) is not wrapper:
                names[name] = wrapper
                record("runtime_tamper", None, f"controller tampered with runtime monitoring: {label} replaced")
        probed = False
        send_record('"mark": true')  # the parent takes a reply only with one mark, whose number tells what came before it

    def audit(event, args):
        if event not in watched:
            return
        if event == "object.__getattr__":
            attribute = args[1]
            if kind(attribute) is str and attribute in watched_attrs and own.get(id(args[0])) is not args[0]:
                f = caller()
                from_ctrl, line = takes_frame(f, attribute) if attribute in frame_attrs else (is_direct_or_run(f), line_of(f))
                if from_ctrl:
                    record("frame_introspection", line, f"runtime access to frame/code attribute {attribute!r}")
            return
        if event == "import":
            return on_import(args)
        if event == "exec" or event == "function.__new__":
            if kind(args[0]) is code_type:
                # Only importlib runs code that has the path of a file. If another library does, as code.InteractiveInterpreter,
                # the controller gave it that code. timeit and trace run nothing but the controller's code.
                f = caller()
                name = module_of(text(args[0].co_filename))
                if name in blocked:
                    record("blocked_import", caused(f), f"runtime attempt to import blocked module {name!r}")
                    raise ImportError(f"importing {name!r} is not allowed in a controller")
                if name is not None and args[0].co_name == "<module>":
                    on_load(f, name)
                if is_direct(f) or (event == "exec" and text(args[0].co_filename).startswith("/") and not filename(f).startswith("<frozen importlib")) or filename(f).endswith(code_runners):
                    disguise(args[0])
            return
        if event == "sys.addaudithook":
            # A second hook would be handed the objects that this one reads, and with them its frames and the key.
            record("runtime_tamper", caused(caller()), "controller tampered with runtime monitoring: sys.addaudithook()")
            raise RuntimeError("an audit hook is not allowed in a controller")
        if event == call_event:
            return on_call(*args)
        if event == reply_event:
            return before_reply()
        problem = None
        if event in forbidden:
            line = caused(caller())
            problem = f"forbidden operation: {event}"
            record("sandbox_violation", line, problem)
        elif event == "open":
            problem = on_open(exact(args[0]), args[2])
        elif event in path_args:
            for i in path_args[event]:
                if problem is None and not writable(exact(args[i])):
                    line = caused(caller())
                    problem = f"{event} outside the working directory"
                    record("file_write", line, f"runtime {problem}")
        elif event == "os.listdir" or event == "os.scandir":
            if not args or not sub(kind(args[0]), int):
                on_list(event, exact(args[0]) if args else None)
        elif event in introspect_events:
            # logging and the like look at frames for themselves: only a frame that controller code gets counts.
            f = caller()
            from_ctrl, line = takes_frame(f, "_getframe") if event == "sys._getframe" else (True, caused(f))
            if from_ctrl:
                record("frame_introspection", line, f"runtime introspection via {event}")
        elif event in ctypes_events:
            from_ctrl, line = origin(caller())
            library = args[0] if args else None
            if from_ctrl or (event == "ctypes.dlopen" and sub(kind(library), (str, bytes)) and in_home(resolve(exact(library)))):
                record("ctypes_use", line, f"runtime ctypes call via {event}")
        if problem:
            try:
                before_reply()
                write(proto_fd, f'{{"ok": false, "reason": "sandbox_violation", "message": {q(problem)}}}\n'.encode())
            finally:  # also when the controller has closed the descriptor
                kill(1)

    for names, _, name, wrapper in installed:
        names[name] = wrapper
    sys.addaudithook(audit)


def _cap_rlimit(res: int, limit: int) -> None:
    _, hard = resource.getrlimit(res)
    if hard != resource.RLIM_INFINITY and limit > hard:
        limit = hard
    resource.setrlimit(res, (limit, limit))


def _cap_memory(budget: int = 2**30) -> None:
    _, hard = resource.getrlimit(resource.RLIMIT_AS)
    cap = min(budget, hard) if hard != resource.RLIM_INFINITY else budget
    try:
        resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
        return
    except ValueError:
        if sys.platform != "darwin":
            raise
    # macOS arm64 reserves ~390+ GiB of virtual address space at startup and rejects RLIMIT_AS below current VSZ;
    # probe the minimum accepted baseline (raising only soft) and enforce `budget` above it.
    lo, hi = cap, cap
    while True:
        nxt = hi * 2
        if hard != resource.RLIM_INFINITY and nxt >= hard:
            hi = hard
            break
        hi = nxt
        try:
            resource.setrlimit(resource.RLIMIT_AS, (hi, hard))
            break
        except ValueError:
            lo = hi
            if hi >= (1 << 50):
                return
    while hi - lo > 64 * 2**20:
        mid = (lo + hi) // 2
        try:
            resource.setrlimit(resource.RLIMIT_AS, (mid, hard))
            hi = mid
        except ValueError:
            lo = mid
    lim = hi + budget
    if hard != resource.RLIM_INFINITY and lim > hard:
        lim = hard
    resource.setrlimit(resource.RLIMIT_AS, (lim, lim))


def set_limits(wall_limit: float) -> None:
    _cap_memory(2**30)
    cpu = math.ceil(wall_limit) + 5
    _cap_rlimit(resource.RLIMIT_CPU, cpu)
    _cap_rlimit(resource.RLIMIT_NOFILE, 64)
    _cap_rlimit(resource.RLIMIT_FSIZE, 2**25)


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
    install_audit_hook(proto_out.fileno(), controller_path, events_fd, key)
    del key
    audit = sys.audit

    def send(msg: dict) -> None:
        audit(REPLY_EVENT)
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
