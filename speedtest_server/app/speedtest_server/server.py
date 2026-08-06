"""HTTP-Speedtest-Server with optional cookie-based login.

Endpoints:
    GET  /                  -> HTML frontend
    GET  /ping              -> tiny JSON, for latency
    GET  /download?size=N   -> N raw bytes
    POST /upload            -> reads + discards body, returns timing
    GET  /history           -> JSON list of last N tests
    POST /history           -> append a new test result (server adds ts, ip, hostname)
    GET  /login             -> login form (always public)
    POST /login             -> validate credentials, set session cookie
    POST /logout            -> destroy session

Configuration:
    A JSON config file (default: speedtest_config.json) can define a
    username/password. While the password is non-empty, every endpoint
    except /login and /favicon.ico requires a valid speedtest_session
    cookie.

Hostnames:
    For every saved test the server tries a reverse DNS lookup on the
    client IP and stores the SHORT hostname (no FQDN) in the entry.
    Lookups that fail leave the hostname field as null.
"""

from __future__ import annotations

import argparse
import hmac
import html as htmllib
import json
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
from collections import deque
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

CHUNK_SIZE = 64 * 1024
_RANDOM_CHUNK = os.urandom(CHUNK_SIZE)
DEFAULT_MAX_UPLOAD = 2 * 1024 * 1024 * 1024  # 2 GB
HISTORY_LIMIT = 25
HISTORY_BODY_LIMIT = 4 * 1024
DEFAULT_HISTORY_FILE = "speedtest_history.json"
DEFAULT_CONFIG_FILE = "speedtest_config.json"
SESSION_COOKIE = "speedtest_session"
LOGIN_POST_LIMIT = 8 * 1024
STATIC_DIR = Path(__file__).parent / "static"


# -------------------------- Persistent history --------------------------

class History:
    """Thread-safe ring buffer with optional JSON persistence."""

    def __init__(self, maxlen=HISTORY_LIMIT, persist_path=None):
        self._items = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self._path = Path(persist_path) if persist_path else None
        if self._path is not None:
            self._load()

    def _load(self):
        try:
            if not self._path.is_file():
                return
            with self._path.open("r", encoding="utf-8") as f:
                data = json.load(f)
            items = data.get("items") if isinstance(data, dict) else data
            if not isinstance(items, list):
                return
            for entry in reversed(items):
                if isinstance(entry, dict):
                    self._items.appendleft(entry)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            sys.stderr.write("History file %s could not be read: %s\n"
                             % (self._path, exc))

    def _save_locked(self):
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=self._path.name + ".",
                                       suffix=".tmp",
                                       dir=str(self._path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump({"items": list(self._items)}, f,
                              ensure_ascii=False, indent=2)
                os.replace(tmp, self._path)
            except Exception:
                try: os.unlink(tmp)
                except OSError: pass
                raise
        except OSError as exc:
            sys.stderr.write("History file %s could not be written: %s\n"
                             % (self._path, exc))

    def add(self, entry):
        with self._lock:
            self._items.appendleft(entry)
            self._save_locked()

    def snapshot(self):
        with self._lock:
            return list(self._items)


HISTORY = History()


# -------------------------- Session store --------------------------

class SessionStore:
    def __init__(self):
        self._tokens = {}
        self._lock = threading.Lock()

    def create(self, ttl_seconds):
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._tokens[token] = time.time() + ttl_seconds
        return token

    def is_valid(self, token):
        if not token:
            return False
        with self._lock:
            exp = self._tokens.get(token)
            if exp is None:
                return False
            if exp < time.time():
                del self._tokens[token]
                return False
            return True

    def destroy(self, token):
        if not token:
            return
        with self._lock:
            self._tokens.pop(token, None)

    def gc(self):
        now = time.time()
        with self._lock:
            for t in [k for k, v in self._tokens.items() if v < now]:
                del self._tokens[t]


SESSIONS = SessionStore()


# -------------------------- Config --------------------------

def load_config(path):
    try:
        p = Path(path)
        if not p.is_file():
            return {}
        with p.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {}
        return data
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        sys.stderr.write("Config file %s could not be read: %s\n" % (path, exc))
        return {}


# -------------------------- Login page --------------------------

LOGIN_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>LAN Speedtest - Sign in</title>
<style>
  :root { --bg:#0f172a; --panel:#1e293b; --panel2:#334155; --fg:#f1f5f9;
          --muted:#94a3b8; --accent:#ffa652; --accent2:#ffa652; --bad:#f87171; }
  * { box-sizing: border-box; }
  html, body { margin:0; padding:0; min-height:100vh;
    background: var(--bg); color: var(--fg);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
  .wrap { max-width: 380px; margin: 80px auto; padding: 0 16px; }
  .card { background: var(--panel); padding: 24px; border-radius: 12px;
          box-shadow: 0 4px 20px rgba(0,0,0,0.25); }
  h1 { margin: 0 0 6px; font-size: 22px; }
  p.sub { margin: 0 0 18px; color: var(--muted); font-size: 13px; }
  label { display: block; font-size: 12px; text-transform: uppercase;
          letter-spacing: 1px; color: var(--muted); margin: 12px 0 4px; }
  input { width: 100%; padding: 10px 12px; border-radius: 8px;
          background: var(--panel2); color: var(--fg); border: 1px solid #475569;
          font-size: 15px; font-family: inherit; }
  input:focus { outline: 2px solid var(--accent); outline-offset: 0; }
  button { width: 100%; margin-top: 18px; padding: 12px;
           background: linear-gradient(135deg, var(--accent), var(--accent2));
           color: #0f172a; border: none; border-radius: 10px;
           font-size: 15px; font-weight: 700; cursor: pointer; }
  .error { background: rgba(248,113,113,0.15); color: var(--bad);
           border: 1px solid rgba(248,113,113,0.4); border-radius: 8px;
           padding: 10px 12px; font-size: 13px; margin-bottom: 12px; }
</style>
</head>
<body>
<div class="wrap">
  <div class="card">
    <h1>LAN Speedtest</h1>
    <p class="sub">Please sign in to continue.</p>
    __ERROR__
    <form method="POST" action="/login">
      <label for="username">Username</label>
      <input type="text" id="username" name="username" required autofocus
             autocomplete="username" />
      <label for="password">Password</label>
      <input type="password" id="password" name="password" required
             autocomplete="current-password" />
      <button type="submit">Sign in</button>
    </form>
  </div>
</div>
</body>
</html>
"""


# -------------------------- Request handler --------------------------

class SpeedtestHandler(BaseHTTPRequestHandler):
    max_upload_bytes = DEFAULT_MAX_UPLOAD
    trust_proxy = False
    auth_username = ""
    auth_password = ""
    session_ttl_seconds = 8 * 3600

    server_version = "speedtest-server/1.4"

    def log_message(self, format, *args):
        sys.stderr.write(
            "[%s] %s - %s\n"
            % (self.log_date_time_string(), self._client_ip(), format % args)
        )

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/favicon.ico":
            self.send_response(HTTPStatus.NO_CONTENT); self.end_headers(); return
        if path == "/login":
            if not self.auth_password or self._is_authed():
                self._redirect("/"); return
            self._send_login_page(); return
        if self.auth_password and not self._is_authed():
            self._redirect("/login"); return
        if path in ("/", "/index.html"):
            self._serve_index(); return
        if path == "/ping":
            self._serve_ping(); return
        if path == "/history":
            self._serve_history_get(); return
        if path == "/download":
            qs = parse_qs(parsed.query)
            try:
                size = int(qs.get("size", ["0"])[0])
            except ValueError:
                self.send_error(HTTPStatus.BAD_REQUEST, "size must be an integer"); return
            self._serve_download(size); return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/login":
            self._handle_login_post(); return
        if path == "/logout":
            self._handle_logout(); return
        if self.auth_password and not self._is_authed():
            self._send_json({"error": "not authenticated"}, HTTPStatus.UNAUTHORIZED)
            return
        if path == "/upload":
            self._serve_upload(); return
        if path == "/history":
            self._serve_history_post(); return
        self.send_error(HTTPStatus.NOT_FOUND)

    # ----- auth helpers -----
    def _client_ip(self):
        if self.trust_proxy:
            xff = self.headers.get("X-Forwarded-For")
            if xff:
                return xff.split(",")[0].strip()
        try:
            return self.client_address[0]
        except Exception:
            return "?"

    def _get_session_token(self):
        cookie = self.headers.get("Cookie", "")
        for part in cookie.split(";"):
            part = part.strip()
            prefix = SESSION_COOKIE + "="
            if part.startswith(prefix):
                return part[len(prefix):]
        return None

    def _is_authed(self):
        return SESSIONS.is_valid(self._get_session_token())

    def _send_login_page(self, error=None, status=HTTPStatus.OK):
        err_html = ""
        if error:
            err_html = '<div class="error">%s</div>' % htmllib.escape(error)
        body = LOGIN_PAGE.replace("__ERROR__", err_html).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location, extra_headers=None):
        self.send_response(HTTPStatus.FOUND)
        self.send_header("Location", location)
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _handle_login_post(self):
        if not self.auth_password:
            self._redirect("/"); return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > LOGIN_POST_LIMIT:
            self._send_login_page("Invalid request", HTTPStatus.BAD_REQUEST)
            return
        raw = self.rfile.read(length)
        try:
            fields = parse_qs(raw.decode("utf-8", errors="replace"))
        except Exception:
            self._send_login_page("Invalid request", HTTPStatus.BAD_REQUEST)
            return
        user = (fields.get("username", [""])[0]).strip()
        pw = fields.get("password", [""])[0]
        user_ok = hmac.compare_digest(user, self.auth_username or "")
        pw_ok = hmac.compare_digest(pw, self.auth_password)
        if user_ok and pw_ok:
            SESSIONS.gc()
            token = SESSIONS.create(self.session_ttl_seconds)
            max_age = int(self.session_ttl_seconds)
            cookie = ("%s=%s; HttpOnly; SameSite=Lax; Path=/; Max-Age=%d"
                      % (SESSION_COOKIE, token, max_age))
            self._redirect("/", [("Set-Cookie", cookie)])
        else:
            time.sleep(0.5)
            self._send_login_page("Invalid username or password",
                                  HTTPStatus.UNAUTHORIZED)

    def _handle_logout(self):
        SESSIONS.destroy(self._get_session_token())
        clear = "%s=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0" % SESSION_COOKIE
        target = "/login" if self.auth_password else "/"
        self._redirect(target, [("Set-Cookie", clear)])

    # ----- endpoints -----
    def _send_json(self, payload, status=HTTPStatus.OK):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _serve_index(self):
        index_file = STATIC_DIR / "index.html"
        if not index_file.is_file():
            self.send_error(HTTPStatus.INTERNAL_SERVER_ERROR, "index.html missing"); return
        data = index_file.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _serve_ping(self):
        body = b'{"pong":true,"t":%d}' % int(time.time() * 1000)
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _serve_download(self, size):
        if size < 0:
            self.send_error(HTTPStatus.BAD_REQUEST, "size must be >= 0"); return
        if size > 8 * 1024 * 1024 * 1024:
            self.send_error(HTTPStatus.BAD_REQUEST, "size too large"); return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        remaining = size
        try:
            while remaining > 0:
                to_send = CHUNK_SIZE if remaining >= CHUNK_SIZE else remaining
                if to_send == CHUNK_SIZE:
                    self.wfile.write(_RANDOM_CHUNK)
                else:
                    self.wfile.write(_RANDOM_CHUNK[:to_send])
                remaining -= to_send
        except (BrokenPipeError, ConnectionResetError):
            return

    def _serve_upload(self):
        length_header = self.headers.get("Content-Length")
        transfer_enc = (self.headers.get("Transfer-Encoding") or "").lower()
        received = 0
        start = time.perf_counter()
        try:
            if length_header is not None:
                try:
                    total = int(length_header)
                except ValueError:
                    self.send_error(HTTPStatus.BAD_REQUEST, "invalid Content-Length"); return
                if total < 0 or total > self.max_upload_bytes:
                    self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "upload limit exceeded"); return
                remaining = total
                while remaining > 0:
                    chunk = self.rfile.read(min(CHUNK_SIZE, remaining))
                    if not chunk:
                        break
                    received += len(chunk)
                    remaining -= len(chunk)
            elif "chunked" in transfer_enc:
                while True:
                    size_line = self.rfile.readline().strip()
                    if not size_line: break
                    try:
                        size = int(size_line.split(b";", 1)[0], 16)
                    except ValueError:
                        self.send_error(HTTPStatus.BAD_REQUEST, "broken chunk"); return
                    if size == 0:
                        while self.rfile.readline().strip(): pass
                        break
                    if received + size > self.max_upload_bytes:
                        self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "upload limit exceeded"); return
                    remaining = size
                    while remaining > 0:
                        chunk = self.rfile.read(min(CHUNK_SIZE, remaining))
                        if not chunk: break
                        received += len(chunk)
                        remaining -= len(chunk)
                    self.rfile.readline()
            else:
                self.send_error(HTTPStatus.LENGTH_REQUIRED,
                                "Content-Length or Transfer-Encoding: chunked required"); return
        except (BrokenPipeError, ConnectionResetError):
            return
        elapsed = max(time.perf_counter() - start, 1e-9)
        body = ('{"received":%d,"seconds":%.6f}' % (received, elapsed)).encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _serve_history_get(self):
        self._send_json({"items": HISTORY.snapshot()})

    def _serve_history_post(self):
        length_header = self.headers.get("Content-Length")
        if length_header is None:
            self.send_error(HTTPStatus.LENGTH_REQUIRED, "Content-Length required"); return
        try:
            length = int(length_header)
        except ValueError:
            self.send_error(HTTPStatus.BAD_REQUEST, "invalid Content-Length"); return
        if length < 0 or length > HISTORY_BODY_LIMIT:
            self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "body too large"); return
        try:
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self.send_error(HTTPStatus.BAD_REQUEST, "invalid JSON"); return
        if not isinstance(data, dict):
            self.send_error(HTTPStatus.BAD_REQUEST, "JSON object expected"); return

        def _num(v, default=None):
            if v is None: return default
            try:
                f = float(v)
                if f != f: return default
                return f
            except (TypeError, ValueError):
                return default

        ip = self._client_ip()
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "ip": ip,
            "hostname": _resolve_hostname(ip),
            "size_mb": _num(data.get("size_mb")),
            "ping_ms": _num(data.get("ping_ms")),
            "download_mbps": _num(data.get("download_mbps")),
            "upload_mbps": _num(data.get("upload_mbps")),
        }
        HISTORY.add(entry)
        self._send_json({"ok": True, "entry": entry})


# -------------------------- Helpers --------------------------

def _detect_lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        return None


def _resolve_hostname(ip):
    """Reverse-resolve an IP to a SHORT hostname (no FQDN).

    Returns None if the lookup fails. Errors from a broken resolver are
    swallowed so they cannot break the request.
    """
    if not ip or ip == "?":
        return None
    try:
        fqdn, _aliases, _addrs = socket.gethostbyaddr(ip)
    except (socket.herror, socket.gaierror, OSError):
        return None
    if not fqdn:
        return None
    short = fqdn.split(".", 1)[0]
    return short or None


# -------------------------- Bootstrap --------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="speedtest-server",
        description="Simple HTTP speedtest server with optional login.",
    )
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--max-upload", type=int, default=2048,
                        help="Max upload size in MB (default: 2048)")
    parser.add_argument("--trust-proxy", action="store_true",
                        help="Accept X-Forwarded-For (only behind a trusted reverse proxy)")
    parser.add_argument("--history-file", default=DEFAULT_HISTORY_FILE,
                        help="JSON file to persist the last %d tests "
                             "(pass empty string to disable)" % HISTORY_LIMIT)
    parser.add_argument("--config", default=DEFAULT_CONFIG_FILE,
                        help="JSON config file containing username, password, "
                             "session_timeout_hours (default: %s)" % DEFAULT_CONFIG_FILE)
    args = parser.parse_args(argv)

    SpeedtestHandler.max_upload_bytes = args.max_upload * 1024 * 1024
    SpeedtestHandler.trust_proxy = bool(args.trust_proxy)

    cfg = load_config(args.config)
    SpeedtestHandler.auth_username = str(cfg.get("username", "admin") or "admin")
    SpeedtestHandler.auth_password = str(cfg.get("password", "") or "")
    ttl_hours = cfg.get("session_timeout_hours", 8)
    try:
        ttl_hours = float(ttl_hours)
    except (TypeError, ValueError):
        ttl_hours = 8.0
    SpeedtestHandler.session_ttl_seconds = max(60, int(ttl_hours * 3600))

    global HISTORY
    persist_path = (args.history_file or "").strip()
    HISTORY = History(persist_path=persist_path or None)

    server = ThreadingHTTPServer((args.host, args.port), SpeedtestHandler)
    server.daemon_threads = True

    lan_ip = _detect_lan_ip()
    print("Speedtest server running.")
    print("  Local:      http://127.0.0.1:%d/" % args.port)
    if lan_ip:
        print("  Network:    http://%s:%d/" % (lan_ip, args.port))
    print("  Bind:       %s:%d" % (args.host, args.port))
    print("  Upload max: %d MB" % args.max_upload)
    if persist_path:
        print("  History:    %s (%d entries loaded)"
              % (persist_path, len(HISTORY.snapshot())))
    else:
        print("  History:    in-memory only")
    if SpeedtestHandler.auth_password:
        print("  Auth:       login required (user=%s, session=%.1fh)"
              % (SpeedtestHandler.auth_username, ttl_hours))
    else:
        print("  Auth:       disabled (no password set in %s)" % args.config)
    if args.trust_proxy:
        print("  Proxy:      trusting X-Forwarded-For")
    print("Stop with Ctrl+C.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down ...")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
