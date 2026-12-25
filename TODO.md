# TODO / Development Plan

## Vision

A reliable, offline-first tool for curating a central mirror of Ollama's
**open model library**. It serves two primary use cases: personal model
mirroring/backup while online, and a LAN repository that loads mirrored models
into one or more Ollama deployments without internet. Users can browse/filter
the catalog in a TUI and automate the same operations through the CLI and API.
A future MCP server (or other clients) should reuse the same service layer.

Legend: `[x]` done in the initial scaffold, `[ ]` planned.

---

## Phase 0 - Repository foundation (current)

- [x] `AGENTS.md`, `README.md`, `TODO.md`, `pyproject.toml`, `.gitignore`.
- [x] Layered package layout: config, models, registry, daemon client, mirror,
      catalog, service, API, TUI, CLI.
- [x] Unit tests with mocked registry/daemon and HTML fixtures.
- [x] Add CI (GitHub Actions): lint, type-check, test on Python 3.11/3.12.
- [x] Add pre-commit hooks (`ruff`, `ruff-format`, `mypy`).
- [x] Add `Makefile`/`justfile` for common tasks.
- [x] Add MIT `LICENSE`, `DISCLAIMER.md`, `SECURITY.md`, and contribution docs.
- [ ] Publish development container / devcontainer definition.

**Exit criteria:** `pip install -e '.[dev]'`, `pytest`, `ruff check`, `mypy`
all pass on a clean checkout; CI is green.

---

## Phase 1 - Mirror engine (MVP)

### Registry and storage
- [x] Parse official, namespaced, tagged and fully-qualified model references.
- [x] Fetch manifests and config/layers from `registry.ollama.ai`.
- [x] Store blobs by SHA-256, share blobs between tags, keep manifests.
- [x] Resumable downloads (HTTP Range), retries, checksum verification.
- [x] Atomic index updates with an advisory lock.
- [x] `mirror pull`, `mirror list`, `mirror remove`, `mirror verify`.
- [x] Add disk-space preflight (estimate remaining bytes, account for resumed
      downloads and preserve a configurable free-space reserve).
- [ ] Verify behavior against a real multi-GB model and interrupted downloads.
- [ ] Add global bandwidth limiting (`--limit-rate`) and per-host concurrency.
- [ ] Support authenticated/private registries (token/basic auth, custom CA).
- [ ] Support registry mirrors/proxies and `registry_url` per model reference.
- [x] Add `mirror backup`/`mirror restore` for portable tar archives.
- [x] Add a SHA-256/size integrity inventory to backup metadata.
- [x] Add `mirror copy --from` to copy from another mirror directory.
- [x] Add `mirror import --from` to load directly from a shared mirror.
- [ ] Add `mirror export`/`mirror import-archive` aliases if users expect them.
- [ ] Add `mirror prune` for stale `.part` files and unreferenced blobs.
- [ ] Consider hardlink/reflink support when seeding a daemon model directory.
- [ ] Add structured logging and optional JSON logs.

### Offline restore
- [x] Upload missing blobs via Ollama API and create model from mirrored layers.
- [x] Preserve template, parameters, license, system prompt and adapters.
- [x] Test a small GGUF model against a real daemon, run it, and verify a
      backup/fresh-mirror restore (`docs/release-checklist.md`).
- [ ] Test restore against a real daemon, including vision/projector models.
- [ ] Handle multi-model-layer manifests and non-GGUF formats correctly.
- [ ] Verify created model digest/metadata matches the mirrored tag.
- [ ] Add `mirror import --all` and import by tag glob (`qwen3:*`).
- [ ] Add optional direct-seeding mode for a local daemon model directory
      (documented, opt-in, requires daemon stop/permissions).
- [ ] Investigate running a local read-only registry endpoint backed by the
      mirror so `ollama pull` can use it (`OLLAMA_REGISTRY`/custom host).
- [ ] Handle daemon version differences (older `/api/create` payloads).
- [ ] Add rollback/cleanup if a restore fails halfway through blob upload.

**Exit criteria:** mirror `qwen3:4b`, delete it from the daemon, disable
internet, restore it, and run `ollama run qwen3:4b` successfully. Kill a
multi-GB download mid-way and resume it without corruption. `mirror verify`
detects a deliberately corrupted blob.

---

## Phase 2 - Catalog, metadata and filtering

- [x] Scrape the public library (name, description, capabilities, parameter
      sizes, pulls, tag count, updated timestamp).
- [x] Scrape tag pages on demand (exact display size, context, quantization,
      digest, relative update date).
- [x] Cache catalog/tags under the mirror directory with a TTL.
- [x] Filter by text, capabilities, size range and update date.
- [x] Add current real-page library/tag excerpts as parser fixtures.
- [ ] Harden parsers against future layout changes.
- [ ] Add a background `catalog refresh --include-tags` with concurrency,
      rate limiting and resumable progress.
- [ ] Store exact tag sizes from registry manifests after mirroring and prefer
      them over scraped display sizes.
- [ ] Capture release dates more precisely (tag page timestamps/API where
      available); distinguish "released" from "updated".
- [ ] Add model family/architecture metadata (from config blobs) as a filter.
- [ ] Add "open/local only" toggle to exclude cloud-only entries.
- [ ] Add sorting by name, size, updated, pulls and downloaded size.
- [ ] Support community namespaces (`user/model`) in catalog/tag scraping.
- [ ] Add offline catalog mode: clearly mark stale/missing cache data.
- [ ] Consider a small SQLite index for faster queries over large catalogs.

**Exit criteria:** filters return correct results online and offline; a full
catalog + tags refresh is resumable and does not hammer ollama.com.

---

## Phase 3 - TUI

- [x] Catalog table with name/capability/size/date filters.
- [x] Selection, mirror action, offline import action, tag modal, progress/log.
- [x] Tree-based model/tag explorer with lazy-loaded tags, color markers and
      selection of individual tags.
- [x] Hide cloud tags by default (`include_cloud`, TUI `C` toggle).
- [x] Use `m` for mirroring, with a confirmation showing tag/model counts and
      estimated download size before any data is transferred.
- [x] Add Backup/Restore mirror operations to the Ctrl+P command palette.
- [ ] Improve the TUI workflow for single-model and multi-tag mirroring
      (clearer mode selection, review-before-download, queue summary).
- [ ] Consider an optional flat table view for users who prefer columns.
- [x] Shift+P "mirror all tags" shortcut with size summary and confirmation.
- [x] `l` shortcut to select/deselect catalog models installed in Ollama.
- [x] Configuration pane with schema/path validation and connectivity checks.
- [x] Delete mirrored models/tags from the TUI with confirmation.
- [ ] Add a dedicated mirrored-models view with verify/remove actions.
- [ ] Add a local daemon view (installed models, delete, pull online).
- [ ] Add a job/progress panel with per-blob progress, estimated time
      remaining and cancel support.
- [ ] Add confirmation dialogs for destructive actions.
- [ ] Add keyboard-driven sort and column visibility toggles.
- [ ] Add disk usage and daemon connectivity indicators to the header/footer.
- [ ] Add mouse support polish, responsive layout and a help screen.
- [ ] Add TUI snapshot/smoke tests using Textual's test pilot.
- [ ] Add accessibility/color-theme checks (no color-only status).

**Exit criteria:** a new user can discover, filter, mirror and offline-import a
model using only the TUI, including clear error messages when offline.

---

## Phase 4 - API service and job model

- [x] FastAPI app factory, OpenAPI, health/config/status endpoints.
- [x] Catalog, mirror, daemon and job endpoints.
- [x] Named Ollama deployment registry, connectivity checks, and target-aware
      import/pull endpoints with per-target failure isolation.
- [x] In-memory jobs with polling and WebSocket progress.
- [ ] Add a TUI deployment selector and an aggregate per-target model view.
- [x] Add generated admin Bearer authentication for legacy HTTP/WebSocket API
      routes, with hashed storage, rotation and fail-safe remote-bind behavior.
- [ ] Add per-deployment authentication and custom CA support where required.
- [ ] Persist job history (SQLite) across restarts.
- [ ] Add job cancellation (`DELETE /api/v1/jobs/{id}`).
- [ ] Add request validation limits (max models per request, path safety).
- [ ] Add generated API authentication keys (CLI generation, hashed storage,
      Bearer auth, rotation), plus TLS guidance and CORS configuration.
- [ ] Add generated API authentication keys (CLI generation, hashed storage,
      Bearer auth, rotation), plus TLS guidance and CORS configuration.
- [ ] Add a config write endpoint only if/when the API has authentication
      (the TUI/CLI currently use `config_service` directly).
- [ ] Add rate limiting and structured access logs.
- [ ] Add pagination to catalog/mirror list responses.
- [ ] Add `ETag`/cache headers for catalog responses.
- [x] Add authenticated streaming backup/restore endpoints with optional size
      limits, chunked downloads and HTTP Range support.
- [ ] Decide whether mirroring should use the existing `Job` abstraction or a
      dedicated persistent queue. Requirements: queued models/tags,
      configurable concurrency, priorities, pause/resume/cancel, per-item
      status and recovery after restart.
- [x] Add estimated time remaining to byte-based job types (download, upload,
      backup/restore, import and daemon pull), with unknown totals handled and
      smoothed throughput. Verification progress is count-based, not byte-based.
- [ ] Write API integration tests (TestClient + mocked registry/daemon).
- [ ] Document API versioning policy (`/api/v1`).

**Exit criteria:** TUI can optionally run against a remote API service; API is
safe to expose on a trusted LAN with a token; long jobs survive client
reconnects.

---

## Phase 4a - Authenticated WebUI

- [x] Serve an offline-capable local HTML/CSS/JS WebUI from FastAPI and the
      existing Docker `serve` container at `/webui`.
- [x] Generate a one-time admin key; store only salted PBKDF2 hashes and provide
      `webui reset-key` recovery with session revocation.
- [x] Persist hashed browser sessions and access/change audit history in
      SQLite, with cookie, CSRF and login rate-limit protections.
- [x] Merge online catalog tags, mirror tags and every daemon's installed tags
      into a lazy-loaded tree.
- [x] Add authenticated mirror/import actions and live bytes, bandwidth and ETA.
- [x] Add an isolated auto-reloading WebUI development launcher.
- [x] Add an isolated Docker Compose development launcher with health checks.
- [x] Smoke-test Docker auth, live tree, backup download/Range and restore upload.
- [x] Add an authenticated WebUI configuration editor sharing TUI editable fields, validation and audit logging.
- [x] Add a Backup/Restore drawer with whole-mirror or selected-tag archives,
      drag/drop streaming uploads, large-file progress and resumable downloads.
- [ ] Add browser end-to-end tests (Playwright) for login, tree and job views.
- [x] Extend generated-key/Bearer authentication to the legacy API and protect
      remote binds with an explicit insecure-override requirement.
- [ ] Add optional read-only users/roles if multi-user access is needed.
- [ ] Persist job history and resume/retry state alongside the WebUI database.

---

## Phase 5 - MCP integration

- [ ] Add `mcp` optional dependency and a `ollama-mirror-mcp` entry point.
- [ ] Implement MCP tools listed in `src/ollama_mirror/mcp/__init__.py` using
      the official MCP Python SDK (stdio transport first).
- [ ] Support both in-process (`MirrorService`) and remote (HTTP API) modes.
- [ ] Add MCP resources for the catalog, mirror index and job status.
- [ ] Add prompt templates for "recommend a model that fits my disk/RAM".
- [ ] Add MCP client configuration examples (Claude Desktop, etc.).
- [ ] Add MCP tool tests and security review (no arbitrary file/URL access).

**Exit criteria:** an MCP client can list/filter models, mirror a selected
model, check progress, and import it offline.

---

## Phase 6 - Hardening, packaging and release

- [ ] Threat model: path traversal, symlink attacks, malicious manifests,
      decompression bombs, registry redirects, SSRF, disk exhaustion.
- [ ] Enforce manifest/blob size limits and safe JSON parsing.
- [ ] Verify blob digests on read paths where practical (not just on download).
- [ ] Add file permission checks and clear errors for read-only mirror dirs.
- [ ] Test on Linux, macOS and Windows (or document unsupported platforms).
- [x] Add Dockerfile and docker-compose example (API + mounted mirror).
- [ ] Add systemd service/timer examples for scheduled catalog/mirror refresh.
- [ ] Publish multi-arch container images.
- [ ] Build wheels/sdist; publish to PyPI.
- [x] Add tag-driven release automation for tests, wheel/sdist artifacts, GHCR
      and GitHub releases; add the release checklist.
- [ ] Add a changelog (`CHANGELOG.md`).
- [ ] Add performance benchmarks: 100+ GB mirror, many tags, many blobs.
- [ ] Add backup/restore documentation for `mirror-index.json`.

---

## Future ideas

- Scheduled sync policies (e.g. "keep latest 3 tags of these 20 models").
- Model recommendation based on available RAM/VRAM/disk and task.
- Mirror-to-mirror sync over SSH/rsync/S3, including incremental backup
  archives that reference blobs already present at the destination.
- Deduplication across registries and local Ollama daemon stores.
- Web UI served by the API.
- Signature/provenance verification for models.
- Integration with `ollama launch`/model deployment workflows.
- Model evaluation/smoke-test after restore (e.g. generate a fixed prompt).

---

## Open questions

1. **Release date semantics:** Ollama exposes "updated" more reliably than
   "released". Should the UI show both when available, or treat first-seen
   date as release date?
2. **Cloud models:** Should cloud-only entries be hidden by default or shown
   with a clear "not mirrorable" badge?
3. **Custom registry restore:** Is serving the mirror as a local OCI registry
   worth the complexity compared with the blob-upload approach?
4. **Storage layout:** Keep the current Ollama-compatible layout, or add a
   SQLite/blob-store abstraction to support S3 and other backends?
5. **Remote API security:** What is the minimum acceptable auth for LAN use?
   Should generated API keys be required by default even on localhost, and
   how should key storage, rotation and multiple clients work?
6. **Windows support:** Is `fcntl` locking acceptable (Linux-first), or should
   we abstract locking behind a cross-platform implementation?
7. **Catalog source:** Should we rely on scraping, or maintain a community
   metadata repository to reduce breakage and improve release metadata?

8. **Mirroring queue:** Should queued downloads be a first-class persistent
   queue or a set of `Job` records? What ordering, priority and recovery
   semantics do users expect?
9. **ETA accuracy:** Should ETAs be based on bytes, files, or a weighted mix?
   How should unknown sizes and variable network/disk throughput be surfaced?
