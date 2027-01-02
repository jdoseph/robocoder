"""`robocoder serve`: one local web server for the viewer and (later) the run API. Slice 4 step 1: shell + guards.

Threat model (docs/design/playground.md): a web page in the user's browser must not be able to drive this server.
Guards, in order, on every request: exact Host allowlist (DNS rebinding), then for /api/*: Origin must be ours if
present; for mutating routes: exact Origin, application/json, per-process CSRF token, Content-Length cap. No CORS
headers are ever sent. Static files come only from web/, results/ and docs/ (no dotfiles, no symlinks out, no
backslash/NUL/".."). Errors carry fixed text and never echo request data; the access log has method, path (no query)
and status only. Runs: POST /api/runs (key only in the X-Api-Key header or, with use_env_keys, the server's
environment; one run at a time, up to 5 wait; the scripted demo and the CLI agents take no key; when non-loopback is
allowed, everything but one HTTP-LLM run of one task with a key in the header is refused with 403),
GET /api/runs (job list, loopback servers only), GET /api/runs/<id> (snapshot), GET /api/runs/<id>/events (SSE with Last-Event-ID),
GET /api/runs/<id>/clips/<n> (the MP4 or GIF of an attempt), GET /api/runs/<id>/outputs/<n> (what the model answered in it), POST /api/runs/<id>/cancel (X-Cancel-Token); see robocoder/runs.py.
POST /api/spec/check validates a custom task spec sent in the body (robocoder/webapi.py).
POST /api/spec/draft drafts such a spec from a plain-English goal; a named model
drafter is called with the request's X-Api-Key or, with use_env_keys, the server's key for it.
POST /api/spec/approve saves a checked spec in results/custom_specs, so that it can be run (loopback servers only).
POST /api/spec/preview checks such a spec and draws it; GET /api/spec/preview/<token>/<file> serves the three pictures.
A draft or preview whose client closes the connection is stopped, and its result is dropped.
POST /api/openrouter/connect starts OpenRouter's OAuth PKCE flow, GET /api/openrouter/callback ends it and stores the key on
this computer, POST /api/openrouter/disconnect deletes it (loopback servers only; robocoder/openrouter.py). An openrouter run
without a key in the header uses that key. GET /api/openrouter/models is OpenRouter's public models list.
GET /api/cli-agents says which coding CLIs are installed and signed in, POST /api/cli-agents/refresh checks again, and
POST /api/cli-agents/<id>/login starts a CLI's own login (loopback servers only, fixed commands; robocoder/cliagents.py).
GET /api/menagerie lists the MuJoCo Menagerie robots and which are downloaded; POST /api/menagerie/<robot_id>/fetch
downloads one into the user's cache (loopback servers only). No other request starts a download.
POST /api/tasks/rename and /api/tasks/delete give such a saved task a display name, or delete it (loopback servers only).
POST /api/export/lerobot returns a saved so101_reach run as a LeRobot dataset zip (loopback servers only).
POST /api/submissions/verdicts merges a checked verdicts index into results/verdicts/index.json, or replaces it (loopback servers only)."""
from __future__ import annotations

import errno
import functools
import hmac
import io
import ipaddress
import json
import os
import re
import select
import socket
import secrets
import shutil
import signal
import stat
import sys
import tempfile
import threading
from email import errors as _eerr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

from robocoder.redact import redact_obj

_BAD_HEADER = (_eerr.MissingHeaderBodySeparatorDefect, _eerr.MalformedHeaderDefect, _eerr.FirstHeaderLineIsContinuationDefect)
MAX_BODY = 64 * 1024
VERDICTS_PATH = "/api/submissions/verdicts"
DRAIN_LIMIT = 1024 * 1024
STATIC_DIRS = ("web", "results", "docs")
LOOPBACK = ("127.0.0.1", "localhost", "::1")
PREVIEW_RE = re.compile(r"/api/spec/preview/([0-9a-f]{48})/(still\.png|do_nothing\.gif|contact_sheet\.png)")
FETCH_RE = re.compile(r"/api/menagerie/([a-z][a-z0-9_]{0,63})/fetch")
CLI_LOGIN_RE = re.compile(r"/api/cli-agents/(claude|codex|agy|grok|gemini|cursor|aider)/login")
RUN_ID_RE = re.compile(r"^[0-9a-f]{48}$")
KEEPALIVE_S = 15.0
STREAM_CHUNK = 64 * 1024
TYPES = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".json": "application/json", ".mp4": "video/mp4", ".gif": "image/gif", ".png": "image/png", ".md": "text/plain; charset=utf-8",
    ".woff2": "font/woff2",
}
CSP = ("default-src 'self'; img-src 'self' data:; media-src 'self'; style-src 'self'; script-src 'self'; "
       "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
REASONS = {400: "bad request", 403: "forbidden", 404: "not found", 405: "method not allowed", 411: "length required",
           413: "payload too large", 415: "unsupported media type", 429: "queue is full", 500: "server error",
           501: "run flow not implemented"}
MISSING = (errno.ENOENT, errno.ENOTDIR, errno.ENAMETOOLONG)  # no file can have this path
REPO_ROOT = Path(__file__).resolve().parent.parent


def mint_run_id() -> str:
    """192 random bits as 48 hex chars; the id is an unguessable capability (solve()'s own 8-char id stays internal)."""
    return secrets.token_hex(24)


def _host_header(host: str, port: int) -> set[str]:
    """Host header values a browser sends for http://host:port/ (the port is omitted for 80; IPv6 literals are bracketed)."""
    h = f"[{host}]" if ":" in host else host
    return {f"{h}:{port}"} | ({h} if port == 80 else set())


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, handler, root: Path, hosts: set[str], csrf: str, family=socket.AF_INET):
        self.address_family = family
        super().__init__(addr, handler)
        self.root = root
        self.csrf = csrf
        self.keepalive_s = KEEPALIVE_S
        self.ip_literals_ok = False
        self.allow_non_loopback = False
        self.use_env_keys = False
        self.manager = None
        self.openrouter = None
        self.key_move = None
        self.cli_agents = None
        self.interrupted = False
        self.set_hosts(hosts)

    def set_hosts(self, hosts: set[str]) -> None:
        self.allowed_hosts = hosts
        self.allowed_origins = {f"http://{h}" for h in hosts}

    def interrupt(self, signum, frame) -> None:
        """SIGINT handler: stop the loop between two requests. KeyboardInterrupt inside process_request() would make socketserver
        shut down a connection that its handler thread is about to reply on (#136)."""
        self.interrupted = True

    def service_actions(self) -> None:  # serve_forever() calls it after every request, and at least every 0.5 s
        if self.interrupted:
            raise KeyboardInterrupt

    def host_ok(self, value: str) -> bool:
        """Exact allowlist. With allow_non_loopback any IP-literal Host on our port is also fine: IP literals cannot be
        DNS-rebound, and a wildcard bind (0.0.0.0) has no single name to list. Literals are strict: IPv6 in brackets,
        IPv4 bare, no zone ids; the port may be omitted only when we listen on 80."""
        if value in self.allowed_hosts:
            return True
        if not self.ip_literals_ok:
            return False
        port = self.server_address[1]
        if value.startswith("["):
            host, _, rest = value[1:].partition("]")
            v6 = True
        else:
            host, sep, rest = value.partition(":")
            rest, v6 = (":" + rest if sep else ""), False
        if rest not in (f":{port}", "" if port == 80 else None):
            return False
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            return False
        return (ip.version == 6) == v6 and "%" not in host


def make_server(root: Path | None = None, host: str = "127.0.0.1", port: int = 0, allow_non_loopback: bool = False,
                transport=None, render: bool = True, use_env_keys: bool = False) -> _Server:
    """transport is a test seam (a Python argument on purpose: there is no CLI flag or env var for it)."""
    from robocoder import webapi  # noqa: F401  loads MuJoCo here: an exit while a handler thread imports it segfaults (#125)
    from robocoder.cliagents import Detector
    from robocoder.openrouter import MODELS_URL, MODELS_TIMEOUT_S, OpenRouter, move_file
    from robocoder.runs import RunManager
    root = Path(root if root is not None else REPO_ROOT).resolve()
    if host not in LOOPBACK and not allow_non_loopback:
        raise ValueError(f"refusing to bind {host!r}: only loopback is allowed without allow_non_loopback")
    if allow_non_loopback and use_env_keys:
        raise ValueError("refusing --use-env-keys with --allow-non-loopback: anyone who can reach the server could start runs with its API keys")
    bind = "127.0.0.1" if host == "localhost" else host
    family = socket.AF_INET6 if ":" in bind else socket.AF_INET
    server = _Server((bind, port), _Handler, root, set(), secrets.token_hex(32), family)
    server.allow_non_loopback = bool(allow_non_loopback)
    server.use_env_keys = bool(use_env_keys)
    actual = server.server_address[1]
    hosts = _host_header("127.0.0.1", actual) | _host_header("localhost", actual)
    if host == "::1":
        hosts |= _host_header("::1", actual)
    elif host not in LOOPBACK:
        hosts |= _host_header(host, actual)
        server.ip_literals_ok = True
    server.set_hosts(hosts)
    server.manager = RunManager(root, transport=transport, render=render)
    server.cli_agents = Detector()
    # a server with a fake transport does not reach the internet for the models list either
    server.openrouter = OpenRouter(transport, fetch=transport and (lambda: transport(MODELS_URL, {}, b"", MODELS_TIMEOUT_S)[1]))
    if not server.allow_non_loopback and not server.ip_literals_ok:  # in the background: the system may ask to unlock the keychain
        server.key_move = threading.Thread(target=move_file, daemon=True)
        server.key_move.start()
    return server


def _clean(text: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in text)[:200]


class _RequestReader(io.RawIOBase):
    """The client's side of the socket. A reset connection reads as a closed one, which the handler already copes with."""

    def __init__(self, raw: io.RawIOBase):
        self._raw = raw

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int | None:
        try:
            return self._raw.readinto(buffer)
        except ConnectionResetError:
            return 0

    def close(self) -> None:
        self._raw.close()
        super().close()


def _client_may_leave(write):
    """For the methods that write a reply: a connection that the client closed meanwhile ends the request, without a traceback."""
    @functools.wraps(write)
    def reply(self, *args, **kwargs):
        try:
            write(self, *args, **kwargs)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
    return reply


class _Handler(BaseHTTPRequestHandler):
    server_version = "robocoder"
    sys_version = ""
    protocol_version = "HTTP/1.0"
    server: _Server
    timeout = 10  # slowloris: a stalled socket frees its thread
    path = ""  # defaults so log_request works when parse_request rejects a line before assigning them
    command = "-"
    KNOWN = ("GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS")

    def setup(self) -> None:
        super().setup()
        self.rfile = io.BufferedReader(_RequestReader(self.rfile.detach()))

    def parse_request(self) -> bool:
        ok = super().parse_request()
        if not ok:
            return False
        if self.request_version not in ("HTTP/1.0", "HTTP/1.1"):
            # HTTP/0.9 would suppress every header, CSP included
            self._fail(400)
            return False
        if self.headers.get_payload() or any(isinstance(d, _BAD_HEADER) for d in self.headers.defects):
            self._fail(400)  # malformed header line: the rest could hide a second Host/Origin/Length
            return False
        if self.command not in self.KNOWN:
            self._fail(403 if not self._host_ok() else 405)
            return False
        return True

    # --- logging: method, path (no query), status; nothing from headers or bodies
    def log_request(self, code="-", size="-"):
        path = _clean(self.path.split("?", 1)[0].split("#", 1)[0])
        sys.stderr.write(f"serve {_clean(self.command or "-")[:16]} {path} {code}\n")

    def log_message(self, format, *args):  # noqa: A002
        pass

    def log_error(self, format, *args):  # noqa: A002
        pass

    # --- responses
    def _headers(self, status: int, ctype: str, length: int, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    @_client_may_leave
    def _send(self, status: int, ctype: str, body: bytes, extra: dict | None = None) -> None:
        self._headers(status, ctype, len(body), extra)
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: dict) -> None:
        self._send(status, "application/json", json.dumps(payload).encode())

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        self.request_version = "HTTP/1.0"  # error replies to unparseable request lines still carry a status line
        self._json(code, {"error": REASONS.get(code, "error")})

    def _fail(self, status: int) -> None:
        self.close_connection = True
        self.request_version = "HTTP/1.0"
        self._json(status, {"error": REASONS[status]})

    def _caller_gone(self) -> bool:
        """The client closed the connection, as a browser does when the page aborts its request (Stop) or is closed."""
        try:
            poll = select.poll()
            poll.register(self.connection, select.POLLIN)
            return bool(poll.poll(0)) and self.connection.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):  # reset, or closed on our side
            return True

    # --- guards
    def _host_ok(self) -> bool:
        hosts = self.headers.get_all("Host") or []
        return len(hosts) == 1 and self.server.host_ok(hosts[0])

    def _non_loopback(self) -> bool:
        return bool(self.server.allow_non_loopback or self.server.ip_literals_ok)

    def _origin_ok(self, required: bool) -> bool:
        origins = self.headers.get_all("Origin") or []
        if not origins:
            return not required
        if len(origins) != 1:
            return False
        return origins[0] in self.server.allowed_origins or (
            origins[0].startswith("http://") and self.server.ip_literals_ok and self.server.host_ok(origins[0][7:]))

    def _dispatch(self) -> None:
        if not self._host_ok():
            return self._fail(403)
        path = self.path.split("?", 1)[0].split("#", 1)[0]
        if path.startswith("/api/") or path == "/api":
            return self._api(path)
        if self.command not in ("GET", "HEAD"):
            return self._fail(405)
        self._static(self.path)

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _dispatch

    # --- API
    def _api(self, path: str) -> None:
        if self.command in ("GET", "HEAD"):
            if not self._origin_ok(required=False):
                return self._fail(403)
            if path == "/api/session":
                from robocoder.webapi import NATIVE_WORK, session_payload
                with NATIVE_WORK:  # it lists the custom tasks too
                    try:
                        NATIVE_WORK.check()
                        return self._json(200, session_payload(self.server))
                    except Exception:
                        return self._fail(500)
            if path == "/api/tasks":
                from robocoder.webapi import NATIVE_WORK, tasks_payload
                with NATIVE_WORK:  # a custom arm_reach spec loads the scene
                    try:
                        NATIVE_WORK.check()
                        return self._json(200, tasks_payload(self.server.root))
                    except Exception:
                        return self._fail(500)
            if path == "/api/menagerie":
                from robocoder.webapi import menagerie_payload
                try:
                    return self._json(200, menagerie_payload())
                except Exception:
                    return self._fail(500)
            if path == "/api/openrouter/models":
                from robocoder.openrouter import static_models
                try:  # visitors of a non-loopback server do not make it download anything
                    return self._json(200, static_models() if self._non_loopback() else self.server.openrouter.models())
                except Exception:
                    return self._fail(500)
            if path == "/api/openrouter/callback":
                if self._non_loopback():
                    return self._fail(403)
                if self.command != "GET":
                    return self._fail(405)  # a HEAD request must not use up the state
                try:
                    target = self.server.openrouter.finish(self.path.partition("?")[2].partition("#")[0])
                except Exception:
                    return self._fail(500)  # fixed text: the exception may carry the code
                return self._send(302, "text/plain", b"", {"Location": target})
            if path == "/api/cli-agents":
                if self._non_loopback():
                    return self._fail(403)
                try:
                    return self._json(200, self.server.cli_agents.payload())
                except Exception:
                    return self._fail(500)
            if path == "/api/agents":
                from robocoder.webapi import agents_payload
                try:
                    non_loop = bool(self.server.allow_non_loopback or self.server.ip_literals_ok)
                    return self._json(200, agents_payload(allow_non_loopback=non_loop))
                except Exception:
                    return self._fail(500)
            if path == "/api/health":
                from robocoder.webapi import health_payload
                try:
                    non_loop = bool(self.server.allow_non_loopback or self.server.ip_literals_ok)
                    return self._json(200, health_payload(allow_non_loopback=non_loop))
                except Exception:
                    return self._fail(500)
            if path == "/api/runs":
                if self.server.allow_non_loopback or self.server.ip_literals_ok:
                    return self._fail(403)  # a run id is the capability for GET /api/runs/<id>
                from robocoder.webapi import runs_payload
                try:
                    return self._json(200, runs_payload(self.server.manager))
                except Exception:
                    return self._fail(500)
            m = re.fullmatch(r"/api/runs/([0-9a-f]{48})(/events)?", path)
            if m:
                run = self.server.manager.get(m.group(1))
                if run is None:
                    return self._fail(404)
                if m.group(2):
                    return self._events(run)
                return self._json(200, redact_obj(run.snapshot()))  # the model name may be a pasted key
            m = re.fullmatch(r"/api/runs/([0-9a-f]{48})/clips/([1-9][0-9]{0,3})", path)
            if m:
                run = self.server.manager.get(m.group(1))
                clips = run.clips if run else []
                try:
                    clip = clips[int(m.group(2)) - 1]
                    fh = clip.open("rb")
                except (IndexError, FileNotFoundError):  # the second: the run expired just now
                    return self._fail(404)
                except OSError:
                    return self._fail(500)
                return self._file(fh, os.fstat(fh.fileno()).st_size, TYPES[clip.suffix])
            m = re.fullmatch(r"/api/runs/([0-9a-f]{48})/outputs/([1-9][0-9]{0,3})", path)
            if m:
                run = self.server.manager.get(m.group(1))
                try:
                    output = json.loads((run.outputs if run else [])[int(m.group(2)) - 1].read_text(encoding="utf-8"))
                except (IndexError, FileNotFoundError):  # the second: the run expired just now
                    return self._fail(404)
                except (OSError, ValueError):
                    return self._fail(500)
                return self._json(200, output)  # redacted when it was saved
            m = PREVIEW_RE.fullmatch(path)
            if m:
                from robocoder.webapi import PREVIEWS
                try:
                    data = PREVIEWS.read(m.group(1), m.group(2))
                except OSError:
                    return self._fail(500)
                if data is None:
                    return self._fail(404)
                return self._send(200, TYPES[Path(m.group(2)).suffix], data)
            return self._fail(404)
        if self.command != "POST":
            return self._fail(405)
        if not self._origin_ok(required=True):
            return self._fail(403)
        ctypes = self.headers.get_all("Content-Type") or []
        if len(ctypes) != 1 or ctypes[0].split(";", 1)[0].strip().lower() != "application/json":
            return self._fail(415)
        tokens = self.headers.get_all("X-CSRF-Token") or []
        token = tokens[0] if len(tokens) == 1 else ""
        if not hmac.compare_digest(token.encode("utf-8", "replace"), self.server.csrf.encode()):
            return self._fail(403)
        if self.headers.get("Transfer-Encoding") is not None:
            return self._fail(411)
        cancel = re.fullmatch(r"/api/runs/([0-9a-f]{48})/cancel", path)
        fetch = FETCH_RE.fullmatch(path)
        cli_login = CLI_LOGIN_RE.fullmatch(path)
        if path not in ("/api/runs", "/api/spec/check", "/api/spec/draft", "/api/spec/approve", "/api/spec/preview",
                        "/api/tasks/rename", "/api/tasks/delete",
                        "/api/openrouter/connect", "/api/openrouter/disconnect", "/api/cli-agents/refresh",
                        "/api/export/lerobot", VERDICTS_PATH) and not cancel and not fetch and not cli_login:
            return self._fail(404)
        if "?" in self.path:
            return self._fail(400)  # nothing may travel in a query string (a key there would land in proxies and logs)
        max_body = MAX_BODY
        if path == VERDICTS_PATH:
            if self.server.allow_non_loopback or self.server.ip_literals_ok:
                return self._fail(403)  # it writes results/; refused before the larger body is read
            from robocoder import submissions
            max_body = submissions.MAX_RESULT_BYTES  # the cap of `robocoder leaderboard --verdicts`
        lens = self.headers.get_all("Content-Length") or []
        if len(lens) > 1:
            return self._fail(400)
        raw_len = lens[0] if lens else None
        if raw_len is None:
            return self._fail(411)
        if not raw_len.isascii() or not raw_len.isdigit():
            return self._fail(400)
        length = int(raw_len)
        if length > max_body:
            if length <= DRAIN_LIMIT:
                self.rfile.read(length)
            return self._fail(413)
        try:
            body = self.rfile.read(length)
            if len(body) != length:
                return self._fail(400)
            if path == VERDICTS_PATH:
                return self._publish_verdicts(body)
            # spec check: leave ints unconverted, so an over-long one gets the spec parser's reason, not a bare 400
            payload = json.loads(body.decode("utf-8"), parse_int=str if path == "/api/spec/check" else None)
        except (ValueError, RecursionError):
            return self._fail(400)
        if not isinstance(payload, dict):
            return self._fail(400)
        if cancel:
            return self._cancel(cancel.group(1))
        if fetch:
            if self.server.allow_non_loopback or self.server.ip_literals_ok:
                return self._fail(403)  # it downloads and writes to the disk (docs/WEB_FIRST.md section 4)
            from robocoder import webapi
            try:
                status, reply = webapi.menagerie_fetch_response(fetch.group(1), payload)
            except Exception:
                return self._fail(500)
            return self._json(status, reply)
        if path in ("/api/openrouter/connect", "/api/openrouter/disconnect"):
            return self._openrouter(path.endswith("/connect"), payload)
        if cli_login or path == "/api/cli-agents/refresh":
            return self._cli_agents(cli_login and cli_login.group(1), payload)
        if path == "/api/spec/check":
            from robocoder import webapi
            with webapi.NATIVE_WORK:
                try:
                    status, reply = webapi.spec_check_response(body.decode("utf-8"))
                except Exception:
                    return self._fail(500)
                return self._json(status, reply)
        if path == "/api/spec/preview":
            from robocoder import webapi
            with webapi.NATIVE_WORK:
                try:
                    status, reply = webapi.spec_preview_response(payload, self._caller_gone)
                except webapi.Stopped:
                    return self.log_request("stopped")  # nobody reads a reply
                except Exception:
                    return self._fail(500)
                return self._json(status, reply)
        if path in ("/api/spec/approve", "/api/tasks/rename", "/api/tasks/delete"):
            if self.server.allow_non_loopback or self.server.ip_literals_ok:
                return self._fail(403)  # it writes results/ (docs/WEB_FIRST.md section 4)
            from robocoder import webapi
            respond = {"/api/spec/approve": webapi.spec_approve_response, "/api/tasks/rename": webapi.task_rename_response,
                       "/api/tasks/delete": webapi.task_delete_response}[path]
            with webapi.NATIVE_WORK:
                try:
                    status, reply = respond(self.server.root, payload)
                except Exception:
                    return self._fail(500)
                return self._json(status, reply)
        if path == "/api/spec/draft":
            from robocoder import webapi
            env_keys = self.server.use_env_keys and not (self.server.allow_non_loopback or self.server.ip_literals_ok)
            with webapi.NATIVE_WORK:
                try:
                    status, reply = webapi.spec_draft_response(payload, self.headers.get_all("X-Api-Key") or [],
                                                               self.server.manager.transport, use_env_keys=env_keys,
                                                               gone=self._caller_gone)
                except webapi.Stopped:
                    return self.log_request("stopped")  # nobody reads a reply
                except Exception:
                    return self._fail(500)  # fixed text: the exception may carry the key
                return self._json(status, reply)
        if path == "/api/export/lerobot":
            from robocoder import webapi
            with webapi.NATIVE_WORK:
                return self._export_lerobot(payload)
        from robocoder.runs import RunError, is_try_out
        if (self.server.allow_non_loopback or self.server.ip_literals_ok) and (self.server.use_env_keys or not is_try_out(payload)):
            return self._fail(403)  # /api/session gives anyone who can reach the port the CSRF token
        keys = self.headers.get_all("X-Api-Key") or []
        if not keys and payload.get("provider") == "openrouter" and "agent" not in payload and not self._non_loopback():
            from robocoder.openrouter import load_key
            keys = [k for k in [load_key()] if k]
        env_key = self.server.use_env_keys and not keys and "agent" not in payload
        if len(keys) > 1 or not (keys or env_key or "agent" in payload):  # agents take no key
            return self._fail(400)
        from robocoder import webapi
        with webapi.NATIVE_WORK:  # a custom task is checked before the run starts
            try:
                if env_key:
                    keys = [webapi.server_env_key(payload.get("provider"))]
                run = self.server.manager.start(payload, keys[0] if keys else None)
            except RunError as exc:
                return self._json(exc.status, {"error": exc.reason})
            except Exception:
                return self._fail(500)  # fixed text: the exception may carry the key or request data
            self._json(202, {"run_id": run.id, "cancel_token": run.cancel_token})

    def _cancel(self, run_id: str) -> None:
        run = self.server.manager.get(run_id)
        tokens = self.headers.get_all("X-Cancel-Token") or []
        if run is None or len(tokens) != 1 or not self.server.manager.cancel(run, tokens[0]):
            return self._fail(404 if run is None else 403)
        self._send(204, "text/plain", b"")

    def _openrouter(self, connect: bool, payload: dict) -> None:
        if self._non_loopback():
            return self._fail(403)  # the key would be this computer's, for anyone who can reach the port
        if payload:
            return self._fail(400)
        from robocoder.openrouter import delete_key
        if connect:
            return self._json(200, {"auth_url": self.server.openrouter.start(self.headers["Origin"], self.server.server_address[1])})
        try:
            delete_key()
        except OSError:  # fixed text: the real one has a path
            return self._json(500, {"error": "The saved OpenRouter key could not be deleted from this computer."})
        self._json(200, {"connected": False})

    def _cli_agents(self, login: str | None, payload: dict) -> None:
        if self._non_loopback():
            return self._fail(403)  # it starts programs of this computer
        if payload:
            return self._fail(400)
        from robocoder.cliagents import LoginRefused
        try:
            if login:
                return self._json(202, self.server.cli_agents.login(login))
            return self._json(200, self.server.cli_agents.payload(refresh=True))
        except LoginRefused as exc:
            return self._json(409, {"error": str(exc)})
        except Exception:
            return self._fail(500)

    def _publish_verdicts(self, body: bytes) -> None:
        from robocoder import webapi
        mode = ",".join(self.headers.get_all("X-Publish-Mode") or ["merge"])  # sent twice: not a mode, so refused
        try:
            status, reply = webapi.publish_verdicts_response(self.server.root, body, mode)
        except Exception:
            return self._fail(500)
        self._json(status, reply)

    def _export_lerobot(self, payload: dict) -> None:
        if self.server.allow_non_loopback or self.server.ip_literals_ok:
            return self._fail(403)  # it runs saved controller code (docs/WEB_FIRST.md section 4)
        from robocoder import webapi
        with tempfile.TemporaryFile() as fh:
            try:
                webapi.NATIVE_WORK.check()
                status, reply = webapi.lerobot_export_response(self.server.root, payload, fh)
            except Exception:
                return self._fail(500)
            if status != 200:
                return self._json(status, reply)
            size = fh.tell()
            fh.seek(0)
            try:
                self._headers(200, "application/zip", size, {"Content-Disposition": f'attachment; filename="{reply["filename"]}"'})
                shutil.copyfileobj(fh, self.wfile, STREAM_CHUNK)
            except OSError:
                self.close_connection = True  # client went away

    @_client_may_leave
    def _events(self, run) -> None:
        """Server-sent events; Last-Event-ID replays what the bounded buffer still holds. Closes after run_finished."""
        raw = self.headers.get("Last-Event-ID", "")
        last = int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 12 else 0
        self.send_response(200)
        for k, v in (("Content-Type", "text/event-stream"), ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                     ("Content-Security-Policy", CSP), ("Referrer-Policy", "no-referrer"), ("Cross-Origin-Resource-Policy", "same-origin")):
            self.send_header(k, v)
        self.end_headers()
        self.close_connection = True
        if self.command == "HEAD":
            return
        try:
            while True:
                events, done = run.events_after(last, self.server.keepalive_s)
                if not events:
                    if done:
                        return
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    continue
                for eid, ev in events:
                    last = eid
                    self.wfile.write(f"id: {eid}\nevent: {ev['type']}\ndata: {json.dumps(ev)}\n\n".encode())
                    if ev["type"] == "run_finished":
                        self.wfile.flush()
                        return
                self.wfile.flush()
        except OSError:
            return  # client went away; the run keeps going (explicit cancel only)

    # --- static
    def _resolve(self, raw_url: str) -> Path | None:
        """The file to serve, or None when the path is refused. Raises OSError when the file cannot be looked at."""
        raw = raw_url.split("?", 1)[0].split("#", 1)[0]
        if not raw.startswith("/") or "\\" in raw or "\x00" in raw:
            return None
        decoded = unquote(raw)
        if "\\" in decoded or "\x00" in decoded or any(ord(c) < 32 for c in decoded):
            return None
        parts = decoded.split("/")[1:]
        trailing = parts[-1] == ""
        if trailing:
            parts = parts[:-1]
        if not parts or parts[0] not in STATIC_DIRS:
            return None
        if any(p == "" or p.startswith(".") for p in parts):
            return None
        if trailing:
            parts.append("index.html")
        base = Path(os.path.realpath(self.server.root / parts[0]))  # realpath: Path.resolve() raises RuntimeError on a symlink loop
        target = Path(os.path.realpath(self.server.root.joinpath(*parts)))
        if not target.is_relative_to(base):
            return None
        if any(p.startswith(".") for p in target.relative_to(base).parts):
            return None  # a symlink must not reach a dotfile either
        return target if stat.S_ISREG(target.stat().st_mode) else None  # is_file() hides some errors

    def _static(self, raw_url: str) -> None:
        if raw_url.split("?", 1)[0] == "/":
            self._send(302, "text/plain", b"", {"Location": "/web/index.html"})
            return
        try:
            target = self._resolve(raw_url)
            if target is None:
                raise FileNotFoundError(errno.ENOENT, "refused path")
            fh = target.open("rb")
            size = os.fstat(fh.fileno()).st_size
        except OSError as exc:  # the web app reads 404 as "no runs yet", so only a missing file may be 404 (#128)
            return self._fail(404 if exc.errno in MISSING else 403 if isinstance(exc, PermissionError) else 500)
        ctype = TYPES.get(target.suffix, "application/octet-stream")
        if target.suffix in (".html", ".js") and target.parent.resolve() != (self.server.root / "web").resolve() \
                and not target.is_relative_to((self.server.root / "web").resolve()):
            ctype = "text/plain; charset=utf-8"  # only web/ may run script on our origin
        self._file(fh, size, ctype)

    @_client_may_leave
    def _file(self, fh, size: int, ctype: str) -> None:
        """Send and close `fh`. One byte range is honoured, since a browser cannot seek in a video without it; any other Range gets it all."""
        m = re.fullmatch(r"bytes=([0-9]{1,15})-([0-9]{0,15})", self.headers.get("Range", ""))
        start, end = (int(m.group(1)), min(int(m.group(2) or size), size - 1)) if m else (0, size - 1)
        part = m is not None and start <= end
        if not part:
            start, end = 0, size - 1
        with fh:
            self._headers(206 if part else 200, ctype, end - start + 1,
                          {"Accept-Ranges": "bytes", **({"Content-Range": f"bytes {start}-{end}/{size}"} if part else {})})
            if self.command != "HEAD":
                fh.seek(start)
                left = end - start + 1  # stream in chunks; never hold a whole video in memory
                while left > 0:
                    chunk = fh.read(min(STREAM_CHUNK, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)


def serve(host: str = "127.0.0.1", port: int = 8000, allow_non_loopback: bool = False, use_env_keys: bool = False) -> int:
    try:
        server = make_server(host=host, port=port, allow_non_loopback=allow_non_loopback, use_env_keys=use_env_keys)
    except ValueError as exc:
        print(f"robocoder serve: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"robocoder serve: cannot bind {host}:{port}: {exc.strerror}", file=sys.stderr)
        return 1
    actual = server.server_address[1]
    if host not in LOOPBACK:
        print(f"WARNING: bound to {host}; anyone who can reach it can read results and start runs with your key", file=sys.stderr)
    shown = "[::1]" if host == "::1" else "127.0.0.1" if host in ("localhost", "0.0.0.0") else host
    if threading.current_thread() is threading.main_thread() and signal.getsignal(signal.SIGINT) is signal.default_int_handler:
        signal.signal(signal.SIGINT, server.interrupt)  # left alone: a SIGINT that is ignored, as in a background job
    print(f"robocoder serve: http://{shown}:{actual}/web/index.html (Ctrl-C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if signal.getsignal(signal.SIGINT) == server.interrupt:
            signal.signal(signal.SIGINT, signal.default_int_handler)
        server.server_close()
    return 0
