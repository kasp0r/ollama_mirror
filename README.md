# Ollama Mirror

Mirror the [Ollama open model library](https://ollama.com/library) to local
storage and restore models into an Ollama daemon when you are offline.

The default mirror location is **`/mnt/8tb/backups/ollama_mirror`** and is
configurable with `OLLAMA_MIRROR_MIRROR_DIR`.

## Features

- Browse the open model catalog with filters for name, capability/type,
  size and release/update date.
- Mirror models directly from the Ollama registry (the daemon is not required
  and models are not duplicated in its storage).
- Content-addressed, deduplicated storage with resumable downloads and
  SHA-256 verification.
- Restore models into any reachable Ollama daemon without internet access and
  without write access to the daemon's model directory.
- Interactive Textual TUI, scriptable CLI, and a FastAPI service with
  background jobs/WebSocket progress for future MCP integration.

## Installation

```bash
cd /path/to/ollama_mirror
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
```

Python 3.11+ is required. The mirror directory should be on a filesystem with
plenty of free space (model blobs can be tens or hundreds of GB).

## Quick start

```bash
# Check the daemon and mirror
ollama-mirror status

# Cache the catalog (internet required)
ollama-mirror catalog refresh

# Browse/filter
ollama-mirror catalog list --query qwen --capability tools --max-size-gb 16
ollama-mirror tui

# Mirror models
ollama-mirror mirror pull qwen3:4b llama3.2:3b
ollama-mirror mirror list

# Verify the mirror (hashes every blob)
ollama-mirror mirror verify

# Later, even without internet, load a model into Ollama
ollama-mirror mirror import qwen3:4b
ollama run qwen3:4b
```

## Docker

A container image and Compose setup are provided. The image is Linux-first and
uses host networking so it can reach an Ollama daemon bound to the host's
`127.0.0.1:11434`. The mirror directory is bind-mounted at `/data`.

```bash
# Build the image
docker build -t ollama-mirror:local .

# Or use Compose (API on http://127.0.0.1:8765)
cp .env.example .env       # adjust paths/UID/GID if needed
docker compose up -d --build api
docker compose logs -f api

# Interactive TUI
docker compose --profile tui run --rm tui

# One-off CLI commands
docker compose --profile cli run --rm cli mirror pull qwen3:4b
docker compose --profile cli run --rm cli mirror list
docker compose --profile cli run --rm cli mirror import qwen3:4b
```

`OLLAMA_MIRROR_HOST_DIR` defaults to `/mnt/8tb/backups/ollama_mirror`. Create
that directory before starting the container and set
`OLLAMA_MIRROR_UID`/`OLLAMA_MIRROR_GID` to its owner (`id -u`, `id -g`) so the
container can write to it. The API has no authentication; the
Compose file binds it to localhost. Do not expose it on a public interface
without adding authentication and TLS.

Without Compose:

```bash
docker run --rm --network host \
  -v /mnt/8tb/backups/ollama_mirror:/data \
  -e OLLAMA_MIRROR_OLLAMA_HOST=http://127.0.0.1:11434 \
  ollama-mirror:local mirror list

docker run --rm -it --network host \
  -v /mnt/8tb/backups/ollama_mirror:/data \
  ollama-mirror:local tui

docker run --rm --network host \
  -v /mnt/8tb/backups/ollama_mirror:/data \
  -e OLLAMA_MIRROR_API_HOST=127.0.0.1 \
  ollama-mirror:local serve
```

On Docker Desktop, replace host networking with
`--add-host=host.docker.internal:host-gateway`, set
`OLLAMA_MIRROR_OLLAMA_HOST=http://host.docker.internal:11434`, and publish the
API with `-p 127.0.0.1:8765:8765` (the Ollama daemon must also listen on an
address reachable from the container).

## TUI

```bash
ollama-mirror tui
```

Key bindings: `/` search, `space` select, `a` select all filtered, `p` mirror
selected, `i` import selected into Ollama, `enter` view/mirror tags, `r`
refresh, `q` quit. Filters are available for name, capability, size and update
date. The TUI works from the cache and the mirror when offline.

## API service

```bash
ollama-mirror serve                 # http://127.0.0.1:8765
# OpenAPI docs: http://127.0.0.1:8765/docs
```

Examples:

```bash
curl http://127.0.0.1:8765/health
curl 'http://127.0.0.1:8765/api/v1/catalog/models?text=qwen&max_size_gb=16'
curl -X POST http://127.0.0.1:8765/api/v1/mirror/pull \
  -H 'content-type: application/json' \
  -d '{"models": ["qwen3:4b"]}'
curl http://127.0.0.1:8765/api/v1/jobs
```

Long-running calls return a job. Poll `GET /api/v1/jobs/{id}` or connect to
`WS /api/v1/jobs/{id}/events` for progress. The service is unauthenticated and
binds to localhost by default; add authentication/TLS before exposing it.

## Configuration

Settings can be supplied via environment variables or a `.env` file:

| Variable | Default |
|----------|---------|
| `OLLAMA_MIRROR_MIRROR_DIR` | `/mnt/8tb/backups/ollama_mirror` |
| `OLLAMA_MIRROR_OLLAMA_HOST` | `http://127.0.0.1:11434` |
| `OLLAMA_MIRROR_REGISTRY_URL` | `https://registry.ollama.ai` |
| `OLLAMA_MIRROR_CATALOG_BASE_URL` | `https://ollama.com` |
| `OLLAMA_MIRROR_MAX_CONCURRENT_DOWNLOADS` | `3` |
| `OLLAMA_MIRROR_API_HOST` / `OLLAMA_MIRROR_API_PORT` | `127.0.0.1` / `8765` |

## How offline restore works

A mirrored tag consists of an OCI-style manifest plus config/layer blobs. To
restore, the tool uploads only the blobs the daemon does not already have and
then calls `/api/create` with the model files, template, parameters, license and
system prompt from the mirror. The daemon does not need internet access, and
the mirror does not need to be on the same filesystem as the daemon.

## Development

```bash
pytest
ruff check .
mypy src
```

See [AGENTS.md](AGENTS.md) for architecture and contribution conventions and
[TODO.md](TODO.md) for the development roadmap.

## License

MIT. Model weights are subject to their respective licenses.