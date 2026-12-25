#!/usr/bin/env bash
# Build and run the real Docker Compose API/WebUI service for development.
set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PROJECT="${OLLAMA_MIRROR_DOCKER_PROJECT:-ollama-mirror-webui-dev}"
DEV_DIR="${OLLAMA_MIRROR_DOCKER_DIR:-$ROOT_DIR/.dev/docker}"
HOST="${OLLAMA_MIRROR_API_HOST:-127.0.0.1}"
PORT="${OLLAMA_MIRROR_DOCKER_PORT:-8766}"
BUILD=1
RESET_KEY=0
STOP=0

usage() {
    cat <<'EOF'
Usage: ./scripts/dev-docker.sh [OPTIONS]

Build and start the real Docker Compose API/WebUI service with isolated,
persistent state in .dev/docker. The container remains running for manual
browser testing at http://127.0.0.1:8766/webui by default.

Options:
  --host ADDRESS  Bind address (default: 127.0.0.1)
  --port PORT     Host/container API port (default: 8766)
  --no-build      Reuse the existing ollama-mirror:local image
  --reset-key     Reset the container's admin key after startup
  --stop          Stop and remove the development Compose container
  -h, --help      Show this help

Environment:
  OLLAMA_MIRROR_DOCKER_DIR           Development Docker data directory
  OLLAMA_MIRROR_DOCKER_PORT          Default port
  OLLAMA_MIRROR_DOCKER_PROJECT       Compose project name
  OLLAMA_MIRROR_OLLAMA_HOST          Default Ollama daemon URL
  OLLAMA_MIRROR_OLLAMA_DEPLOYMENTS   Additional name=URL daemon targets

Linux host networking is used, matching compose.yaml. The first admin key is
printed from the container logs; later starts retain the existing key.
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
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
        --no-build)
            BUILD=0
            shift
            ;;
        --reset-key)
            RESET_KEY=1
            shift
            ;;
        --stop)
            STOP=1
            shift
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

COMPOSE=(docker compose -p "$PROJECT")
if [[ "$STOP" == "1" ]]; then
    "${COMPOSE[@]}" down --remove-orphans
    echo "Stopped $PROJECT; data remains in $DEV_DIR"
    exit 0
fi

if [[ "$(uname -s)" != "Linux" ]]; then
    echo "This launcher currently requires Linux host networking." >&2
    echo "On Docker Desktop, follow the Docker Desktop notes in README.md." >&2
    exit 1
fi
for command in docker curl; do
    command -v "$command" >/dev/null || { echo "Missing command: $command" >&2; exit 1; }
done
docker info >/dev/null

mkdir -p "$DEV_DIR"
export OLLAMA_MIRROR_HOST_DIR="$DEV_DIR"
export OLLAMA_MIRROR_UID="$(id -u)"
export OLLAMA_MIRROR_GID="$(id -g)"
export OLLAMA_MIRROR_API_HOST="$HOST"
export OLLAMA_MIRROR_API_PORT="$PORT"
export OLLAMA_MIRROR_OLLAMA_HOST="${OLLAMA_MIRROR_OLLAMA_HOST:-http://127.0.0.1:11434}"
export OLLAMA_MIRROR_API_AUTH_REQUIRED=true
export OLLAMA_MIRROR_API_ALLOW_INSECURE_REMOTE=false
export OLLAMA_MIRROR_WEBUI_ENABLED=true

UP=(up -d)
if [[ "$BUILD" == "1" ]]; then
    UP+=(--build)
else
    UP+=(--no-build)
fi
UP+=(api)
"${COMPOSE[@]}" "${UP[@]}"

DISPLAY_HOST="$HOST"
if [[ "$HOST" == "0.0.0.0" || "$HOST" == "::" ]]; then
    DISPLAY_HOST="127.0.0.1"
fi
READY=0
for _ in $(seq 1 80); do
    if curl -fsS "http://$DISPLAY_HOST:$PORT/health" >/dev/null 2>&1; then
        READY=1
        break
    fi
    sleep 0.25
done
if [[ "$READY" != "1" ]]; then
    echo "Container did not become healthy; recent logs:" >&2
    "${COMPOSE[@]}" logs --tail=80 api >&2
    exit 1
fi

if [[ "$RESET_KEY" == "1" ]]; then
    "${COMPOSE[@]}" exec -T api ollama-mirror webui reset-key
fi

cat <<EOF
Ollama Mirror Docker development server is ready
  URL:       http://$DISPLAY_HOST:$PORT/webui
  API docs:  http://$DISPLAY_HOST:$PORT/docs
  Username:  admin
  Data:      $DEV_DIR
  Daemon:    $OLLAMA_MIRROR_OLLAMA_HOST
  Logs:      docker compose -p $PROJECT logs -f api
  Stop:      ./scripts/dev-docker.sh --stop
EOF

if [[ "$RESET_KEY" == "0" ]]; then
    KEY_LINE="$("${COMPOSE[@]}" logs --no-log-prefix api 2>/dev/null | grep 'Admin key generated' | tail -1 || true)"
    if [[ -n "$KEY_LINE" ]]; then
        echo "  $KEY_LINE"
    else
        echo "  Admin key: existing key retained (use --reset-key to replace it)"
    fi
fi
if [[ "$HOST" != "127.0.0.1" && "$HOST" != "localhost" && "$HOST" != "::1" ]]; then
    echo "WARNING: remote Docker access uses HTTP unless TLS is configured; protect admin credentials." >&2
fi
