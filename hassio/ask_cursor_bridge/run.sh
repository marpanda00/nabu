#!/usr/bin/with-contenv bashio
set -euo pipefail

bashio::log.info "Starting Ask Cursor bridge"

export CURSOR_API_KEY="$(bashio::config 'cursor_api_key')"
export ASK_CURSOR_REPO="$(bashio::config 'repo_url')"
export ASK_CURSOR_POLL_S="$(bashio::config 'poll_seconds')"
export HA_URL="http://supervisor/core"
export SUPERVISOR_TOKEN="${SUPERVISOR_TOKEN}"

if ! bashio::config.has_value 'cursor_api_key'; then
  bashio::log.fatal "Set cursor_api_key in the add-on options"
  exit 1
fi

exec python -u /app/ask_cursor_bridge.py
