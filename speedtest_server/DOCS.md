# Home Assistant Add-on: Speedtest Server

Self-hosted HTTP speedtest server with web UI, accessible from inside Home
Assistant (Ingress panel "Speedtest" in the sidebar) and from any device on
your LAN.

## Installation

1. In Home Assistant, go to **Settings → Add-ons → Add-on Store**.
2. Click the three-dot menu in the top right → **Repositories**.
3. Paste the URL of this GitHub repository (e.g.
   `https://github.com/YOUR_GITHUB_USER/ha-addon-speedtest-server`) and press
   **Add**.
4. The "Speedtest Server" add-on now shows up in the store. Click it →
   **Install**.
5. After install, switch to the **Configuration** tab if you want to change
   defaults, then go to the **Info** tab and click **Start**.
6. Enable **Show in sidebar** to get the Ingress panel in the HA sidebar.

## How to use

- **From inside HA**: click **Speedtest** in the sidebar (Ingress). HA proxies
  the request, so this works from outside your LAN through HA's normal remote
  access, but throughput is bounded by HA's proxy.
- **From any device on your LAN**: open `http://<ha-host-ip>:8080/` directly.
  This bypasses HA and measures the real raw speed your LAN/Wi-Fi can deliver.

## Configuration

```yaml
port: 8080                                  # Direct (LAN) port
max_upload: 2048                            # Upload limit in MB
trust_proxy: true                           # Honor X-Forwarded-For (ingress)
history_file: "/data/speedtest_history.json"  # Persistent history file
log_level: info                             # trace|debug|info|notice|warning|error|fatal
```

### Option: `port`
TCP port exposed on the HA host for direct LAN speedtests. Default `8080`.

### Option: `max_upload`
Hard limit for upload size in MB. Anything bigger is rejected.

### Option: `trust_proxy`
When `true`, accepts `X-Forwarded-For` to identify the real client IP. Required
for Ingress (so the history shows the actual HA user's IP, not the proxy).
Safe to leave on inside the add-on container.

### Option: `history_file`
Path inside the container for persisted history. `/data/...` survives add-on
restarts and updates. Pass an empty string to disable persistence.

### Option: `log_level`
Standard bashio log levels.

## Endpoints (for advanced users)

| Method | Path             | Purpose                                   |
| ------ | ---------------- | ----------------------------------------- |
| GET    | `/`              | HTML frontend                             |
| GET    | `/ping`          | Tiny JSON for latency sampling            |
| GET    | `/download?size=N` | N raw bytes (`Content-Length: N`)      |
| POST   | `/upload`        | Reads + discards body, returns timing JSON|
| GET    | `/history`       | Persisted test history                    |
| POST   | `/history`       | Append a result entry                     |

## Notes

- Download bytes are streamed in 64 KiB chunks (no RAM cost for 1 GB).
- Upload bytes are streamed and discarded (nothing written to disk).
- For realistic 1 Gbit/s LAN measurements: use the **direct port (8080)**,
  not Ingress; wired client recommended.
