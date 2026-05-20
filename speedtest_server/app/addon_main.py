"""Home Assistant Add-on entrypoint for speedtest_server.

Reads /data/options.json (written by the supervisor from the user's add-on
configuration) and starts two HTTP server instances in the same process:

  * ingress_port (private, behind HA's ingress proxy) - bound to 0.0.0.0
  * direct_port  (exposed on the host network for raw LAN speedtests)

Both share the same History (and therefore the same persistence file).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from http.server import ThreadingHTTPServer

# The speedtest_server package sits next to this file (see Dockerfile).
sys.path.insert(0, os.path.dirname(__file__))

from speedtest_server import server as st  # noqa: E402


OPTIONS_FILE = "/data/options.json"


def _read_options():
    """Read add-on options written by the supervisor. Falls back to env."""
    if os.path.isfile(OPTIONS_FILE):
        try:
            with open(OPTIONS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError) as exc:
            sys.stderr.write("Could not read %s: %s\n" % (OPTIONS_FILE, exc))
    return {}


def _serve_forever(host, port, label):
    httpd = ThreadingHTTPServer((host, port), st.SpeedtestHandler)
    httpd.daemon_threads = True
    sys.stdout.write("[%s] serving on %s:%d\n" % (label, host, port))
    sys.stdout.flush()
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ingress-port", type=int, default=8099)
    args = parser.parse_args()

    opts = _read_options()
    direct_port = int(opts.get("port", 8080))
    max_upload_mb = int(opts.get("max_upload", 2048))
    trust_proxy = bool(opts.get("trust_proxy", True))
    history_file = opts.get("history_file") or "/data/speedtest_history.json"

    # Apply handler-class defaults BEFORE the servers start.
    st.SpeedtestHandler.max_upload_bytes = max_upload_mb * 1024 * 1024
    st.SpeedtestHandler.trust_proxy = trust_proxy

    # Initialise the shared history (module-level singleton).
    st.HISTORY = st.History(persist_path=history_file or None)

    sys.stdout.write(
        "speedtest-server add-on starting | "
        "direct_port=%d ingress_port=%d max_upload=%dMB "
        "trust_proxy=%s history=%s\n"
        % (direct_port, args.ingress_port, max_upload_mb,
           trust_proxy, history_file or "(disabled)")
    )
    sys.stdout.flush()

    # Spawn the ingress server in a background thread, run the direct
    # server in the main thread so SIGTERM/SIGINT propagate cleanly.
    ingress_thread = threading.Thread(
        target=_serve_forever,
        args=("0.0.0.0", args.ingress_port, "ingress"),
        daemon=True,
        name="ingress-http",
    )
    ingress_thread.start()

    try:
        _serve_forever("0.0.0.0", direct_port, "direct")
    except KeyboardInterrupt:
        sys.stdout.write("speedtest-server add-on shutting down ...\n")


if __name__ == "__main__":
    main()
