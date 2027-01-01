"""Config-driven adapter: any headless coding CLI described by one TOML file in agents/*.toml."""
from __future__ import annotations

import json
import math
import os
import re
import tomllib
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from robocoder.egress import hosts_for
from robocoder.sandbox import resolve_jail_mode
from robocoder.seatbelt import SERVICES
from robocoder.agents.base import BUILTIN_AGENT_NAMES, STDERR_MARK, AgentCallResult, run_cli_ex
from robocoder.agents.claude import parse_result as parse_claude_result

AGENTS_DIR_ENV = "ROBOCODER_AGENTS_DIR"
PROMPT_VIA = ("arg", "stdin", "file")
USAGE_FORMATS = ("none", "claude-json", "codex-jsonl", "gemini-json")
PROMPT_FILE_NAME = ".robocoder_prompt.txt"
MODEL_ARGS_MARKER = "{model_args}"
DEFAULT_TIMEOUT = 600.0

_TOP_KEYS = {
    "name", "description", "docs_url", "binary", "command", "prompt_via", "model_args",
    "default_model", "timeout", "env", "jail", "egress", "rate_limit", "output",
}
_JAIL_KEYS = {"ro_binds", "rw_binds", "mac_services", "mac_swap"}
_EGRESS_KEYS = {"hosts"}
_RATE_KEYS = {"patterns", "exit_codes"}
_OUTPUT_KEYS = {"usage_format", "model_regex", "model_json_path"}
_COMMAND_PLACEHOLDERS = {"prompt", "prompt_file", "workdir", "model"}
_MODEL_ARG_PLACEHOLDERS = {"model", "workdir"}
_PLACEHOLDER = re.compile(r"\{(\w+)\}")
_EGRESS_HOST = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?(:\d{1,5})?\Z")
_NAME = re.compile(r"[a-z][a-z0-9_-]*\Z")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_STDERR_MARK = STDERR_MARK
ROBOCODER_MARK = "--- robocoder:"
TIMEOUT_MARK = "\n--- timed out"
NO_FORMAT_SCAN_BYTES = 4096  # usage_format = none: only the tail of the log is scanned for limit signatures
LIMIT_WINDOW_BYTES = 16384  # hard cap on text any limit regex sees
MAX_UNBOUNDED_REPEATS = 2
MODEL_SEARCH_BYTES = 1 << 20


class AgentConfigError(ValueError):
    """An agents/*.toml file is invalid."""


@dataclass(frozen=True)
class AgentConfig:
    name: str
    description: str
    docs_url: str
    binary: str
    command: tuple[str, ...]
    prompt_via: str = "arg"
    model_args: tuple[str, ...] = ()
    default_model: str = ""
    timeout: float = DEFAULT_TIMEOUT
    env: tuple[str, ...] = ()
    ro_binds: tuple[str, ...] = ()
    rw_binds: tuple[str, ...] = ()
    mac_services: tuple[str, ...] = ()
    mac_swap: tuple[str, ...] = ()
    egress_hosts: tuple[str, ...] = ()
    limit_patterns: tuple[str, ...] = ()
    limit_exit_codes: tuple[int, ...] = ()
    usage_format: str = "none"
    model_regex: str = ""
    model_json_path: str = ""
    source: Path | None = field(default=None, compare=False)


# ---------------------------------------------------------------- validation


def _check_keys(table: dict[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise AgentConfigError(f"unknown key(s) in {where}: {', '.join(unknown)} (allowed: {', '.join(sorted(allowed))})")


def _str(table: dict[str, Any], key: str, where: str, *, required: bool = False, default: str = "") -> str:
    if key not in table:
        if required:
            raise AgentConfigError(f"missing required key {key!r} in {where}")
        return default
    value = table[key]
    if not isinstance(value, str) or (required and not value.strip()):
        raise AgentConfigError(f"{key!r} in {where} must be a non-empty string" if required else f"{key!r} in {where} must be a string")
    return value


def _str_list(table: dict[str, Any], key: str, where: str, *, required: bool = False) -> tuple[str, ...]:
    if key not in table:
        if required:
            raise AgentConfigError(f"missing required key {key!r} in {where}")
        return ()
    value = table[key]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise AgentConfigError(f"{key!r} in {where} must be a list of strings")
    return tuple(value)


def _sub(table: dict[str, Any], key: str, allowed: set[str]) -> dict[str, Any]:
    sub = table.get(key, {})
    if not isinstance(sub, dict):
        raise AgentConfigError(f"[{key}] must be a table")
    _check_keys(sub, allowed, f"[{key}]")
    return sub


def _placeholders(text: str) -> set[str]:
    return set(_PLACEHOLDER.findall(text))


def _repeat_risks(parsed: Any, in_unbounded: bool = False) -> tuple[bool, int]:
    """(has a nested unbounded repeat, number of unbounded repeats) in a parsed regex."""
    import re._constants as c  # noqa: PLC0415 (stdlib internals, py3.11+)

    nested, count = False, 0
    for op, av in parsed:
        subs: list[Any] = []
        unbounded = False
        if op in (c.MAX_REPEAT, c.MIN_REPEAT, c.POSSESSIVE_REPEAT):
            lo, hi, sub = av
            unbounded = hi == c.MAXREPEAT
            subs = [sub]
        elif op == c.SUBPATTERN:
            subs = [av[3]]
        elif op == c.BRANCH:
            subs = list(av[1])
        elif op in (c.ASSERT, c.ASSERT_NOT):
            subs = [av[1]]
        elif op == c.ATOMIC_GROUP:
            subs = [av]
        elif op == c.GROUPREF_EXISTS:
            subs = [x for x in av[1:] if x is not None]
        if unbounded:
            if in_unbounded:
                nested = True
            count += 1
        for sub in subs:
            n, k = _repeat_risks(sub, in_unbounded or unbounded)
            nested, count = nested or n, count + k
    return nested, count


@cache
def regex_problem(pat: str, limit_repeats: bool = True) -> str | None:
    """Why pat is not acceptable (invalid, nested unbounded repeat, too many unbounded repeats), else None."""
    try:
        re.compile(pat)
        import re._parser as parser  # noqa: PLC0415

        parsed = parser.parse(pat, re.IGNORECASE)
    except re.error as exc:
        return f"is not a valid regex: {exc}"
    nested, count = _repeat_risks(parsed)
    if nested:
        return "has a nested unbounded repeat such as (a+)* and could backtrack catastrophically; simplify it or bound the repeats, e.g. {0,40}"
    if limit_repeats and count > MAX_UNBOUNDED_REPEATS:
        return (
            f"has {count} unbounded repeats (+, *, {{n,}}); at most {MAX_UNBOUNDED_REPEATS} are allowed because of "
            "backtracking cost; bound them, e.g. {0,40}"
        )
    return None


def _check_regex(pat: str, where: str, *, limit_repeats: bool = True) -> None:
    problem = regex_problem(pat, limit_repeats)
    if problem:
        raise AgentConfigError(f"{where} {problem}")


def parse_config(data: dict[str, Any], source: Path | None = None) -> AgentConfig:
    """Validates a parsed TOML document strictly. Raises AgentConfigError with a message naming the problem."""
    _check_keys(data, _TOP_KEYS, "top level")
    name = _str(data, "name", "top level", required=True)
    if not _NAME.match(name):
        raise AgentConfigError(f"name {name!r} must match [a-z][a-z0-9_-]* (no commas or spaces)")
    if name in BUILTIN_AGENT_NAMES:
        raise AgentConfigError(f"name {name!r} clashes with a built-in agent ({', '.join(BUILTIN_AGENT_NAMES)})")
    description = _str(data, "description", "top level", required=True)
    docs_url = _str(data, "docs_url", "top level", required=True)
    if not docs_url.startswith(("http://", "https://")):
        raise AgentConfigError(f"docs_url {docs_url!r} must be an http(s) URL")

    command = _str_list(data, "command", "top level", required=True)
    if not command or not command[0]:
        raise AgentConfigError("'command' must be a non-empty list whose first element is the binary")
    binary = _str(data, "binary", "top level", default=command[0]) or command[0]
    if binary != command[0]:
        raise AgentConfigError(f"binary {binary!r} must equal command[0] ({command[0]!r})")

    prompt_via = _str(data, "prompt_via", "top level", default="arg")
    if prompt_via not in PROMPT_VIA:
        raise AgentConfigError(f"prompt_via {prompt_via!r} must be one of {', '.join(PROMPT_VIA)}")

    model_args = _str_list(data, "model_args", "top level")
    default_model = _str(data, "default_model", "top level")

    used: set[str] = set()
    for i, element in enumerate(command):
        if element == MODEL_ARGS_MARKER:
            continue
        found = _placeholders(element)
        bad = found - _COMMAND_PLACEHOLDERS
        if bad:
            raise AgentConfigError(f"unknown placeholder(s) in command[{i}]: {', '.join('{' + b + '}' for b in sorted(bad))}")
        used |= found
    if command[1:].count(MODEL_ARGS_MARKER) > 1:
        raise AgentConfigError(f"{MODEL_ARGS_MARKER} may appear at most once in command")
    if MODEL_ARGS_MARKER in command[:1]:
        raise AgentConfigError(f"{MODEL_ARGS_MARKER} cannot be the binary")
    if prompt_via == "arg" and "prompt" not in used:
        raise AgentConfigError("prompt_via = \"arg\" requires a {prompt} placeholder in command")
    if prompt_via == "file" and "prompt_file" not in used:
        raise AgentConfigError("prompt_via = \"file\" requires a {prompt_file} placeholder in command")
    if prompt_via != "arg" and "prompt" in used:
        raise AgentConfigError(f"{{prompt}} in command is only valid with prompt_via = \"arg\" (got {prompt_via!r})")
    if prompt_via != "file" and "prompt_file" in used:
        raise AgentConfigError("{prompt_file} in command is only valid with prompt_via = \"file\"")
    if "model" in used and not default_model:
        raise AgentConfigError("{model} in command requires default_model (used when --model is default)")
    for i, element in enumerate(model_args):
        bad = _placeholders(element) - _MODEL_ARG_PLACEHOLDERS
        if bad:
            raise AgentConfigError(f"unknown placeholder(s) in model_args[{i}]: {', '.join('{' + b + '}' for b in sorted(bad))}")
    if model_args and not any("{model}" in e for e in model_args):
        raise AgentConfigError("model_args must contain a {model} placeholder")

    timeout = data.get("timeout", DEFAULT_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise AgentConfigError("'timeout' must be a finite positive number of seconds")

    env = _str_list(data, "env", "top level")
    for var in env:
        if not _ENV_NAME.match(var):
            raise AgentConfigError(f"env entry {var!r} must be a variable NAME only (never put values in config files)")

    jail = _sub(data, "jail", _JAIL_KEYS)
    binds: dict[str, tuple[str, ...]] = {}
    for key in ("ro_binds", "rw_binds"):
        paths = _str_list(jail, key, "[jail]")
        for p in paths:
            pp = Path(p)
            normal = os.path.normpath(p) if p.strip() else ""
            if (
                pp.is_absolute() or ".." in pp.parts or not p.strip() or p.startswith("~")
                or normal in ("", ".") or not Path(normal).parts or normal.startswith("..")
            ):
                raise AgentConfigError(
                    f"[jail] {key} entry {p!r} must be a path relative to $HOME, inside it (no '.', '~', '..' or empty path: "
                    "that would expose all of $HOME)"
                )
        binds[key] = paths
    mac_services = _str_list(jail, "mac_services", "[jail]")
    if unknown := [m for m in mac_services if m not in SERVICES]:
        raise AgentConfigError(f"[jail] mac_services entry {unknown[0]!r} must be one of {', '.join(SERVICES)}")
    mac_swap = _str_list(jail, "mac_swap", "[jail]")
    if mac_swap and (len(mac_swap) != 2 or mac_swap[0] not in data.get("command", ())):
        raise AgentConfigError("[jail] mac_swap must be an element of 'command' and what replaces it in the macOS jail")

    egress_hosts = _str_list(_sub(data, "egress", _EGRESS_KEYS), "hosts", "[egress]")
    for h in egress_hosts:
        if not _EGRESS_HOST.match(h):
            raise AgentConfigError(f"[egress] hosts entry {h!r} must be a hostname with optional :port (no scheme, path or wildcard)")

    rate = _sub(data, "rate_limit", _RATE_KEYS)
    patterns = _str_list(rate, "patterns", "[rate_limit]")
    for pat in patterns:
        _check_regex(pat, f"[rate_limit] pattern {pat!r}")
    codes = rate.get("exit_codes", [])
    if not isinstance(codes, list) or not all(isinstance(c, int) and not isinstance(c, bool) and c != 0 for c in codes):
        raise AgentConfigError("[rate_limit] exit_codes must be a list of nonzero integers")

    output = _sub(data, "output", _OUTPUT_KEYS)
    usage_format = _str(output, "usage_format", "[output]", default="none")
    if usage_format not in USAGE_FORMATS:
        raise AgentConfigError(f"usage_format {usage_format!r} must be one of {', '.join(USAGE_FORMATS)}")
    model_regex = _str(output, "model_regex", "[output]")
    if model_regex:
        _check_regex(model_regex, "[output] model_regex", limit_repeats=False)  # literal-separated, run once per call
    model_json_path = _str(output, "model_json_path", "[output]")

    return AgentConfig(
        name=name, description=description, docs_url=docs_url, binary=binary, command=command,
        prompt_via=prompt_via, model_args=model_args, default_model=default_model, timeout=float(timeout),
        env=env, ro_binds=binds["ro_binds"], rw_binds=binds["rw_binds"], mac_services=tuple(mac_services), mac_swap=mac_swap, egress_hosts=tuple(egress_hosts), limit_patterns=patterns,
        limit_exit_codes=tuple(codes), usage_format=usage_format, model_regex=model_regex,
        model_json_path=model_json_path, source=source,
    )


def load_config_file(path: Path) -> AgentConfig:
    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise AgentConfigError(f"{path}: invalid TOML: {exc}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise AgentConfigError(f"{path}: cannot read: {exc}") from exc
    try:
        return parse_config(data, Path(path))
    except AgentConfigError as exc:
        raise AgentConfigError(f"{path}: {exc}") from exc


def agents_dir() -> Path:
    override = os.environ.get(AGENTS_DIR_ENV)
    return Path(override) if override else Path(__file__).resolve().parents[2] / "agents"


def load_all(directory: Path | None = None) -> tuple[dict[str, AgentConfig], list[tuple[Path, str]]]:
    """Loads every *.toml in the agents directory. Returns (configs by name, [(path, error)] for invalid files)."""
    directory = Path(directory) if directory is not None else agents_dir()
    configs: dict[str, AgentConfig] = {}
    problems: list[tuple[Path, str]] = []
    if not directory.is_dir():
        return configs, problems
    for path in sorted(directory.glob("*.toml")):
        try:
            cfg = load_config_file(path)
        except AgentConfigError as exc:
            problems.append((path, str(exc)))
            continue
        if cfg.name in configs:
            problems.append((path, f"{path}: duplicate agent name {cfg.name!r} (also in {configs[cfg.name].source})"))
            continue
        configs[cfg.name] = cfg
    return configs, problems


# ------------------------------------------------------------------- parsers


def _stdout_part(text: str) -> str:
    return text.split(_STDERR_MARK)[0]


def _json_documents(text: str) -> list[Any]:
    """The whole text as one JSON document, else each parseable line (JSONL)."""
    text = text.strip()
    try:
        return [json.loads(text)]
    except ValueError:
        pass
    docs: list[Any] = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(("{", "[")):
            try:
                docs.append(json.loads(line))
            except ValueError:
                continue
    if not docs and "{" in text:  # JSON preceded by banner text
        try:
            docs.append(json.loads(text[text.index("{"):]))
        except ValueError:
            pass
    return docs


def _to_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _usage_codex(text: str) -> tuple[int | None, int | None, float | None]:
    """Sums `turn.completed` events of `codex exec --json`; cost is not reported by the CLI."""
    inputs = outputs = 0
    seen = False
    for doc in _json_documents(_stdout_part(text)):
        if isinstance(doc, dict) and doc.get("type") == "turn.completed" and isinstance(doc.get("usage"), dict):
            seen = True
            inputs += _to_int(doc["usage"].get("input_tokens"))
            outputs += _to_int(doc["usage"].get("output_tokens"))
    return (inputs, outputs, None) if seen else (None, None, None)


def _usage_gemini(text: str) -> tuple[int | None, int | None, float | None]:
    """Sums stats.models.*.tokens.{prompt,candidates} of `gemini --output-format json`; cost is not reported."""
    for doc in _json_documents(_stdout_part(text)):
        stats = doc.get("stats") if isinstance(doc, dict) else None
        models = stats.get("models") if isinstance(stats, dict) else None
        if isinstance(models, dict) and models:
            inputs = outputs = 0
            for entry in models.values():
                tokens = entry.get("tokens") if isinstance(entry, dict) else None
                if isinstance(tokens, dict):
                    inputs += _to_int(tokens.get("prompt"))
                    outputs += _to_int(tokens.get("candidates"))
            return inputs, outputs, None
    return None, None, None


def _error_texts(usage_format: str, stdout: str) -> list[str]:
    """Text of the known error fields of a machine-readable log (never model, tool or stats text)."""
    texts: list[str] = []
    for doc in _json_documents(stdout):
        if not isinstance(doc, dict):
            continue
        if usage_format == "codex-jsonl":
            if doc.get("type") == "error":
                texts.append(str(doc.get("message", "")))
            elif doc.get("type") == "turn.failed":
                err = doc.get("error")
                texts.append(str(err.get("message", "")) if isinstance(err, dict) else str(err or ""))
        elif usage_format == "gemini-json":
            if doc.get("error"):
                texts.append(json.dumps(doc["error"]) if isinstance(doc["error"], (dict, list)) else str(doc["error"]))
        elif usage_format == "claude-json":
            if doc.get("is_error"):
                texts.append(str(doc.get("result", "")))
                if doc.get("error"):
                    texts.append(str(doc["error"]))
    return texts


def limit_scan_text(usage_format: str, log: str) -> str:
    """The part of an agent log that may be scanned for rate/usage-limit signatures.

    Formats with structure: stderr, robocoder's own marker lines and the known error fields only. Format
    "none": the last NO_FORMAT_SCAN_BYTES of the whole log. Never the whole log for structured formats, so
    model reasoning, command output and token stats cannot look like a limit."""
    if usage_format == "none":
        return log[-NO_FORMAT_SCAN_BYTES:]
    stdout, sep, rest = log.partition(_STDERR_MARK)
    stderr = rest
    for stop in (TIMEOUT_MARK, "\n" + ROBOCODER_MARK):
        stderr = stderr.split(stop)[0]
    markers = [line for line in log.splitlines() if line.startswith(ROBOCODER_MARK)]
    parts = _error_texts(usage_format, stdout) + ([stderr] if sep else []) + markers
    return "\n".join(parts)[-LIMIT_WINDOW_BYTES:]


def parse_usage(usage_format: str, text: str) -> tuple[int | None, int | None, float | None]:
    """Extracts (input_tokens, output_tokens, cost_usd) from an agent log; (None, None, None) when unavailable."""
    if usage_format == "claude-json":
        return parse_claude_result(text)
    if usage_format == "codex-jsonl":
        return _usage_codex(text)
    if usage_format == "gemini-json":
        return _usage_gemini(text)
    return None, None, None


def _dig(doc: Any, path: str) -> Any:
    for part in path.split("."):
        if isinstance(doc, dict) and part in doc:
            doc = doc[part]
        elif isinstance(doc, list) and part.isdigit() and int(part) < len(doc):
            doc = doc[int(part)]
        else:
            return None
    return doc


def parse_model(text: str, model_json_path: str = "", model_regex: str = "") -> str | None:
    """Reads the model name the CLI reported: a dotted JSON path first, then a regex (group 1, else the match)."""
    if model_json_path:
        for doc in _json_documents(_stdout_part(text)):
            value = _dig(doc, model_json_path)
            if isinstance(value, str) and value:
                return value
    if model_regex:
        m = re.search(model_regex, text[:MODEL_SEARCH_BYTES])
        if m:
            return m.group(1) if m.groups() else m.group(0)
    return None


# --------------------------------------------------------------------- agent


class GenericAgent:
    """Runs the CLI described by an AgentConfig in the attempt workdir, inside the same jail as claude/agy."""

    def __init__(self, config: AgentConfig, model: str = "default", timeout: float | None = None, jail: str = "auto", egress: str = "allowlist") -> None:
        self.config = config
        self.name = config.name
        self.explicit_model = None if model == "default" else model
        self.model = model  # leaderboard / resume label: "default" unless --model was given
        self.command_model = self.explicit_model or config.default_model
        self.timeout = timeout if timeout is not None else config.timeout
        self.jail = jail
        self.egress = egress
        self.limit_patterns = config.limit_patterns
        self.env_allow = config.env

    def limit_text(self, log: str) -> str:
        return limit_scan_text(self.config.usage_format, log)

    def _sub(self, text: str, values: dict[str, str]) -> str:
        return _PLACEHOLDER.sub(lambda m: values.get(m.group(1), m.group(0)), text)

    def build_command(self, workdir: Path, prompt: str) -> tuple[list[str], str | None]:
        cfg = self.config
        values = {"prompt": prompt, "prompt_file": str(workdir / PROMPT_FILE_NAME), "workdir": str(workdir), "model": self.command_model}
        model_args = [self._sub(a, {"model": self.explicit_model, "workdir": str(workdir)}) for a in cfg.model_args] if (self.explicit_model and cfg.model_args) else []
        cmd: list[str] = []
        placed = False
        swap = cfg.mac_swap if cfg.mac_swap and resolve_jail_mode(self.jail) == "seatbelt" else ()
        for element in cfg.command:
            if swap and element == swap[0]:
                element = swap[1]
            if element == MODEL_ARGS_MARKER:
                cmd += model_args
                placed = True
            else:
                cmd.append(self._sub(element, values))
        if not placed:
            cmd += model_args
        return cmd, (prompt if cfg.prompt_via == "stdin" else None)

    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        cfg = self.config
        workdir = Path(workdir).resolve()
        if cfg.prompt_via == "file":
            (workdir / PROMPT_FILE_NAME).write_text(prompt, encoding="utf-8")
        cmd, stdin_text = self.build_command(workdir, prompt)
        home = Path.home()
        run = run_cli_ex(
            cmd, workdir, self.timeout, jail=self.jail,
            ro_binds=tuple(home / p for p in cfg.ro_binds), rw_binds=tuple(home / p for p in cfg.rw_binds),
            stdin_text=stdin_text, env_allow=cfg.env, egress_hosts=hosts_for(self), mac_services=cfg.mac_services,
        )
        out = run.output
        if run.returncode is not None and run.returncode in cfg.limit_exit_codes:
            out += f"\n{ROBOCODER_MARK} exit code {run.returncode} is configured as rate limited for agent {self.name} ---\n"
        log_path = workdir / "agent.log"
        log_path.write_text(out)
        self.detected_model = parse_model(out, cfg.model_json_path, cfg.model_regex)
        return AgentCallResult(run.ok, run.seconds, log_path, *parse_usage(cfg.usage_format, out), reported_model=self.detected_model,
                               failure=run.failure)

