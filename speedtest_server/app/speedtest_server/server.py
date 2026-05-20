"""HTTP-Speedtest-Server.

Endpunkte:
    GET  /                  -> HTML-Frontend
    GET  /ping              -> kleines JSON, fuer Latenzmessung
    GET  /download?size=N   -> liefert N Bytes
    POST /upload            -> nimmt beliebig viele Bytes entgegen, verwirft sie
    GET  /history           -> JSON-Liste der letzten N Tests
    POST /history           -> nimmt Ergebnis (JSON) entgegen, persistiert es

Die Historie wird optional in eine JSON-Datei geschrieben und beim
Start wieder eingelesen, damit Eintraege Neustarts ueberleben.
"""

from __future__ import annotations

import argparse
import json
import os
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
from typing import Optional
from urllib.parse import parse_qs, urlparse

CHUNK_SIZE = 64 * 1024
_RANDOM_CHUNK = os.urandom(CHUNK_SIZE)
DEFAULT_MAX_UPLOAD = 2 * 1024 * 1024 * 1024  # 2 GB
HISTORY_LIMIT = 10
HISTORY_BODY_LIMIT = 4 * 1024
DEFAULT_HISTORY_FILE = "speedtest_history.json"
STATIC_DIR = Path(__file__).parent / "static"


class History:
    """Thread-safer Ringpuffer mit optionaler JSON-Persistenz."""

    def __init__(self, maxlen=HISTORY_LIMIT, persist_path=None):
        self._items = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self._path = Path(persist_path) if persist_path else None
        if self._path is not None:
            self._load()

    def _load(self):
        """Datei einlesen. Stillschweigend ignorieren, wenn nicht vorhanden
        oder kaputt - History bleibt dann leer."""
        try:
            if not self._path.is_file():
                return
            with self._path.open("r", encoding="utf-8") as f:
                data = json.load(f)
            items = data.get("items") if isinstance(data, dict) else data
            if not isinstance(items, list):
                return
            # Neueste vorne -> reverse, dann appendleft, sodass die
            # Reihenfolge erhalten bleibt.
            for entry in reversed(items):
                if isinstance(entry, dict):
                    self._items.appendleft(entry)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            sys.stderr.write("History-Datei %s konnte nicht gelesen werden: %s\n"
                             % (self._path, exc))

    def _save_locked(self):
        """Atomar in die Datei schreiben. Vorher Lock halten!"""
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            # temp + rename = atomar auf POSIX und Windows
            fd, tmp_path = tempfile.mkstemp(
                prefix=self._path.name + ".",
                suffix=".tmp",
                dir=str(self._path.parent),
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump({"items": list(self._items)}, f,
                              ensure_ascii=False, indent=2)
                os.replace(tmp_path, self._path)
            except Exception:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
        except OSError as exc:
            sys.stderr.write("History-Datei %s konnte nicht geschrieben werden: %s\n"
                             % (self._path, exc))

    def add(self, entry):
        with self._lock:
            self._items.appendleft(entry)
            self._save_locked()

    def snapshot(self):
        with self._lock:
            return list(self._items)


# Wird in main() neu zugewiesen, sobald Pfad bekannt ist.
HISTORY = History()


class SpeedtestHandler(BaseHTTPRequestHandler):
    max_upload_bytes = DEFAULT_MAX_UPLOAD
    trust_proxy = False
    server_version = "speedtest-server/1.2"

    def log_message(self, format, *args):
        sys.stderr.write(
            "[%s] %s - %s\n"
            % (self.log_date_time_string(), self._client_ip(), format % args)
        )

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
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
        if path == "/favicon.ico":
            self.send_response(HTTPStatus.NO_CONTENT); self.end_headers(); return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/upload":
            self._serve_upload(); return
        if parsed.path == "/history":
            self._serve_history_post(); return
        self.send_error(HTTPStatus.NOT_FOUND)

    def _client_ip(self):
        if self.trust_proxy:
            xff = self.headers.get("X-Forwarded-For")
            if xff:
                return xff.split(",")[0].strip()
        try:
            return self.client_address[0]
        except Exception:
            return "?"

    def _send_json(self, payload, status=HTTPStatus.OK):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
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
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _serve_download(self, size):
        if size < 0:
            self.send_error(HTTPStatus.BAD_REQUEST, "size must be >= 0"); return
        hard_limit = 8 * 1024 * 1024 * 1024
        if size > hard_limit:
            self.send_error(HTTPStatus.BAD_REQUEST, "size too large"); return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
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
                    if not size_line:
                        break
                    try:
                        size = int(size_line.split(b";", 1)[0], 16)
                    except ValueError:
                        self.send_error(HTTPStatus.BAD_REQUEST, "broken chunk"); return
                    if size == 0:
                        while self.rfile.readline().strip():
                            pass
                        break
                    if received + size > self.max_upload_bytes:
                        self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "upload limit exceeded"); return
                    remaining = size
                    while remaining > 0:
                        chunk = self.rfile.read(min(CHUNK_SIZE, remaining))
                        if not chunk:
                            break
                        received += len(chunk)
                        remaining -= len(chunk)
                    self.rfile.readline()
            else:
                self.send_error(HTTPStatus.LENGTH_REQUIRED, "Content-Length or Transfer-Encoding: chunked required"); return
        except (BrokenPipeError, ConnectionResetError):
            return
        elapsed = max(time.perf_counter() - start, 1e-9)
        body = ('{"received":%d,"seconds":%.6f}' % (received, elapsed)).encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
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
            if v is None:
                return default
            try:
                f = float(v)
                if f != f:
                    return default
                return f
            except (TypeError, ValueError):
                return default

        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "ip": self._client_ip(),
            "size_mb": _num(data.get("size_mb")),
            "ping_ms": _num(data.get("ping_ms")),
            "download_mbps": _num(data.get("download_mbps")),
            "upload_mbps": _num(data.get("upload_mbps")),
        }
        HISTORY.add(entry)
        self._send_json({"ok": True, "entry": entry})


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


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="speedtest-server",
        description="Simple HTTP speedtest server (download/upload/ping).",
    )
    parser.add_argument("--host", default="0.0.0.0",
                        help="Interface to bind (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8080,
                        help="TCP port (default: 8080)")
    parser.add_argument("--max-upload", type=int, default=2048,
                        help="Maximum upload size in MB (default: 2048)")
    parser.add_argument("--trust-proxy", action="store_true",
                        help="Accept X-Forwarded-For as client IP "
                             "(only enable when behind a reverse proxy)")
    parser.add_argument("--history-file", default=DEFAULT_HISTORY_FILE,
                        help="Path to JSON file used to persist test history "
                             "(default: %s in the current directory). "
                             "Pass an empty string to disable persistence."
                             % DEFAULT_HISTORY_FILE)
    args = parser.parse_args(argv)

    SpeedtestHandler.max_upload_bytes = args.max_upload * 1024 * 1024
    SpeedtestHandler.trust_proxy = bool(args.trust_proxy)

    global HISTORY
    persist_path = args.history_file.strip() if args.history_file else ""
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
        existing = len(HISTORY.snapshot())
        print("  History:    %s (%d entries loaded)" % (persist_path, existing))
    else:
        print("  History:    in-memory only (not persisted)")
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
