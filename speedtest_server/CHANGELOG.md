# Changelog

## 1.0.0 - 2026-05-20
- Initial release as a Home Assistant add-on.
- Dual-port server: ingress (`8099`, behind HA proxy) and direct LAN access
  (configurable, default `8080`).
- Persistent test history in `/data/speedtest_history.json`.
- Configurable max upload size, trust-proxy flag, log level.
