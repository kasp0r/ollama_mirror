#!/usr/bin/env bash
# Start an isolated Ollama Mirror WebUI development server.
set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

HOST="${OLLAMA_MIRROR_API_HOST:-127.0.0.1}"
PORT="${OLLAMA_MIRROR_API_PORT:-8765}"
DEV_DIR="${OLLAMA_MIRROR_DEV_DIR:-$ROOT_DIR/.dev/webui}"
RELOAD=1
RESET_KEY=0

usage() {
    cat <<'EOF'
Usage: ./scripts/dev-webui.sh [OPTIONS]

Start a local WebUI development server with isolated, persistent state in
.dev/webui (or OLLAMA_MIRROR_DEV_DIR). The normal mirror and user config are
not modified.

Options:
  --reset-key       Generate a new admin key and revoke development sessions
  --no-reload       Disable Python auto-reload (static assets never need it)
  --host ADDRESS    Bind address (default: 127.0.0.1)
  --port PORT       Bind port (default: 8765)
  -h, --help        Show this help

Environment:
  OLLAMA_MIRROR_DEV_DIR             Development data directory
  OLLAMA_MIRROR_OLLAMA_HOST         Default Ollama daemon URL
  OLLAMA_MIRROR_OLLAMA_DEPLOYMENTS  Additional name=URL daemon targets

HTML/CSS/JS changes require only a browser refresh. Python changes restart the
server when auto-reload is enabled. The development admin key is printed only
on first run or after --reset-key; it is never stored in plaintext.
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --reset-key)
            RESET_KEY=1
            shift
            ;;
        --no-reload)
            RELOAD=0
            shift
            ;;
        --host)
            [[ $# -ge 2 ]] || { echo "--host requires an address" >&2; exit 2; }
            HOST="$2"
            shift 2
            ;;
        --port)
            [[ $# -ge 2 ]] || { echo "--port requires a port" >&2; exit 2; }
            PORT="$2"
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then
    PYTHON="$ROOT_DIR/.venv/bin/python"
else
    PYTHON="${PYTHON:-python3}"
fi

if ! "$PYTHON" -c 'import fastapi, uvicorn' >/dev/null 2>&1; then
    echo "Missing development dependencies. Run: pip install -e '.[dev]'" >&2
    exit 1
fi

mkdir -p "$DEV_DIR"
export OLLAMA_MIRROR_MIRROR_DIR="$DEV_DIR/mirror"
export OLLAMA_MIRROR_CONFIG_FILE="$DEV_DIR/config.toml"
export OLLAMA_MIRROR_API_HOST="$HOST"
export OLLAMA_MIRROR_API_PORT="$PORT"
export OLLAMA_MIRROR_WEBUI_ENABLED=true
export OLLAMA_MIRROR_WEBUI_COOKIE_SECURE="${OLLAMA_MIRROR_WEBUI_COOKIE_SECURE:-false}"
export WEBUI_RESET_ADMIN_KEY="$RESET_KEY"
export PYTHONPATH="$ROOT_DIR/src${PYTHONPATH:+:$PYTHONPATH}"

ADMIN_KEY="$("$PYTHON" - <<'PY'
import os

from ollama_mirror.config import Settings
from ollama_mirror.webui.state import WebUIState

settings = Settings()
settings.ensure_directories()
state = WebUIState(settings)
if os.environ.get("WEBUI_RESET_ADMIN_KEY") == "1":
    key = state.reset_admin_key()
else:
    key = state.bootstrap_admin()
if key:
    print(key)
PY
)"

DISPLAY_HOST="$HOST"
if [[ "$HOST" == "0.0.0.0" || "$HOST" == "::" ]]; then
    DISPLAY_HOST="127.0.0.1"
fi

cat <<EOF
Ollama Mirror WebUI development server
  URL:       http://$DISPLAY_HOST:$PORT/webui
  Username:  admin
  Data:      $DEV_DIR
  Daemon:    ${OLLAMA_MIRROR_OLLAMA_HOST:-http://127.0.0.1:11434}
  Reload:    $([[ "$RELOAD" == "1" ]] && echo enabled || echo disabled)
EOF
if [[ -n "$ADMIN_KEY" ]]; then
    echo "  Admin key: $ADMIN_KEY"
    echo "  Store this key now; it will not be shown on the next normal start."
else
    echo "  Admin key: existing key retained (use --reset-key to replace it)"
fi
if [[ "$HOST" != "127.0.0.1" && "$HOST" != "localhost" && "$HOST" != "::1" ]]; then
    echo "WARNING: legacy API routes are unauthenticated; use only a trusted development network." >&2
fi

COMMAND=(
    "$PYTHON" -m uvicorn ollama_mirror.api.app:create_app
    --factory
    --host "$HOST"
    --port "$PORT"
)
if [[ "$RELOAD" == "1" ]]; then
    COMMAND+=(--reload --reload-dir "$ROOT_DIR/src")
fi

exec "${COMMAND[@]}"
