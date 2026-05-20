#!/usr/bin/with-contenv bashio
# ==============================================================================
# Home Assistant Add-on: Speedtest Server
# Reads /data/options.json via bashio and starts the dual-port server.
# ==============================================================================
set -e

LOG_LEVEL="$(bashio::config 'log_level')"
bashio::log.level "${LOG_LEVEL:-info}"

PORT="$(bashio::config 'port')"
MAX_UPLOAD="$(bashio::config 'max_upload')"
TRUST_PROXY="$(bashio::config 'trust_proxy')"
HISTORY_FILE="$(bashio::config 'history_file')"

bashio::log.info "Starting Speedtest Server add-on"
bashio::log.info "  direct port:  ${PORT}"
bashio::log.info "  ingress port: 8099"
bashio::log.info "  max upload:   ${MAX_UPLOAD} MB"
bashio::log.info "  trust proxy:  ${TRUST_PROXY}"
bashio::log.info "  history file: ${HISTORY_FILE}"

# Make sure the persistence directory exists. /data is the supervisor-managed
# persistent volume that survives add-on restarts and updates.
if [ -n "${HISTORY_FILE}" ]; then
    mkdir -p "$(dirname "${HISTORY_FILE}")"
fi

# Hand control to the Python entrypoint. It re-reads /data/options.json itself
# so configuration changes don't have to be passed via flags.
exec python3 /app/addon_main.py --ingress-port 8099
