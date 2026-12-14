"""`robocoder serve`: one local web server for the viewer and (later) the run API. Slice 4 step 1: shell + guards.

Threat model (docs/design/playground.md): a web page in the user's browser must not be able to drive this server.
Guards, in order, on every request: exact Host allowlist (DNS rebinding), then for /api/*: Origin must be ours if
present; for mutating routes: exact Origin, application/json, per-process CSRF token, Content-Length cap. No CORS
headers are ever sent. Static files come only from web/, results/ and docs/ (no dotfiles, no symlinks out, no
backslash/NUL/".."). Errors carry fixed text and never echo request data; the access log has method, path (no query)
and status only. The run flow itself is a stub (501) until step 3."""
from __future__ import annotations

import hmac
import json
import secrets
import sys
from email import errors as _eerr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

_BAD_HEADER = (_eerr.MissingHeaderBodySeparatorDefect, _eerr.MalformedHeaderDefect, _eerr.FirstHeaderLineIsContinuationDefect)
MAX_BODY = 64 * 1024
DRAIN_LIMIT = 1024 * 1024
STATIC_DIRS = ("web", "results", "docs")
LOOPBACK = ("127.0.0.1", "localhost")
TYPES = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".json": "application/json", ".mp4": "video/mp4", ".gif": "image/gif", ".png": "image/png", ".md": "text/plain; charset=utf-8",
}
CSP = ("default-src 'self'; img-src 'self' data:; media-src 'self'; style-src 'self'; script-src 'self'; "
       "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
REASONS = {400: "bad request", 403: "forbidden", 404: "not found", 405: "method not allowed", 411: "length required",
           413: "payload too large", 415: "unsupported media type", 501: "run flow not implemented"}
REPO_ROOT = Path(__file__).resolve().parent.parent


def mint_run_id() -> str:
    """192 random bits as 48 hex chars; the id is an unguessable capability (solve()'s own 8-char id stays internal)."""
    return secrets.token_hex(24)


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, handler, root: Path, hosts: set[str], csrf: str):
        super().__init__(addr, handler)
        self.root = root
        self.allowed_hosts = hosts
        self.allowed_origins = {f"http://{h}" for h in hosts}
        self.csrf = csrf


def make_server(root: Path | None = None, host: str = "127.0.0.1", port: int = 0, allow_non_loopback: bool = False) -> _Server:
    root = Path(root if root is not None else REPO_ROOT).resolve()
    if host not in LOOPBACK and not allow_non_loopback:
        raise ValueError(f"refusing to bind {host!r}: only loopback is allowed without allow_non_loopback")
    bind = "127.0.0.1" if host == "localhost" else host
    server = _Server((bind, port), _Handler, root, set(), secrets.token_hex(32))
    actual = server.server_address[1]
    hosts = {f"127.0.0.1:{actual}", f"localhost:{actual}"}
    if host not in LOOPBACK:
        hosts.add(f"{host}:{actual}")
    server.allowed_hosts = hosts
    server.allowed_origins = {f"http://{h}" for h in hosts}
    return server


def _clean(text: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in text)[:200]


class _Handler(BaseHTTPRequestHandler):
    server_version = "robocoder"
    sys_version = ""
    protocol_version = "HTTP/1.0"
    server: _Server
    timeout = 10  # slowloris: a stalled socket frees its thread
    path = ""  # defaults so log_request works when parse_request rejects a line before assigning them
    command = "-"
    KNOWN = ("GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS")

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

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self._headers(status, "application/json", len(body))
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        self.request_version = "HTTP/1.0"  # error replies to unparseable request lines still carry a status line
        self._json(code, {"error": REASONS.get(code, "error")})

    def _fail(self, status: int) -> None:
        self.close_connection = True
        self.request_version = "HTTP/1.0"
        self._json(status, {"error": REASONS[status]})

    # --- guards
    def _host_ok(self) -> bool:
        hosts = self.headers.get_all("Host") or []
        return len(hosts) == 1 and hosts[0] in self.server.allowed_hosts

    def _origin_ok(self, required: bool) -> bool:
        origins = self.headers.get_all("Origin") or []
        if not origins:
            return not required
        return len(origins) == 1 and origins[0] in self.server.allowed_origins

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
                from robocoder.agents.http_llm import ENDPOINTS
                from robocoder.tasks import TASKS
                return self._json(200, {"csrf": self.server.csrf, "tasks": sorted(TASKS), "providers": sorted(ENDPOINTS),
                                        "active_run_id": None})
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
        if path != "/api/runs":
            return self._fail(404)
        lens = self.headers.get_all("Content-Length") or []
        if len(lens) > 1:
            return self._fail(400)
        raw_len = lens[0] if lens else None
        if raw_len is None:
            return self._fail(411)
        if not raw_len.isascii() or not raw_len.isdigit():
            return self._fail(400)
        length = int(raw_len)
        if length > MAX_BODY:
            if length <= DRAIN_LIMIT:
                self.rfile.read(length)
            return self._fail(413)
        try:
            body = self.rfile.read(length)
            if len(body) != length:
                return self._fail(400)
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, RecursionError):
            return self._fail(400)
        if not isinstance(payload, dict):
            return self._fail(400)
        self._fail(501)  # guards passed; the run manager arrives in step 3

    # --- static
    def _resolve(self, raw_url: str) -> Path | None:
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
        base = (self.server.root / parts[0]).resolve()
        try:
            target = (self.server.root.joinpath(*parts)).resolve()
        except (OSError, RuntimeError):
            return None
        if not target.is_relative_to(base) or not target.is_file():
            return None
        if any(p.startswith(".") for p in target.relative_to(base).parts):
            return None  # a symlink must not reach a dotfile either
        return target

    def _static(self, raw_url: str) -> None:
        if raw_url.split("?", 1)[0] == "/":
            self._headers(302, "text/plain", 0, {"Location": "/web/index.html"})
            return
        target = self._resolve(raw_url)
        if target is None:
            return self._fail(404)
        try:
            data = target.read_bytes()
        except OSError:
            return self._fail(404)
        ctype = TYPES.get(target.suffix, "application/octet-stream")
        if target.suffix in (".html", ".js") and target.parent.resolve() != (self.server.root / "web").resolve() \
                and not target.is_relative_to((self.server.root / "web").resolve()):
            ctype = "text/plain; charset=utf-8"  # only web/ may run script on our origin
        self._headers(200, ctype, len(data))
        if self.command != "HEAD":
            self.wfile.write(data)


def serve(host: str = "127.0.0.1", port: int = 8000, allow_non_loopback: bool = False) -> int:
    try:
        server = make_server(host=host, port=port, allow_non_loopback=allow_non_loopback)
    except ValueError as exc:
        print(f"robocoder serve: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"robocoder serve: cannot bind {host}:{port}: {exc.strerror}", file=sys.stderr)
        return 1
    actual = server.server_address[1]
    if host not in LOOPBACK:
        print(f"WARNING: bound to {host}; anyone who can reach it can read results and (later) start runs", file=sys.stderr)
    print(f"robocoder serve: http://127.0.0.1:{actual}/web/index.html (Ctrl-C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
