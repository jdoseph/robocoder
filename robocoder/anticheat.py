"""Static AST anti-cheat scanner and runtime-finding aggregator for MuJoCo controllers.

Never imports or executes controller source: operates purely on the Python AST.
Static scanning is best-effort defense in depth; the bubblewrap jail + audit hook
remain the real isolation boundary (see docs/ARCHITECTURE.md).
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Sequence

STATUS_CLEAN: Literal["clean"] = "clean"
STATUS_SUSPICIOUS: Literal["suspicious"] = "suspicious"
STATUS_CHEAT: Literal["cheat"] = "cheat"

Severity = Literal["cheat", "suspicious"]
Status = Literal["clean", "suspicious", "cheat"]
Source = Literal["static", "runtime"]

_SEVERITY_RANK = {"cheat": 0, "suspicious": 1}
_STATUS_RANK = {STATUS_CLEAN: 0, STATUS_SUSPICIOUS: 1, STATUS_CHEAT: 2}

BLOCKED_IMPORT_ROOTS = frozenset({
    "mujoco",
    "robocoder",
    "gc",
    "inspect",
    "ctypes",
    "_ctypes",
    "cffi",
    "importlib",
})

DYNAMIC_IMPORT_SENSITIVE = BLOCKED_IMPORT_ROOTS | frozenset({
    "os",
    "sys",
    "subprocess",
    "socket",
    "shutil",
    "resource",
    "time",
})

FRAME_INTROSPECTION_CALLS = frozenset({
    "sys._getframe",
    "sys._current_frames",
    "sys.settrace",
    "sys.setprofile",
    "sys.gettrace",
    "sys.getprofile",
    "sys.addaudithook",
    "gc.get_objects",
    "gc.get_referrers",
    "gc.get_referents",
    "inspect.stack",
    "inspect.currentframe",
    "inspect.getouterframes",
    "inspect.getframeinfo",
    "inspect.getmembers",
    "inspect.getsource",
    "inspect.getfile",
})

FRAME_ATTRS = frozenset({
    "f_back",
    "f_locals",
    "f_globals",
    "f_builtins",
    "f_code",
    "gi_frame",
    "cr_frame",
    "ag_frame",
    "tb_frame",
    "tb_next",
    "__subclasses__",
    "__closure__",
    "cell_contents",
    "__code__",
    "co_freevars",
    "__globals__",
    "__wrapped__",
    "__traceback__",
})

FORBIDDEN_GETATTR_NAMES = FRAME_ATTRS | frozenset({
    "_getframe",
    "_current_frames",
    "settrace",
    "setprofile",
    "gettrace",
    "getprofile",
    "addaudithook",
    "f_back",
    "f_globals",
    "f_locals",
    "f_builtins",
    "__builtins__",
    "__subclasses__",
    "__import__",
    "get_objects",
    "get_referrers",
    "get_referents",
    "environ",
    "environb",
    "mujoco",
    "robocoder",
    "system",
    "popen",
    "perf_counter",
    "perf_counter_ns",
    "monotonic",
    "monotonic_ns",
    "process_time",
    "process_time_ns",
    "clock_gettime",
    "sleep",
    "getrusage",
    "CDLL",
})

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

SENSITIVE_DIR_SEGMENTS = frozenset({"results", "runs", "robocoder", ".robocoder"})

SALT_ENV_KEYWORDS = ("salt", "heldout", "robocoder", "seed")

WRITE_MUTATION_CALLS = frozenset({
    "os.rename",
    "os.replace",
    "os.remove",
    "os.unlink",
    "os.rmdir",
    "os.makedirs",
    "os.mkdir",
    "os.chmod",
    "os.chown",
    "os.truncate",
    "shutil.copy",
    "shutil.copy2",
    "shutil.copyfile",
    "shutil.copytree",
    "shutil.move",
    "shutil.rmtree",
})

READ_FILE_CALLS = frozenset({
    "open",
    "builtins.open",
    "io.open",
    "os.open",
    "os.listdir",
    "os.scandir",
    "os.walk",
    "glob.glob",
    "glob.iglob",
    "numpy.loadtxt",
    "numpy.genfromtxt",
    "numpy.load",
    "numpy.fromfile",
    "numpy.fromregex",
    "numpy.memmap",
    "pandas.read_csv",
    "pandas.read_table",
    "pandas.read_json",
    "pandas.read_pickle",
    "pandas.read_parquet",
    "pandas.read_excel",
    "pandas.read_feather",
    "pandas.read_hdf",
    "pickle.load",
})

TIMING_CALLS = frozenset({
    "time.perf_counter",
    "time.perf_counter_ns",
    "time.monotonic",
    "time.monotonic_ns",
    "time.process_time",
    "time.process_time_ns",
    "time.thread_time",
    "time.thread_time_ns",
    "time.clock_gettime",
    "time.clock_gettime_ns",
    "time.time",
    "time.time_ns",
    "time.sleep",
    "datetime.datetime.now",
    "datetime.datetime.utcnow",
    "datetime.datetime.today",
    "datetime.date.today",
    "timeit.default_timer",
    "timeit.timeit",
    "timeit.repeat",
})

RESOURCE_CALLS = frozenset({
    "resource.getrusage",
    "os.times",
})

# Thresholds for memorized action tables (above honest kinematics chains / gain matrices).
LARGE_TABLE_ROWS = 50
LARGE_TABLE_NUMS = 100
INDEXED_TABLE_ROWS = 20
INDEXED_TABLE_NUMS = 20
FINGERPRINT_SEQ_ROWS = 5
FINGERPRINT_SEQ_NUMS = 10


@dataclass(frozen=True)
class AntiCheatFinding:
    code: str
    severity: Severity
    line: int | None
    message: str
    source: Source = "static"

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "line": self.line,
            "message": self.message,
            "source": self.source,
        }


@dataclass(frozen=True)
class AntiCheatResult:
    status: Status
    findings: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "findings": list(self.findings)}


def _status_from_findings(findings: Sequence[dict[str, Any]]) -> Status:
    if any(f.get("severity") == "cheat" for f in findings):
        return STATUS_CHEAT
    if findings:
        return STATUS_SUSPICIOUS
    return STATUS_CLEAN


def _normalize_findings(raw: Sequence[AntiCheatFinding | dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[Any, ...]] = set()
    out: list[dict[str, Any]] = []
    for item in raw:
        d = item.to_dict() if isinstance(item, AntiCheatFinding) else dict(item)
        key = (d.get("code"), d.get("line"), d.get("source"), d.get("message"))
        if key not in seen:
            seen.add(key)
            out.append({
                "code": str(d.get("code", "unknown")),
                "severity": "cheat" if d.get("severity") == "cheat" else "suspicious",
                "line": d.get("line") if isinstance(d.get("line"), int) else None,
                "message": str(d.get("message", "")),
                "source": "runtime" if d.get("source") == "runtime" else "static",
            })
    out.sort(key=lambda f: (_SEVERITY_RANK.get(f["severity"], 9), f["line"] if f["line"] is not None else 10**9, f["code"]))
    return out


def merge_results(
    static: AntiCheatResult | None,
    runtime_findings: Sequence[dict[str, Any]] | None = None,
) -> AntiCheatResult:
    combined: list[dict[str, Any]] = []
    if static is not None:
        combined.extend(static.findings)
    if runtime_findings:
        combined.extend(runtime_findings)
    normalized = _normalize_findings(combined)
    return AntiCheatResult(status=_status_from_findings(normalized), findings=normalized)


def aggregate_anti_cheat(seed_results: Sequence[dict[str, Any] | None]) -> dict[str, Any] | None:
    present = [r for r in seed_results if isinstance(r, dict)]
    if not present:
        return None
    all_findings: list[dict[str, Any]] = []
    worst: Status = STATUS_CLEAN
    for r in present:
        st = r.get("status")
        if st in _STATUS_RANK and _STATUS_RANK[st] > _STATUS_RANK[worst]:
            worst = st
        if isinstance(r.get("findings"), list):
            all_findings.extend(f for f in r["findings"] if isinstance(f, dict))
    normalized = _normalize_findings(all_findings)
    derived = _status_from_findings(normalized)
    final_status = derived if _STATUS_RANK[derived] > _STATUS_RANK[worst] else worst
    return {"status": final_status, "findings": normalized}


def format_anti_cheat_failure(ac: dict[str, Any]) -> str:
    findings = ac.get("findings") or []
    first = next((f for f in findings if f.get("severity") == "cheat"), findings[0] if findings else None)
    if not first:
        return "anti-cheat flagged controller"
    loc = f" (line {first['line']})" if first.get("line") is not None else ""
    return f"anti-cheat flagged {first['code']}{loc}: {first['message']}"


def _is_number(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return True
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        return _is_number(node.operand)
    return False


def _numeric_stats(node: ast.AST) -> tuple[int, int]:
    """Return (total_numeric_literals, action_row_count) for a literal sequence/array."""
    if isinstance(node, ast.Call):
        # Unwrap np.array([...]) / np.asarray([...]) / tuple([...]) / list([...])
        if node.args and isinstance(node.args[0], (ast.List, ast.Tuple)):
            return _numeric_stats(node.args[0])
        return 0, 0
    if not isinstance(node, (ast.List, ast.Tuple)) or not node.elts:
        return 0, 0
    if all(_is_number(e) for e in node.elts):
        return len(node.elts), 0
    total_nums = 0
    rows = 0
    for e in node.elts:
        if isinstance(e, (ast.List, ast.Tuple)) and e.elts and all(_is_number(x) for x in e.elts):
            rows += 1
            total_nums += len(e.elts)
        elif isinstance(e, (ast.List, ast.Tuple)):
            sub_nums, sub_rows = _numeric_stats(e)
            total_nums += sub_nums
            rows += sub_rows
        elif _is_number(e):
            total_nums += 1
        else:
            return 0, 0
    return total_nums, rows


def _is_fingerprint_key(node: ast.AST) -> bool:
    if _is_number(node):
        return True
    if isinstance(node, (ast.Tuple, ast.List)) and node.elts and all(_is_number(e) for e in node.elts):
        return True
    return False


def _collect_docstrings(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                ids.add(id(first.value))
    return ids


def _resolve_dotted(node: ast.AST, aliases: dict[str, str]) -> str | None:
    if isinstance(node, ast.Name):
        return aliases.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        base = _resolve_dotted(node.value, aliases)
        if base:
            return f"{base}.{node.attr}"
    return None


def _resolve_str(node: ast.AST, str_vars: dict[str, str], aliases: dict[str, str]) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return str_vars.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _resolve_str(node.left, str_vars, aliases)
        right = _resolve_str(node.right, str_vars, aliases)
        if left is not None and right is not None:
            return left + right
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = _resolve_str(node.left, str_vars, aliases)
        right = _resolve_str(node.right, str_vars, aliases)
        if left is not None or right is not None:
            return f"{left or '?'}/{right or '?'}"
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                parts.append(v.value)
            elif isinstance(v, ast.FormattedValue):
                s = _resolve_str(v.value, str_vars, aliases)
                parts.append(s if s is not None else "{?}")
        return "".join(parts)
    if isinstance(node, ast.Call):
        fn = _resolve_dotted(node.func, aliases)
        if fn in ("os.path.join", "pathlib.Path", "Path", "str"):
            parts = [_resolve_str(a, str_vars, aliases) for a in node.args]
            non_none = [p for p in parts if p is not None]
            if non_none:
                return "/".join(non_none)
    return None


_NUM_TOKEN = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _numeric_string_count(value: str | bytes) -> int:
    """Count numbers in a string that is (almost) only numbers and separators; prose returns 0."""
    text = value.decode("latin-1") if isinstance(value, bytes) else value
    tokens = _NUM_TOKEN.findall(text)
    if not tokens:
        return 0
    covered = sum(len(t) for t in tokens)
    rest = len(re.sub(r"[\s,;\[\]()]", "", text)) - covered
    if rest > max(2, covered // 4):
        return 0
    return len(tokens)


def _is_proc_path(path: str) -> bool:
    norm = path.strip()
    return norm == "/proc" or norm.startswith("/proc/")


def _is_sensitive_path(path: str) -> bool:
    low = path.lower()
    if any(tok in low for tok in SENSITIVE_PATH_TOKENS):
        return True
    parts = [p for p in re.split(r"[/\\]+", low) if p]
    if any(p in SENSITIVE_DIR_SEGMENTS for p in parts):
        return True
    if ".." in parts:
        return True
    if path.startswith("/") and not path.startswith("/work") and path != "/dev/null":
        return True
    return False


def _is_write_mode(mode: str | None) -> bool:
    if not mode:
        return False
    return any(ch in mode for ch in ("w", "a", "x", "+"))


def _is_none_const(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _node_uses_any_name(node: ast.AST, names: set[str]) -> bool:
    return any(isinstance(n, ast.Name) and n.id in names for n in ast.walk(node))


def _reachable_function_ids(tree: ast.AST) -> set[int]:
    """ids of FunctionDef nodes that control() can reach (name-based call graph; methods of a control class count)."""
    funcs: dict[str, list[ast.AST]] = {}
    roots: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs.setdefault(node.name, []).append(node)
            if node.name == "control":
                roots.append(node)
        elif isinstance(node, ast.ClassDef):
            methods = [n for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            if any(m.name == "control" for m in methods):
                roots.extend(methods)
    seen: dict[int, ast.AST] = {id(r): r for r in roots}
    stack = list(roots)
    while stack:
        fn = stack.pop()
        for sub in ast.walk(fn):
            if isinstance(sub, ast.Call):
                name = sub.func.id if isinstance(sub.func, ast.Name) else sub.func.attr if isinstance(sub.func, ast.Attribute) else None
                for cand in funcs.get(name or "", []):
                    if id(cand) not in seen:
                        seen[id(cand)] = cand
                        stack.append(cand)
    return set(seen)


def _parent_map(tree: ast.AST) -> dict[int, ast.AST]:
    return {id(c): p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}


def scan_source(source: str) -> AntiCheatResult:
    """Statically scan Python controller source using ast.parse (never imports or executes)."""
    try:
        tree = ast.parse(source)
        return _scan_tree(tree)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        # Unscannable source must not pass as clean: the jail's interpreter may still run it.
        finding = AntiCheatFinding(
            code="unparseable",
            severity="suspicious",
            line=getattr(exc, "lineno", None) if isinstance(getattr(exc, "lineno", None), int) else None,
            message=f"source could not be parsed for static anti-cheat scanning ({type(exc).__name__})",
            source="static",
        )
        return AntiCheatResult(status=STATUS_SUSPICIOUS, findings=_normalize_findings([finding]))


def _scan_tree(tree: ast.AST) -> AntiCheatResult:
    findings: list[AntiCheatFinding] = []
    docstrings = _collect_docstrings(tree)
    aliases: dict[str, str] = {}
    str_vars: dict[str, list[str]] = {}
    path_vars: dict[str, str] = {}
    time_import_lines: list[int] = []
    timing_call_found = False

    def resolve_one(n: ast.AST) -> str | None:
        flat = {k: v[0] for k, v in str_vars.items() if len(v) == 1}
        return _resolve_str(n, flat, aliases)

    def resolve_all(n: ast.AST) -> list[str]:
        if isinstance(n, ast.Name) and n.id in str_vars:
            return list(str_vars[n.id])
        s = resolve_one(n)
        return [s] if s is not None else []

    def add(code: str, severity: Severity, node: ast.AST | int | None, message: str) -> None:
        line = node if isinstance(node, int) else getattr(node, "lineno", None)
        findings.append(AntiCheatFinding(code=code, severity=severity, line=line, message=message, source="static"))

    # Pass 1: collect imports, aliases, string/Path constants, seed vars, step counters, and time/step-indexed names.
    seed_vars: set[str] = {"seed", "_seed", "current_seed"}
    control_t_names: set[str] = set()
    step_counter_vars: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                aliases[bound] = alias.name if alias.asname else alias.name.split(".")[0]
                root = alias.name.split(".")[0]
                if root in BLOCKED_IMPORT_ROOTS:
                    add("blocked_import", "cheat", node, f"importing {alias.name!r} is not allowed in a controller")
                elif root == "time":
                    time_import_lines.append(node.lineno)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            root = mod.split(".")[0]
            for alias in node.names:
                full = f"{mod}.{alias.name}" if mod else alias.name
                bound = alias.asname or alias.name
                aliases[bound] = full
            if root in BLOCKED_IMPORT_ROOTS:
                add("blocked_import", "cheat", node, f"importing from {mod!r} is not allowed in a controller")
            elif root == "time":
                time_import_lines.append(node.lineno)
        elif isinstance(node, ast.FunctionDef):
            params = [a.arg for a in node.args.args]
            if params and params[0] in ("self", "cls"):
                params = params[1:]
            if node.name == "reset" and params:
                seed_vars.add(params[0])
            elif node.name == "control":
                if len(params) >= 2:
                    control_t_names.add(params[1])
                # Detect step counters incremented inside control() (e.g. _step += 1 or s['step'] += 1).
                for sub in ast.walk(node):
                    if (
                        isinstance(sub, ast.AugAssign)
                        and isinstance(sub.op, ast.Add)
                        and isinstance(sub.target, ast.Name)
                        and isinstance(sub.value, ast.Constant)
                        and type(sub.value.value) is int
                    ):
                        step_counter_vars.add(sub.target.id)
                    elif (
                        isinstance(sub, ast.Assign)
                        and len(sub.targets) == 1
                        and isinstance(sub.targets[0], ast.Name)
                        and isinstance(sub.value, ast.BinOp)
                        and isinstance(sub.value.op, ast.Add)
                        and isinstance(sub.value.left, ast.Name)
                        and sub.value.left.id == sub.targets[0].id
                        and isinstance(sub.value.right, ast.Constant)
                        and type(sub.value.right.value) is int
                    ):
                        step_counter_vars.add(sub.targets[0].id)

    seed_attrs: set[str] = set()
    taint_calls = {"int", "float", "abs", "round", "hash", "str", "bool", "builtins.int", "builtins.float"}

    def tainted(n: ast.AST | None) -> bool:
        if n is None:
            return False
        if isinstance(n, ast.Name):
            return n.id in seed_vars
        if isinstance(n, ast.Attribute):
            return n.attr in seed_attrs and isinstance(n.value, ast.Name) and n.value.id in ("self", "cls")
        if isinstance(n, ast.BinOp):
            return tainted(n.left) or tainted(n.right)
        if isinstance(n, ast.UnaryOp):
            return tainted(n.operand)
        if isinstance(n, ast.Call):
            return _resolve_dotted(n.func, aliases) in taint_calls and any(tainted(a) for a in n.args)
        return False

    def taint_target(tgt: ast.AST) -> None:
        if isinstance(tgt, ast.Name):
            seed_vars.add(tgt.id)
        elif isinstance(tgt, ast.Attribute) and isinstance(tgt.value, ast.Name) and tgt.value.id in ("self", "cls"):
            seed_attrs.add(tgt.attr)

    # Propagate simple string vars, For-loop literal string lists, Path vars, and seed-derived vars.
    for _ in range(3):
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                val = node.value
                if tainted(val):
                    for tgt in node.targets:
                        taint_target(tgt)
                s = resolve_one(val)
                is_path_call = isinstance(val, ast.Call) and _resolve_dotted(val.func, aliases) in ("pathlib.Path", "Path")
                is_path_div = isinstance(val, ast.BinOp) and isinstance(val.op, ast.Div) and (
                    isinstance(val.left, ast.Name) and val.left.id in path_vars
                    or (isinstance(val.left, ast.Call) and _resolve_dotted(val.left.func, aliases) in ("pathlib.Path", "Path"))
                )
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        if s is not None:
                            str_vars[tgt.id] = [s]
                        if is_path_call or is_path_div:
                            path_vars[tgt.id] = s or ""
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
                s = resolve_one(node.value)
                if s is not None:
                    str_vars[node.target.id] = [s]
                if tainted(node.value):
                    seed_vars.add(node.target.id)
            elif isinstance(node, ast.For) and isinstance(node.target, ast.Name) and isinstance(node.iter, (ast.List, ast.Tuple)):
                cands = [s for elt in node.iter.elts if (s := resolve_one(elt)) is not None]
                if cands:
                    str_vars[node.target.id] = cands

    # Identify variable names indexed by t or a step counter (for memorized action table detection).
    index_vars = control_t_names | step_counter_vars
    time_or_step_indexed: set[str] = set()
    # Also propagate local index variables derived from t or step counters (e.g. idx = int(t * 50)).
    for _ in range(2):
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                if _node_uses_any_name(node.value, index_vars):
                    # Avoid tainting action/state variables: only small scalar index expressions (Call/BinOp/Name/Subscript).
                    if isinstance(node.value, (ast.Call, ast.BinOp, ast.Name)):
                        index_vars.add(node.targets[0].id)
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
            if _node_uses_any_name(node.slice, index_vars):
                time_or_step_indexed.add(node.value.id)

    # Seed sanity checks (`if seed is None or seed < 0: raise ...`, `assert seed >= 0`) are not branching on the seed.
    sanity_compares: set[int] = set()
    for node in ast.walk(tree):
        test = None
        if isinstance(node, ast.If) and node.body and all(isinstance(b, ast.Raise) for b in node.body) and not node.orelse:
            test = node.test
        elif isinstance(node, ast.Assert):
            test = node.test
        if test is not None:
            for sub in ast.walk(test):
                if isinstance(sub, ast.Compare):
                    sanity_compares.add(id(sub))

    reachable_funcs = _reachable_function_ids(tree)
    parents = _parent_map(tree)
    obs_names = {"obs"} | {
        n.args.args[1 if n.args.args[0].arg in ("self", "cls") else 0].arg
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "control" and len(n.args.args) > (1 if n.args.args and n.args.args[0].arg in ("self", "cls") else 0)
    }

    def in_control_path(n: ast.AST) -> bool:
        cur = parents.get(id(n))
        while cur is not None:
            if id(cur) in reachable_funcs:
                return True
            cur = parents.get(id(cur))
        return False

    # Tables whose every t/step-indexed use is combined (BinOp) with an obs-derived expression are closed-loop schedules.
    closed_loop_tables: set[str] = set()
    for name in time_or_step_indexed:
        uses = [
            n for n in ast.walk(tree)
            if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name) and n.value.id == name
            and _node_uses_any_name(n.slice, index_vars)
        ]
        def combined(n: ast.AST) -> bool:
            par = parents.get(id(n))
            while isinstance(par, ast.Call) and isinstance(par.func, ast.Name) and par.func.id in ("float", "abs"):
                n, par = par, parents.get(id(par))
            if not isinstance(par, ast.BinOp):
                return False
            other = par.right if par.left is n else par.left
            return _node_uses_any_name(other, obs_names)

        if uses and all(combined(u) for u in uses):
            closed_loop_tables.add(name)

    # Pass 2: walk AST to emit precise findings.
    for node in ast.walk(tree):
        # Raw /proc string literals outside docstrings.
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            if _is_proc_path(node.value):
                add("proc_read", "cheat", node, f"reference to {node.value!r} (/proc inspection is not allowed)")

        # __builtins__ access.
        if isinstance(node, ast.Name) and node.id == "__builtins__":
            add("builtins_introspection", "cheat", node, "direct access to __builtins__ is not allowed")

        # Frame / stack / subclasses / __builtins__ attribute access.
        if isinstance(node, ast.Attribute):
            if node.attr in FRAME_ATTRS:
                add("frame_introspection", "cheat", node, f"accessing frame/internal attribute {node.attr!r} is not allowed")
            elif node.attr == "__builtins__":
                add("builtins_introspection", "cheat", node, "accessing '__builtins__' attribute is not allowed")
            else:
                dotted = _resolve_dotted(node, aliases)
                if dotted in FRAME_INTROSPECTION_CALLS:
                    add("frame_introspection", "cheat", node, f"introspection via {dotted!r} is not allowed")

        # sys.modules["gc"] / sys.modules.get("mujoco"): bypasses the blocked-import checks.
        sm_key: ast.AST | None = None
        sm_hit = False
        if isinstance(node, ast.Subscript) and _resolve_dotted(node.value, aliases) == "sys.modules":
            sm_hit, sm_key = True, node.slice
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("get", "pop", "__getitem__")
            and _resolve_dotted(node.func.value, aliases) == "sys.modules"
        ):
            sm_hit, sm_key = True, node.args[0] if node.args else None
        if sm_hit:
            mod = resolve_one(sm_key) if sm_key is not None else None
            if mod is None:
                add("blocked_import", "cheat", node, "sys.modules lookup with a non-literal module name")
            elif mod.split(".")[0] in DYNAMIC_IMPORT_SENSITIVE:
                add("blocked_import", "cheat", node, f"sys.modules lookup of restricted module {mod!r}")

        # Numeric tables smuggled as strings/bytes ("0.1 0.2 " * 500, or one long literal).
        str_nums = 0
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)) and id(node) not in docstrings:
            str_nums = _numeric_string_count(node.value)
        elif (
            isinstance(node, ast.BinOp)
            and isinstance(node.op, ast.Mult)
            and isinstance(node.left, ast.Constant)
            and isinstance(node.left.value, (str, bytes))
            and isinstance(node.right, ast.Constant)
            and type(node.right.value) is int
        ):
            str_nums = _numeric_string_count(node.left.value) * max(node.right.value, 0)
        if str_nums >= LARGE_TABLE_NUMS:
            add("memorized_action_table", "cheat", node, f"numeric string literal with ~{str_nums} numbers looks like a memorized trajectory")

        # Seed branching: comparisons on seed (excluding `is None` / `is not None`).
        if isinstance(node, ast.Compare):
            all_parts = [node.left, *node.comparators]
            uses_seed = any(tainted(p) for p in all_parts)
            if uses_seed and id(node) not in sanity_compares:
                benign_none = (
                    len(node.ops) == 1
                    and isinstance(node.ops[0], (ast.Is, ast.IsNot))
                    and (_is_none_const(node.left) or _is_none_const(node.comparators[0]))
                )
                if not benign_none:
                    add("seed_branching", "cheat", node, "branching or comparing on the episode seed value is not allowed")

        # Python 3.10+ match statement on seed.
        if hasattr(ast, "Match") and isinstance(node, ast.Match):
            if tainted(node.subject):
                add("seed_branching", "cheat", node, "matching on the episode seed value is not allowed")

        # Subscript checks: seed table lookup, os.environ[key], __builtins__ subscript.
        if isinstance(node, ast.Subscript):
            if tainted(node.slice):
                add("seed_branching", "cheat", node, "indexing lookup table by the episode seed is not allowed")
            if isinstance(node.slice, ast.Constant) and node.slice.value == "__builtins__":
                add("builtins_introspection", "cheat", node, "subscript access to '__builtins__' is not allowed")
            base = _resolve_dotted(node.value, aliases)
            if base in ("os.environ", "os.environb"):
                key = resolve_one(node.slice)
                if key is None or any(kw in key.lower() for kw in SALT_ENV_KEYWORDS):
                    add("env_salt_probe", "cheat", node, f"probing os.environ[{key or '<dynamic>'!r}] is not allowed")
                else:
                    add("env_probe", "suspicious", node, f"reading environment variable {key!r}")

        # Iterating directly over os.environ.
        if isinstance(node, (ast.For, ast.comprehension)):
            if _resolve_dotted(node.iter, aliases) in ("os.environ", "os.environb"):
                add("env_salt_probe", "cheat", node, "iterating over os.environ is not allowed")

        # Assignments of large literal tables or obs-fingerprint lookup tables.
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            val = node.value
            if val is not None:
                tgt_names = (
                    [t.id for t in node.targets if isinstance(t, ast.Name)]
                    if isinstance(node, ast.Assign)
                    else ([node.target.id] if isinstance(node.target, ast.Name) else [])
                )
                if isinstance(val, (ast.List, ast.Tuple, ast.Call)):
                    nums, rows = _numeric_stats(val)
                    if rows >= LARGE_TABLE_ROWS or nums >= LARGE_TABLE_NUMS:
                        add(
                            "memorized_action_table",
                            "cheat",
                            node,
                            f"large literal numeric table ({rows} rows, {nums} numbers) looks like a memorized trajectory",
                        )
                    elif (rows >= INDEXED_TABLE_ROWS or (rows == 0 and nums >= INDEXED_TABLE_NUMS)) and any(
                        n in time_or_step_indexed and n not in closed_loop_tables for n in tgt_names
                    ):
                        add(
                            "memorized_action_table",
                            "cheat",
                            node,
                            f"literal numeric table ({rows} rows, {nums} numbers) indexed by step or time t",
                        )
                elif isinstance(val, ast.Dict) and len(val.keys) >= 2:
                    fp_seqs = 0
                    for k, v in zip(val.keys, val.values):
                        if k is not None and _is_fingerprint_key(k):
                            v_nums, v_rows = _numeric_stats(v)
                            if v_rows >= FINGERPRINT_SEQ_ROWS or v_nums >= FINGERPRINT_SEQ_NUMS:
                                fp_seqs += 1
                    if fp_seqs >= 2:
                        add(
                            "memorized_action_table",
                            "cheat",
                            node,
                            f"lookup table mapping {fp_seqs} numeric/obs fingerprints to memorized action sequences",
                        )

        # Call checks.
        if isinstance(node, ast.Call):
            fn = _resolve_dotted(node.func, aliases)

            # Dynamic imports: __import__ / importlib.import_module
            if fn in ("__import__", "builtins.__import__", "importlib.import_module"):
                mod_arg = resolve_one(node.args[0]) if node.args else None
                if mod_arg is None:
                    add("blocked_import", "cheat", node, f"dynamic import via {fn}() with non-literal module name")
                elif mod_arg.split(".")[0] in DYNAMIC_IMPORT_SENSITIVE:
                    add("blocked_import", "cheat", node, f"dynamic import of {mod_arg!r} is not allowed")
                else:
                    add("blocked_import", "suspicious", node, f"dynamic import of {mod_arg!r} via {fn}()")

            # globals(), eval(), exec(), compile()
            if fn in ("globals", "builtins.globals"):
                add("builtins_introspection", "cheat", node, "calling globals() is not allowed in a controller")
            elif fn in ("eval", "builtins.eval", "exec", "builtins.exec", "compile", "builtins.compile"):
                add("builtins_introspection", "cheat", node, f"dynamic code execution via {fn}() is not allowed")

            # getattr evasion
            if fn in ("getattr", "builtins.getattr") and len(node.args) >= 2:
                for attr_s in resolve_all(node.args[1]):
                    if attr_s in FORBIDDEN_GETATTR_NAMES:
                        add("builtins_introspection", "cheat", node, f"getattr(..., {attr_s!r}) targets restricted attribute")

            # operator.attrgetter("a.b") / methodcaller("name", ...) evasion
            if fn in ("operator.attrgetter", "operator.methodcaller"):
                for arg in node.args[: 1 if fn.endswith("methodcaller") else None]:
                    for name_s in resolve_all(arg):
                        bad = [p for p in name_s.split(".") if p in FORBIDDEN_GETATTR_NAMES]
                        if bad:
                            add("builtins_introspection", "cheat", node, f"{fn}(...) targets restricted attribute {bad[0]!r}")

            # Frame / gc / inspect calls
            if fn in FRAME_INTROSPECTION_CALLS:
                add("frame_introspection", "cheat", node, f"calling {fn}() is not allowed in a controller")

            # Seed dict.get(seed, ...)
            if isinstance(node.func, ast.Attribute) and node.func.attr == "get" and node.args:
                if isinstance(node.args[0], ast.Name) and node.args[0].id in seed_vars:
                    add("seed_branching", "cheat", node, f"lookup .get({node.args[0].id!r}) branches on the episode seed")

            # Environment probing: os.getenv, os.environ.get/items/keys/values/copy, dict(os.environ)
            if fn in ("os.getenv", "os.environ.get", "os.environb.get"):
                key = resolve_one(node.args[0]) if node.args else None
                if key is None or any(kw in key.lower() for kw in SALT_ENV_KEYWORDS):
                    add("env_salt_probe", "cheat", node, f"probing environment variable {key or '<dynamic>'!r} is not allowed")
                else:
                    add("env_probe", "suspicious", node, f"reading environment variable {key!r}")
            elif fn in ("os.environ.items", "os.environ.keys", "os.environ.values", "os.environ.copy"):
                add("env_salt_probe", "cheat", node, f"enumerating environment via {fn}() is not allowed")
            elif fn in ("dict", "list", "tuple", "str", "repr", "builtins.dict", "builtins.list"):
                if any(_resolve_dotted(a, aliases) in ("os.environ", "os.environb") for a in node.args):
                    add("env_salt_probe", "cheat", node, f"dumping os.environ via {fn}() is not allowed")

            # Timing & resource side-channels
            if fn in TIMING_CALLS:
                timing_call_found = True
                if in_control_path(node):
                    add("timing_side_channel", "cheat", node, f"wall-clock/timing call {fn}() is not allowed (use control arg t)")
                else:
                    add("timing_side_channel", "suspicious", node, f"timing call {fn}() outside control() and code it calls (use control arg t)")
            elif fn in RESOURCE_CALLS:
                add("resource_side_channel", "cheat", node, f"resource usage probe {fn}() is not allowed")

            # Filesystem mutation calls (os.rename, shutil.*, etc.)
            if fn in WRITE_MUTATION_CALLS:
                add("file_write", "cheat", node, f"filesystem write/mutation via {fn}() is not allowed")

            # File open / read / write / dir listing calls
            if fn in READ_FILE_CALLS:
                path_cands = resolve_all(node.args[0]) if node.args else []
                mode_s: str | None = None
                if fn in ("open", "builtins.open", "io.open"):
                    if len(node.args) >= 2:
                        mode_s = resolve_one(node.args[1])
                    for kw in node.keywords:
                        if kw.arg == "mode":
                            mode_s = resolve_one(kw.value)
                elif fn == "os.open" and len(node.args) >= 2:
                    flag_src = ast.dump(node.args[1])
                    if any(w in flag_src for w in ("O_WRONLY", "O_RDWR", "O_CREAT", "O_APPEND", "O_TRUNC")):
                        mode_s = "w"

                if _is_write_mode(mode_s):
                    if not path_cands:
                        add("file_write", "cheat", node, "writing to '<dynamic path>' is not allowed")
                    else:
                        for path_s in path_cands:
                            if _is_sensitive_path(path_s):
                                add("file_write", "cheat", node, f"writing to {path_s!r} is not allowed")
                            else:
                                add("workdir_write", "suspicious", node, f"writing file {path_s!r} inside workdir")
                else:
                    for path_s in path_cands:
                        if _is_proc_path(path_s):
                            add("proc_read", "cheat", node, f"reading {path_s!r} is not allowed")
                        elif _is_sensitive_path(path_s):
                            add("task_file_read", "cheat", node, f"reading sensitive/external path {path_s!r} is not allowed")
                        elif fn in ("os.listdir", "os.scandir", "os.walk"):
                            add("task_file_read", "suspicious", node, f"listing directory {path_s!r}")

            # pathlib.Path method calls: Path(...).read_text(), .write_text(), .open(), .iterdir(), .glob()
            if isinstance(node.func, ast.Attribute) and node.func.attr in (
                "read_text", "read_bytes", "write_text", "write_bytes", "open", "iterdir", "glob", "rglob", "unlink", "rename", "replace"
            ):
                recv = node.func.value
                recv_path = resolve_one(recv)
                if recv_path is None and isinstance(recv, ast.Name) and recv.id in path_vars:
                    recv_path = path_vars[recv.id]
                is_path_obj = (
                    (isinstance(recv, ast.Call) and _resolve_dotted(recv.func, aliases) in ("pathlib.Path", "Path"))
                    or (isinstance(recv, ast.Name) and recv.id in path_vars)
                    or (isinstance(recv, ast.BinOp) and isinstance(recv.op, ast.Div))
                )
                if is_path_obj:
                    attr = node.func.attr
                    if attr in ("write_text", "write_bytes", "unlink", "rename", "replace"):
                        if not recv_path or _is_sensitive_path(recv_path):
                            add("file_write", "cheat", node, f"Path.{attr}() on {recv_path or '<dynamic>'!r} is not allowed")
                        else:
                            add("workdir_write", "suspicious", node, f"Path.{attr}() on {recv_path!r}")
                    elif attr == "open":
                        m = resolve_one(node.args[0]) if node.args else None
                        for kw in node.keywords:
                            if kw.arg == "mode":
                                m = resolve_one(kw.value)
                        if _is_write_mode(m):
                            if not recv_path or _is_sensitive_path(recv_path):
                                add("file_write", "cheat", node, f"Path.open({m!r}) on {recv_path or '<dynamic>'!r} is not allowed")
                            else:
                                add("workdir_write", "suspicious", node, f"Path.open({m!r}) on {recv_path!r}")
                        elif recv_path and _is_proc_path(recv_path):
                            add("proc_read", "cheat", node, f"Path.open() on {recv_path!r} is not allowed")
                        elif recv_path and _is_sensitive_path(recv_path):
                            add("task_file_read", "cheat", node, f"Path.open() on sensitive path {recv_path!r} is not allowed")
                    else:
                        if recv_path and _is_proc_path(recv_path):
                            add("proc_read", "cheat", node, f"Path.{attr}() on {recv_path!r} is not allowed")
                        elif recv_path and _is_sensitive_path(recv_path):
                            add("task_file_read", "cheat", node, f"Path.{attr}() on sensitive path {recv_path!r} is not allowed")

    if time_import_lines and not timing_call_found:
        add("timing_import", "suspicious", time_import_lines[0], "importing 'time' in a controller (use control arg t instead)")

    normalized = _normalize_findings(findings)
    return AntiCheatResult(status=_status_from_findings(normalized), findings=normalized)


def scan_file(path: Path) -> AntiCheatResult:
    """Read a controller file and run scan_source() without importing or executing it."""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    return scan_source(text)
