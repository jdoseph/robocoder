"""Which coding CLIs of this computer can run a task: installed, signed in, and how to get there (`GET /api/cli-agents`).

Every command is a constant in CLIS; a request can only name an id from it. A check runs `<cli> --version` and the CLI's own
status command, or looks whether a credential file or variable is there. Of what a CLI prints only a version number is kept;
credential files are not opened. The CLIs get the same environment as in a run, so that both see the same login.
Sources, read 2026-12-29: https://code.claude.com/docs/en/cli-reference and /setup, https://learn.chatgpt.com/docs/developer-commands?surface=cli,
https://github.com/openai/codex, https://antigravity.google/docs/install/?tab=cli, https://geminicli.com/docs/get-started/authentication/,
https://github.com/google-gemini/gemini-cli, https://aider.chat/docs/install.html. Cursor's CLI docs are no longer online: its sign-in is not checked."""
from __future__ import annotations

import atexit
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from robocoder.agents.agy import AGY_ENV_ALLOW
from robocoder.agents.base import filtered_env
from robocoder.agents.claude import CLAUDE_ENV_ALLOW
from robocoder.agents.grok import GROK_ENV_ALLOW, login_file
from robocoder.agents.generic import load_all

TTL_S = 30.0
PROBE_TIMEOUT_S = 10.0
LOGIN_TIMEOUT_S = 600.0
MAX_OUTPUT = 4096
_VERSION = re.compile(r"(?<![\w.])\d+(?:\.\d+)+(?:-[0-9a-f]{7})?(?![\w.])")
# What a login needs to open the user's browser, on top of what a run gets.
LOGIN_ENV = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "XDG_CURRENT_DESKTOP", "DBUS_SESSION_BUS_ADDRESS", "BROWSER")


@dataclass(frozen=True)
class Cli:
    id: str  # the agent's name in a run request
    name: str
    binary: str
    install: str
    status: tuple[str, ...] = ()  # exits with 0 when signed in, 1 when not
    status_since: tuple[int, ...] = ()  # an older version could take the words as a prompt, so it is not asked
    login: tuple[str, ...] = ()  # opens the browser by itself; empty when it needs a terminal
    login_command: str | None = None
    login_hint: str | None = None
    signed_out: str = "installed, not signed in"
    credentials: str = ""  # below $HOME; being there counts as signed in
    env_keys: tuple[str, ...] = ()  # one of these variables with a value counts as signed in
    env_allow: tuple[str, ...] | None = None  # None: from agents/<id>.toml


CLIS = (
    Cli("claude", "Claude Code", "claude", "curl -fsSL https://claude.ai/install.sh | bash", status=("auth", "status"), status_since=(2, 1, 41),
        login=("auth", "login"), login_command="claude auth login", credentials=".claude/.credentials.json", env_allow=CLAUDE_ENV_ALLOW),
    Cli("codex", "Codex", "codex", "npm install -g @openai/codex", status=("login", "status"), login=("login",), login_command="codex login",
        env_keys=("CODEX_API_KEY",)),
    Cli("agy", "Antigravity CLI", "agy", "curl -fsSL https://antigravity.google/cli/install.sh | bash", status=("login", "--status"),
        status_since=(1, 5, 28), login=("login",), login_command="agy login", env_allow=AGY_ENV_ALLOW),
    Cli("grok", "Grok Build", "grok", "curl -fsSL https://x.ai/cli/install.sh | bash", login=("login",), login_command="grok login",
        credentials=".grok/auth.json", env_allow=GROK_ENV_ALLOW),
    Cli("gemini", "Gemini CLI", "gemini", "npm install -g @google/gemini-cli", login_command="gemini",
        login_hint="Then choose Sign in with Google. A free or personal Google account needs Antigravity CLI instead.",
        credentials=".gemini/oauth_creds.json", env_keys=("GEMINI_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI")),
    Cli("cursor", "Cursor CLI", "cursor-agent", "curl https://cursor.com/install -fsS | bash", login_command="cursor-agent login",
        env_keys=("CURSOR_API_KEY",)),
    Cli("aider", "Aider", "aider", "python -m pip install aider-install && aider-install", signed_out="installed, no API key set",
        login_hint="Aider has no sign-in. Set one of OPENAI_API_KEY, ANTHROPIC_API_KEY, GEMINI_API_KEY, DEEPSEEK_API_KEY or OPENROUTER_API_KEY, then start robocoder serve again.",
        env_keys=("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "DEEPSEEK_API_KEY", "OPENROUTER_API_KEY")),
)
BY_ID = {cli.id: cli for cli in CLIS}


class LoginRefused(Exception):
    """The text is for the page."""


def _kill(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _run(argv: list[str], env: dict[str, str]) -> tuple[int | None, str]:
    """(exit code, start of stdout); None when it could not run or took too long."""
    with tempfile.TemporaryFile() as out:  # not a pipe: a helper that outlives the CLI would keep it open
        try:
            proc = subprocess.Popen(argv, env=env, cwd=Path.home(), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            return None, ""
        try:
            code = proc.wait(PROBE_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            code = None
        _kill(proc)  # nothing that it started in the background stays
        proc.wait()
        out.seek(0)
        return code, out.read(MAX_OUTPUT).decode("utf-8", errors="replace")


def _browser_here() -> bool:
    """Can a program started by this server show a browser to the user? Not over SSH and not without a display."""
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        return False
    return sys.platform == "darwin" or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _offered() -> list[tuple[Cli, tuple[str, ...]]]:
    """The CLIs that a run can start, with the variables they may read. An agents/*.toml that is gone or starts another program has no card."""
    configs, _ = load_all()
    out = []
    for cli in CLIS:
        if cli.env_allow is not None:
            out.append((cli, cli.env_allow))
        elif cli.id in configs and configs[cli.id].binary == cli.binary:
            out.append((cli, configs[cli.id].env))
    return out


def _signed_in(cli: Cli, path: str, version: str | None, env: dict[str, str]) -> bool | None:
    if any(env.get(k) for k in cli.env_keys):
        return True
    known = tuple(int(n) for n in version.split("-")[0].split(".")) if version else ()
    if cli.status and known >= cli.status_since:
        return {0: True, 1: False}.get(_run([path, *cli.status], env)[0])
    if cli.credentials:
        if (login_file() if cli.id == "grok" else Path.home() / cli.credentials).is_file():
            return True
        return None if cli.status and sys.platform == "darwin" else False  # Claude Code uses the macOS Keychain
    if cli.login_command or (Path.home() / ".aider.conf.yml").is_file():  # Aider's keys can be in there; it is not read
        return None
    return False


def probe(cli: Cli, env_allow: tuple[str, ...]) -> dict[str, Any]:
    env = filtered_env(env_allow, Path.home())
    path, version = shutil.which(cli.binary), None
    if path is None:
        state, status = "not_installed", "not installed"
    else:
        path = os.path.abspath(path)
        found = _VERSION.search(_run([path, "--version"], env)[1])
        version = found.group(0) if found else None
        signed_in = _signed_in(cli, path, version, env)
        state, status = {True: ("ready", "signed in, ready"), False: ("signed_out", cli.signed_out),
                         None: ("unknown", "installed, sign-in could not be checked")}[signed_in]
    return {"id": cli.id, "name": cli.name, "state": state, "status": status, "version": version,
            "can_login": state == "signed_out" and bool(cli.login) and _browser_here(),
            "login_command": cli.login_command, "login_hint": cli.login_hint, "install_command": cli.install}


class Detector:
    """One per server. Keeps the answers for TTL_S and the logins that it started."""

    def __init__(self) -> None:
        self._lock = threading.Lock()  # one check at a time; also guards the fields below
        self._rows: list[dict[str, Any]] = []
        self._until = 0.0
        self._logins: dict[str, subprocess.Popen] = {}
        self._exit_hook = False

    def _check_locked(self) -> None:
        offered = _offered()
        with ThreadPoolExecutor(len(offered)) as pool:
            self._rows = list(pool.map(lambda c: probe(*c), offered))
        self._until = time.monotonic() + TTL_S

    def _payload_locked(self) -> dict[str, Any]:
        return {"agents": [{**row, "signing_in": row["id"] in self._logins} for row in self._rows]}

    def payload(self, refresh: bool = False) -> dict[str, Any]:
        with self._lock:
            if refresh or time.monotonic() >= self._until:
                self._check_locked()
            return self._payload_locked()

    def login(self, name: str) -> dict[str, Any]:
        """Starts the CLI's own login, which opens the browser. Never for a CLI that is signed in: that login is left alone."""
        with self._lock:
            if name in self._logins:
                raise LoginRefused("The sign-in is already open. Finish it in the browser.")
            self._check_locked()
            row = next((r for r in self._rows if r["id"] == name), None)
            if row is None or not row["can_login"]:
                raise LoginRefused("This sign-in cannot be started from here. Check again, or run the command in a terminal.")
            cli = BY_ID[name]
            env = filtered_env((*dict((c.id, allow) for c, allow in _offered())[name], *LOGIN_ENV), Path.home())
            path = shutil.which(cli.binary)
            try:
                # stdin stays open: at its end a CLI that also takes a pasted code could give up. What it prints is dropped, as it can have a sign-in link.
                proc = subprocess.Popen([os.path.abspath(path or cli.binary), *cli.login], env=env, cwd=Path.home(), stdin=subprocess.PIPE,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            except OSError:
                raise LoginRefused("The sign-in did not start. Run the command in a terminal.") from None
            self._logins[name] = proc
            if not self._exit_hook:
                self._exit_hook = True
                atexit.register(self.close)
            threading.Thread(target=self._wait, args=(name, proc), name=f"login-{name}", daemon=True).start()
            return self._payload_locked()

    def _wait(self, name: str, proc: subprocess.Popen) -> None:
        try:
            proc.wait(LOGIN_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            _kill(proc)
            proc.wait()
        proc.stdin.close()
        with self._lock:
            self._logins.pop(name, None)
            self._until = 0.0  # the next answer is a new check

    def close(self) -> None:
        for proc in list(self._logins.values()):
            _kill(proc)
