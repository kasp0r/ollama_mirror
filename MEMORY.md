# Repository memory

Last updated: 2026-12-25.

This file is a compact handoff for future coding agents. Update it whenever the
architecture, supported workflows, security model, storage layout or major
features change. Keep it factual and current rather than a historical changelog.

## Purpose

Ollama Mirror mirrors the public Ollama open-model library into a central,
content-addressed store. It supports two primary use cases:

1. Personal model mirroring and portable backups while online.
2. A LAN repository that loads mirrored models into one or more Ollama daemons
   without internet access.

It is not an OCI registry. Restores upload blobs and call `/api/create` through
each target's Ollama HTTP API; daemon model directories are never written
directly.

## Front-ends

- **CLI:** Typer, `ollama-mirror ...`.
- **TUI:** Textual tree, lazy tag loading, filtering, selection, mirror/import,
  deletion, backup/restore and configuration. Currently uses the `default`
  Ollama target.
- **FastAPI:** `ollama-mirror serve`, OpenAPI at `/docs`, background jobs and
  WebSocket progress.
- **WebUI:** local HTML/CSS/JS served at `/webui` by the same FastAPI process and
  Docker container. No Node.js build or CDN is needed. Includes authenticated
  configuration editing with shared TUI/CLI validation, effective-value display
  and environment-override warnings; changes require service restart.

## Core architecture

- `config.py`: pydantic-settings, environment/.env/TOML precedence and derived
  mirror paths.
- `config_service.py`: validated atomic config writes and connectivity checks.
- `references.py`: validated model references and digest/file naming.
- `registry.py`: manifests, resumable Range downloads, retries, digest checks
  and per-blob advisory locks.
- `mirror.py`: content-addressed blobs, manifests, locked atomic index updates,
  verification, garbage collection, backup/restore/copy and daemon imports.
- `catalog.py`: Ollama HTML scraping, stale-cache fallback and filtering. Cloud
  tags are hidden unless `include_cloud` is enabled.
- `service.py`: shared business logic, named Ollama target resolution,
  concurrent deployment inventories and per-target failure isolation.
- `jobs.py`: in-process jobs, per-blob/target byte aggregation, smoothed
  bandwidth, ETA, polling and WebSocket events.
- `api/`: legacy FastAPI routes and request schemas.
- `webui/`: authenticated WebUI routes, SQLite state, merged tree read model,
  streaming archive handling and static assets.

## Storage layout

```text
<mirror_dir>/
  mirror-index.json
  .mirror.lock
  .locks/                 # per-blob download locks
  blobs/sha256-<hex>
  manifests/<registry>/<namespace>/<model>/<tag>.json
  cache/catalog.json
  cache/tags/<model>.json
  state/
    webui.sqlite3         # credentials, sessions and audit log
    exports/              # completed WebUI backup archives
    uploads/              # temporary streamed restore uploads
```

Blobs are verified before atomic replacement. Backup restores validate member
paths/types, reject unexpected files and verify index/manifest/blob integrity.
Backup output cannot overwrite configuration, credentials or internal state;
only the dedicated `state/exports` subdirectory is allowed for WebUI archives.
SQLite and WAL files, model data, archives and development state are ignored by
Git/Docker.

## Ollama deployments

- `ollama_host` is the backward-compatible `default` target.
- `ollama_deployments` maps additional names to daemon URLs using TOML, JSON or
  comma-separated `name=URL` entries.
- CLI `--target` can be repeated for import/pull/restore operations.
- `daemon targets` reports target connectivity.
- `GET /api/v1/ollama/deployments` lists/checks targets.
- An unreachable target produces per-target/model failure results and does not
  block other targets.
- TUI status currently covers only the default target; WebUI/API/CLI support
  named targets.

## Security model

- First service startup generates an `admin` key and logs it once.
- `ollama-mirror webui reset-key` rotates the key and revokes WebUI sessions.
- Admin keys are stored only as salted PBKDF2-SHA256 hashes.
- Legacy HTTP and WebSocket API routes require `Authorization: Bearer <key>` by
  default (`api_auth_required=true`).
- Successful Bearer verification is cached against the current credential
  version to avoid repeated PBKDF2 during polling; rotation invalidates it,
  including across processes.
- Unauthenticated non-loopback binds are refused unless the explicit unsafe
  `api_allow_insecure_remote=true` override is set. CLI `--host` overrides cannot
  bypass this guard.
- WebUI sessions use hashed SQLite tokens, `HttpOnly`/`SameSite=Strict` cookies,
  expiry and per-session CSRF tokens for mutations.
- Login/API failures are throttled and audited. The SQLite DB is mode `0600` in
  a mode `0700` state directory.
- WebUI responses include CSP, frame, referrer, content-type and permissions
  headers. Set `webui_cookie_secure=true` behind HTTPS.
- Use TLS for remote access; authentication alone does not encrypt HTTP traffic.

## WebUI features

- Merged tree of online catalog families/tags, exact mirrored tags and installed
  tags from every configured daemon.
- Lazy online-tag loading, filtering, multi-tag selection and size summaries.
- Mirror and offline-import actions with target selection and per-target errors.
- Operations panel with percent, completed/total bytes, bandwidth and ETA.
- Persistent access/change audit table for logins, logouts, catalog access,
  mirror/import and backup/restore actions.
- **Configuration drawer:** edits the TUI's editable `OLLAMA_MIRROR_*` settings,
  validates schema/connectivity, atomically writes TOML and audits validate/save
  operations without logging values. It does not hot-reload the running process.
- **Backup/Restore drawer:** backup selected tags or the entire mirror, optional
  full verification, and download links in the drawer/Operations panel.
- Restore supports drag/drop and file selection for `.tar`, `.tar.gz` and `.tgz`.
- Restore uploads use `XMLHttpRequest.send(file)` and raw request-body streaming;
  neither browser nor server loads the whole archive into memory. Upload bytes,
  bandwidth and ETA are displayed.
- Backup downloads use chunked `FileResponse` and support HTTP Range requests.
- Uploads are SHA-256 inventoried and deleted after the restore job finishes.
- `webui_max_upload_bytes=0` means unlimited upload size; positive values set a
  cap. Disk-reserve checks also apply. Reverse proxies must permit large
  streaming bodies (for nginx: `client_max_body_size 0` and
  `proxy_request_buffering off`).
- Backup download entries depend on in-memory job history; download before a
  service restart. Completed archive files remain in `state/exports`.

## Jobs and downloads

- Mirror pulls preflight free disk space using remaining bytes, existing blobs,
  resumed `.part` files and `disk_space_reserve_bytes` (default 1 GB). Unknown
  sizes are reported and cannot be preflighted exactly.
- Job progress aggregates concurrent blobs and targets rather than jumping
  between individual blob totals.
- Verification events are counts, not bytes, and are excluded from bandwidth.
- Jobs are in-memory: restart loses job history and running jobs are cancelled.
  There is no persistent queue, cancellation endpoint or automatic offline-target
  retry yet.

## Development scripts

```bash
./scripts/dev-webui.sh                 # native auto-reloading WebUI at :8765
./scripts/dev-webui.sh --reset-key
./scripts/dev-docker.sh                # real Compose API/WebUI at :8766
./scripts/dev-docker.sh --no-build
./scripts/dev-docker.sh --reset-key
./scripts/dev-docker.sh --stop
```

Both scripts use isolated persistent state (`.dev/webui` and `.dev/docker`) and
do not modify the normal mirror/config. `dev-webui.sh` auto-reloads Python;
static assets need only a browser refresh. `dev-docker.sh` builds and starts the
real Compose container, waits for health, prints first-run key information and
supports custom host/port. Docker development uses Linux host networking.

Useful commands: `make check`, `make build`, `make hooks`, `pre-commit run
--all-files`, `docker compose config --quiet`.

## Validation and release state

- 97 tests currently cover unit/service/API/WebUI behavior, real HTML parser
  fixtures, authentication, streaming uploads/downloads and an actual archive
  round-trip through the mirror service.
- CI runs Ruff lint/format, mypy, tests and wheel/sdist builds on Python
  3.11/3.12, plus a Docker image build.
- Pre-commit hooks use the same local Ruff/mypy commands.
- A tag-driven release workflow checks tag/version agreement, runs tests, builds
  and uploads Python artifacts, publishes GHCR images and creates GitHub releases.
- Real validation used `smollm2:135m` (270.9 MB): real mirror, hash verification,
  offline daemon import, successful model run, verified backup and fresh-mirror
  restore. The test model was removed afterward. Details are in
  `docs/release-checklist.md`.
- The development Docker container was also built and verified healthy with
  first-key retrieval, API Bearer auth, WebUI login, a live catalog/daemon tree,
  backup download/Range request and restore upload. It uses `.dev/docker`.
- Package version is currently `0.1.0`; the planned first public tag is `v0.0.1`.
  Do not tag until the release checklist and version/changelog updates are done.

## Known limitations / likely next work

- Test multi-GB interrupted downloads and vision/projector or multi-layer models.
- Add browser end-to-end tests, including the backup/restore drawer.
- Exercise a fresh Docker volume with a real offline model import.
- Persist jobs and provide cancellation/retry semantics.
- Consider a TUI target selector and optional WebUI read-only roles.
- Per-deployment authentication/custom CAs are not implemented.
- Catalog scraping depends on Ollama HTML structure; keep real fixtures current.
- Linux-first file locking and host networking; other platforms need validation.
- MCP remains a future integration.

## Contribution invariants

- Network tests are mocked with respx; no network access in unit tests.
- Use async HTTP clients and `asyncio.to_thread` for blocking file operations.
- Preserve atomic writes, digest verification, path confinement and target
  failure isolation.
- Never commit credentials, `.env`, blobs, archives, SQLite/WAL files or models.
- Update `README.md`, `AGENTS.md`, `TODO.md`, relevant diagrams and this
  `MEMORY.md` when features or architecture change.
