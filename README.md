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
- Back up models to portable archives, restore them on another machine, or
  copy/load them directly from another mirror directory (for example a USB
  disk or network share).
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

To write a backup outside the mirror directory from a container, mount an
additional host path:

```bash
docker compose --profile cli run --rm -v /mnt/usb:/backup \
  cli mirror backup -o /backup/ollama-mirror.tar

docker compose --profile cli run --rm -v /mnt/usb:/backup \
  cli mirror restore /backup/ollama-mirror.tar --into-ollama
```

On Docker Desktop, replace host networking with
`--add-host=host.docker.internal:host-gateway`, set
`OLLAMA_MIRROR_OLLAMA_HOST=http://host.docker.internal:11434`, and publish the
API with `-p 127.0.0.1:8765:8765` (the Ollama daemon must also listen on an
address reachable from the container).

## Backup, sharing and restore

There are three related but distinct operations:

| Command | Purpose |
|---------|---------|
| `mirror backup` / `mirror restore` | Write a portable archive, then import it into another mirror. |
| `mirror copy --from DIR` | Copy models from another mirror directory into your local mirror. |
| `mirror import` | Load a model from a mirror into the Ollama daemon. |

### Backup a mirror or selected models

```bash
# Back up the whole mirror (the default output name includes a timestamp)
ollama-mirror mirror backup

# Back up selected models to a specific archive
ollama-mirror mirror backup qwen3:4b llama3.2:3b -o open-models.tar

# Hash all blobs before writing the archive (slower, but validates the backup)
ollama-mirror mirror backup --verify -o /mnt/usb/ollama-mirror.tar
```

Archives contain `backup.json`, an index, manifests and the required blobs.
They do not contain the catalog cache, locks or partial downloads. Write the
archive outside the mirror directory. Plain `.tar` is recommended because
model blobs are already compressed; `.tar.gz` is supported but usually slower
and barely smaller.

Copy the archive to another machine with `scp`, USB, a network share or any
other file-transfer mechanism. The archive is self-contained and does not
need internet access to restore.

### Restore on another machine

```bash
# Restore into the local mirror (no internet or Ollama daemon required)
ollama-mirror mirror restore /mnt/usb/open-models.tar

# Restore only selected tags from the archive
ollama-mirror mirror restore /mnt/usb/open-models.tar qwen3:4b

# Restore and immediately load the models into the running Ollama daemon
ollama-mirror mirror restore /mnt/usb/open-models.tar --into-ollama

# Or restore first and load later (also works offline)
ollama-mirror mirror import qwen3:4b
```

Restore validates archive paths and every manifest/blob SHA-256 before
committing the index. Existing identical tags are skipped; a tag with
*different* content is not replaced unless `--force` is supplied. Archives
are not extracted wholesale, so unexpected files, symlinks and path traversal
entries are rejected.

### Load a model shared from another mirror

If another person or machine shares an `ollama-mirror` directory (for example
`/mnt/shared/ollama_mirror`), you have two options.

Copy it into your own mirror first:

```bash
ollama-mirror mirror copy --from /mnt/shared/ollama_mirror qwen3:4b
ollama-mirror mirror import qwen3:4b
```

Or load it directly into Ollama without copying it into your local mirror:

```bash
ollama-mirror mirror import qwen3:4b --from /mnt/shared/ollama_mirror
```

Both commands work offline. `copy` is useful when you want to keep a local
copy; `import --from` is useful for a one-off restore from a shared disk.
Omitting the model names copies the entire source mirror.

### Disaster recovery checklist

1. Keep at least one backup archive (or a second mirror) on separate media.
2. Periodically run `ollama-mirror mirror verify` on the backup mirror.
3. On a fresh machine, install this tool and run
   `ollama-mirror mirror restore /path/to/archive.tar --into-ollama` (or
   `mirror restore` followed by `mirror import <model>`).
4. Refresh the catalog only when you need to discover new models; restoring
   and running mirrored models does not require internet access.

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