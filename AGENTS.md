# AGENTS.md

Guidance for AI coding agents and human contributors working on **ollama-mirror**.

> This is an independent, unofficial project. It is not an official Ollama
> repository and is not affiliated with or endorsed by Ollama or any model
> publisher. The software is provided without warranty; see
> [DISCLAIMER.md](DISCLAIMER.md) and [LICENSE](LICENSE).

## Project purpose

`ollama-mirror` mirrors the [Ollama open model library](https://ollama.com/library)
into a user-selected directory (default `./data/ollama_mirror`). It has two
primary use cases:

1. **Personal mirror/backup:** download and preserve open models while online,
   including portable backup archives, without requiring an Ollama daemon.
2. **LAN repository:** keep a central mirror and load its models into one or
   more named Ollama deployments without internet access. Target failures are
   isolated so one offline daemon does not block the others.

Ollama Mirror is not an OCI registry. It restores through each target's Ollama
HTTP API and never writes directly to daemon model directories.

It is a Python 3.11+ project with four front-ends over one service layer:

1. A Textual TUI (`ollama-mirror tui`)
2. A Typer CLI (`ollama-mirror ...`)
3. A FastAPI service (`ollama-mirror serve`) that can restore the central
   mirror into multiple named Ollama deployments.
4. An authenticated WebUI served by that same FastAPI process at `/webui`.

The TUI currently operates on the `default` deployment. The CLI and API can
select one or more named targets; an offline target must not block the others.

A future MCP server should call the same service layer or the HTTP API.

## Architecture

```text
src/ollama_mirror/
  config.py          Settings (env vars, .env, user TOML config)
  config_service.py  Config file read/write, validation and connectivity checks
  models.py          Shared pydantic models and filter/job types
  references.py      Model reference parsing and validation
  registry.py        Ollama registry client (manifests + resumable blob downloads)
  ollama.py          Ollama daemon API client (tags, pull, blobs, create)
  mirror.py          Content-addressed mirror store, verification, offline import
                     (stats include disk used/free and mirror blob usage)
  catalog.py         Ollama library scraper/cache and catalog filtering
                     (cloud tags are excluded unless include_cloud is set)
  service.py         MirrorService - business logic shared by all front-ends;
                     resolves named Ollama targets and isolates target failures
  jobs.py            In-process background job manager for the API
  api/               FastAPI app, routes, request schemas
  webui/             Session-protected WebUI API, SQLite credentials/sessions/
                     audit log, config editor, merged tree read model, streaming
                     backup/restore archives, local HTML/CSS/JS assets
  tui/               Textual UI (tree explorer with lazy-loaded tag leaves,
                     color/status markers, size-aware mirror confirmation,
                     command-palette backup/restore, config, storage,
                     deletion, progress)
  mcp/               Reserved for the future MCP server
  cli.py             Typer CLI
tests/               pytest suite (network is mocked with respx)
Dockerfile           Container image (non-root, /data volume)
compose.yaml         API/TUI/CLI services with host networking
LICENSE / DISCLAIMER.md / SECURITY.md / CONTRIBUTING.md
```

### Data flow

- **Mirror:** registry manifest -> download config/layers by digest -> verify
  SHA-256 -> write blob + manifest -> update `mirror-index.json` under lock.
- **Offline import:** read mirrored manifest -> upload missing blobs to the
  selected daemon(s) (`POST /api/blobs/<digest>`) -> create model
  (`POST /api/create`). `ollama_host` is the `default` target and
  `ollama_deployments` maps additional names to daemon URLs. This deliberately
  does **not** write to any daemon's model directory.
- **Backup/sharing:** `mirror backup` writes a tar archive containing an index,
  manifests and blobs. `mirror restore` validates and merges it into a mirror;
  `mirror copy --from` copies from another mirror directory. `mirror import
  --from` reads a shared mirror directly without copying it locally.
- **Catalog:** scrape `ollama.com/library` and `/library/<model>/tags`, cache
  under `<mirror_dir>/cache`, and filter through `OllamaCatalog.filter_models`.

## Development setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
pytest
ruff check .
mypy src
```

Run the tool:

```bash
ollama-mirror status
ollama-mirror config show
ollama-mirror config validate
ollama-mirror catalog refresh
ollama-mirror mirror pull qwen3:4b
ollama-mirror mirror import qwen3:4b
ollama-mirror tui
ollama-mirror serve

# Isolated WebUI development server (persistent .dev/webui state)
./scripts/dev-webui.sh
./scripts/dev-webui.sh --reset-key

# Real Docker Compose development server (persistent .dev/docker state)
./scripts/dev-docker.sh
./scripts/dev-docker.sh --stop

# Docker (Linux host networking; mirror mounted at /data)
docker build -t ollama-mirror:local .
docker compose up -d --build api
docker compose --profile tui run --rm tui
docker compose --profile cli run --rm cli mirror list

## Conventions and invariants

- **Async first.** Network operations use `httpx.AsyncClient`; blocking file
  hashing/writes are wrapped in `asyncio.to_thread` where they run on the event
  loop.
- **Pydantic at boundaries.** New API/service inputs and outputs should be
  pydantic models in `models.py` or `api/schemas.py`.
- **Config precedence is explicit.** Constructor args > environment > `.env` >
  user TOML (`OLLAMA_MIRROR_CONFIG_FILE`, default XDG config path) > defaults.
  Write config through `config_service` so it is validated and atomic.
- **Content-addressed storage.** Blobs are named `sha256-<hex>` and must be
  verified before being moved into place. Never trust a download without a
  digest check. The mirror index stores each blob's digest and each manifest's
  SHA-256; backup archives also carry a SHA-256/size inventory for every file.
- **Atomic writes.** Write to a temporary file and use `os.replace`. The mirror
  index is protected by an `fcntl` lock in `MirrorStore._locked`.
- **Resume safely.** Partial downloads use fixed `.part` files, per-blob advisory locks and HTTP Range
  requests. Do not remove `.part` files belonging to another live process.
- **No daemon directory writes.** Restoring must use the Ollama HTTP API so it
  works when the daemon runs as another user or on another machine.
- **No destructive surprises.** `remove` must only delete blobs unreferenced by
  another mirrored tag (`garbage_collect`). The CLI asks for confirmation.
- **Backup archives are untrusted input.** Restore must validate tar member
  paths/types, reject unexpected files, and verify every manifest/blob digest.
  Never extract an archive wholesale into the mirror directory.
- **Offline first.** Anything that can work from the mirror (import, verify,
  list) must not require internet access.
- **No network in unit tests.** Use `respx` and the HTML fixtures in
  `tests/fixtures/`.
- **Logging over print.** Library code uses `logging`/progress callbacks; only
  the CLI may print with Rich.

## Mirror layout

```text
<mirror_dir>/
  mirror-index.json
  .mirror.lock
  blobs/sha256-<hex>
  manifests/<registry>/<namespace>/<model>/<tag>.json
  cache/catalog.json
  cache/tags/<model>.json
  state/webui.sqlite3
  state/exports/       # completed WebUI backup archives
  state/uploads/       # temporary streamed restore uploads
```

## Adding a feature

1. Add/extend models in `models.py`.
2. Implement the operation in `MirrorService` (or a lower-level module).
3. Expose it through CLI, API and TUI as appropriate.
4. Add tests with mocked network/daemon.
5. Update `README.md`, this file, `TODO.md`, relevant diagrams and `MEMORY.md`.

## API/MCP notes

- OpenAPI is available at `/docs` and `/openapi.json` when the API is running.
- Long-running operations return a `Job`; poll `GET /api/v1/jobs/{id}` or use
  the WebSocket `WS /api/v1/jobs/{id}/events`. Jobs aggregate per-blob bytes
  and expose smoothed bandwidth/ETA when totals are known.
- The WebUI uses separate `/api/v1/webui` routes with an SQLite-backed admin
  login, `HttpOnly`/`SameSite=Strict` sessions and CSRF-protected mutations.
  Backup archives are streamed with `FileResponse` (including Range support);
  restore uploads use raw request-body streaming to temporary files rather than
  multipart or in-memory buffering. `webui_max_upload_bytes=0` disables the
  application upload cap; reverse proxies must also allow large streaming bodies.
  Legacy `/api/v1` HTTP and WebSocket routes require the same generated admin
  key through `Authorization: Bearer <key>` when `api_auth_required` is true
  (the default). Successful Bearer verification is cached only against the
  current credential version so polling does not repeatedly compute PBKDF2.
- The planned MCP tools are listed in `src/ollama_mirror/mcp/__init__.py`.

## Security and safety

- Validate model references (`references.py`) before using them in paths/URLs.
- Never commit secrets, credentials, `.env` files, model blobs or backup
  archives. `.gitignore` and `.dockerignore` contain protective patterns, but
  review staged files before committing.
- Never interpolate unvalidated input into filesystem paths.
- Do not add telemetry or external calls beyond the configured registry,
  catalog and Ollama daemon.
- The API requires Bearer admin-key authentication by default. Bind it to
  localhost and use TLS for remote access. `api_allow_insecure_remote=true` is
  required to disable authentication on a non-loopback bind and is intentionally
  an unsafe, explicit override.
- The WebUI has its own authenticated/audited session API. Use an authenticated
  TLS reverse proxy or equivalent network controls for LAN deployment and set
  `webui_cookie_secure` when HTTPS is enabled.
- Never log or commit the WebUI admin key after its intentional one-time
  generation/reset output. Store only PBKDF2 key hashes and hashed session
  tokens in `state/webui.sqlite3`; keep that database out of backups/commits.
- Model files are large; mirror pulls preflight free disk space against
  remaining bytes and `disk_space_reserve_bytes`. Unknown manifest sizes are
  reported and cannot be preflighted exactly.

## Useful environment variables

| Variable | Default |
|----------|---------|
| `OLLAMA_MIRROR_MIRROR_DIR` | `./data/ollama_mirror` |
| `OLLAMA_MIRROR_OLLAMA_MODELS_DIR` | auto-detect `~/.ollama/models` |
| `OLLAMA_MIRROR_INCLUDE_CLOUD` | `false` |
| `OLLAMA_MIRROR_CONFIG_FILE` | `~/.config/ollama-mirror/config.toml` |
| `OLLAMA_MIRROR_OLLAMA_HOST` | `http://127.0.0.1:11434` (`default` target) |
| `OLLAMA_MIRROR_OLLAMA_DEPLOYMENTS` | `{}` (JSON object or comma-separated `name=URL`) |
| `OLLAMA_MIRROR_REGISTRY_URL` | `https://registry.ollama.ai` |
| `OLLAMA_MIRROR_CATALOG_BASE_URL` | `https://ollama.com` |
| `OLLAMA_MIRROR_API_HOST` / `_PORT` | `127.0.0.1` / `8765` |
| `OLLAMA_MIRROR_MAX_CONCURRENT_DOWNLOADS` | `3` |