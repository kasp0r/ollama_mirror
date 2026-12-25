# Ollama Mirror

**Keep open Ollama models available even when the internet—or the registry—is not.**

Ollama Mirror is an offline-first model repository for the open model library. It downloads models once into a verified, content-addressed local store, preserves them as durable backups, and loads them into one or more Ollama deployments when you need them—without requiring access to the upstream registry.

For an individual user, it is a personal model vault. For a team or lab, it becomes a LAN distribution point for Ollama deployments. The same workflows are available through an authenticated WebUI, interactive TUI, CLI and automation API.

![Ollama Mirror WebUI](docs/images/webui-screenshot.png)

[![CI](https://github.com/kasp0r/ollama_mirror/actions/workflows/ci.yml/badge.svg)](https://github.com/kasp0r/ollama_mirror/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

> **Unofficial project.** This is not an official Ollama repository and is not
> affiliated with, endorsed by, or maintained by Ollama or any model publisher.
> Use it at your own risk. See [DISCLAIMER.md](DISCLAIMER.md).

## Why Ollama Mirror?

- **Mirror once, use repeatedly.** Download open models before connectivity is lost, then recreate them from local storage.
- **Distribute across multiple daemons.** Push selected mirrored tags to a local daemon, a lab server or a remote LAN target without each daemon downloading them again.
- **Protect against upstream and local failures.** Content-addressed storage, resumable transfers, SHA-256 verification and portable backup archives preserve the models you depend on.
- **Keep operations visible and controlled.** See online, mirrored and installed status; track bytes, bandwidth and ETA; and review audited actions in the WebUI.
- **Use the interface that fits the job.** Work interactively in the TUI, automate with the CLI, inspect visually in the WebUI or integrate through the HTTP API.

The default mirror location is **`./data/ollama_mirror`** (the same example
used in `.env.example`) and is configurable with `OLLAMA_MIRROR_MIRROR_DIR`.
Change it to a location suitable for your system.

### What it is—and is not

Ollama Mirror is a cache, backup vault and orchestration layer for Ollama open
models. It is **not an OCI registry**, does **not** host or run models itself,
and does not write directly to an Ollama daemon's model directory. It restores
models through the Ollama HTTP API. Your daemons remain responsible for model
execution.

### Choose an interface

| Interface | Best for |
|-----------|----------|
| WebUI | Visual catalog browsing, multi-daemon deployment, backup/restore and audit history |
| TUI | Fast interactive discovery, tag selection and keyboard-driven operations |
| CLI | Scripts, shell workflows, automation and repeatable operations |
| HTTP API | Service integration, LAN clients and future MCP tooling |

### Security and trust boundaries

| Component | Trust model |
|-----------|-------------|
| Ollama registry | Untrusted transport; every downloaded blob and manifest is digest-verified. |
| Backup archives | Treated as untrusted input; paths, member types and SHA-256/size inventories are validated before restore writes anything. |
| Ollama daemons | Trusted to store and run models. Ollama Mirror never writes directly to their model directories; it uploads blobs and calls `/api/create`. |
| WebUI | Protected by a generated admin key, hashed sessions/credentials, CSRF protection and login throttling. |
| Legacy API | Requires the same generated key as a Bearer credential by default. Disable it only behind an explicitly trusted boundary. |
| LAN access | Use TLS, a VPN, or an authenticated reverse proxy. The API containing admin credentials must not travel as plaintext over an untrusted network. |

The WebUI and API are orchestration tools, not model sandboxes. Model safety
depends on the daemon, model publisher and your own isolation choices.
Backup archives are also not encrypted by Ollama Mirror; protect them like
other sensitive model assets.

### Compatibility and support

| Area | Support status |
|------|----------------|
| Operating systems | Linux is the supported and CI-tested platform. Docker on Linux is supported. macOS is expected to work but is not CI-tested. Native Windows is not currently supported because mirror locking uses Unix `fcntl`. |
| Python | 3.11 and 3.12. CI tests both on Linux. |
| Ollama daemon | Tested with Ollama 0.40.25. Compatibility requires the daemon HTTP API (`/api/version`, `/api/tags`, `/api/show`, `/api/blobs/*`, `/api/create`); older or modified daemons may behave differently. |
| Model content | Standard Ollama library manifests, including GGUF layers, are the primary target. The small `smollm2:135m` model has been mirrored, imported, run, backed up and restored. Vision/projector and uncommon multi-layer layouts still need broader real-daemon validation. |
| Cloud-tagged models | Hidden by default. They are published for cloud-hosted Ollama infrastructure and are generally not useful for local offline execution. |
| Registries | `registry.ollama.ai` is the supported upstream. `registry_url` can select a compatible registry, but private registry authentication and per-reference registry selection are not currently supported. |
| Browsers | Modern Chromium, Firefox and Safari. The WebUI uses no CDN or Node.js runtime. |
| Horizontal scaling | A single mirror can serve multiple daemons, but concurrent writers should use separate mirror directories or accept last-writer-wins index updates; distributed coordination is not yet implemented. |

## Primary use cases

### 1. Personal mirror and backup while online

A user downloads open models into durable, deduplicated storage and optionally
creates portable backup archives. No Ollama daemon is needed for mirroring or
backup:

```bash
ollama-mirror mirror pull qwen3:4b
ollama-mirror mirror backup --verify -o ollama-models.tar
```

The mirror and its backups remain usable later without internet.

### 2. Local LAN repository for Ollama deployments

A mirror host acts as the central model repository for one or more Ollama
daemons on the LAN. It needs internet access only while discovering or
mirroring models. Afterwards, it can load those models into reachable targets
without internet:

```bash
ollama-mirror mirror import qwen3:4b --target default
ollama-mirror mirror import qwen3:4b --target office --target edge
```

### Choosing your path

| Goal | Use this path |
|------|---------------|
| Keep a personal offline copy | `mirror pull`, then `mirror backup --verify` |
| Load one model into this host's Ollama daemon | `mirror pull`, then `mirror import` |
| Keep several daemons on one LAN in sync | Configure `ollama_deployments`, then repeat `--target` for each daemon |
| Recover on a fresh machine | Restore a verified backup, then import it into Ollama |
| Share models with another machine without internet | Copy an archive or mirror directory, restore it, then import |
| Automate imports or backups | WebUI job API or Legacy API with Bearer authentication |
| Explore what is mirrored and installed | TUI or authenticated WebUI |

Each target receives blobs through its own Ollama HTTP API, and an offline
target does not block the others. The FastAPI service exposes the same
operation as an authenticated background job for LAN automation. This is a LAN
distribution workflow, not Ollama pull-through caching: targets never fetch
directly from Ollama Mirror, and the repository host must be able to reach
each selected daemon.

Ollama Mirror is **not an OCI registry** and targets do not pull from it
directly. Remote LAN clients must use the generated admin key as an API Bearer
credential. Use TLS (normally through a reverse proxy) so keys, sessions and
model operations are not sent in plaintext.

## Features

- Browse the open model catalog in a tree (model families with lazy-loaded
  tag leaves) with filters for name, capability/type, size and update date.
- See mirrored and Ollama-installed models at a glance with color markers and
  `✓` indicators. Cloud tags (`cloud`, `*-cloud`) are hidden by default and
  can be toggled with `C`.
- Mirror models directly from the Ollama registry (the daemon is not required
  and models are not duplicated in its storage).
- Preflight downloads against free disk space, accounting for existing and
  partially downloaded blobs and a configurable safety reserve.
- Content-addressed, deduplicated storage with resumable downloads and
  SHA-256 verification.
- Restore models into any reachable Ollama daemon without internet access and
  without write access to the daemon's model directory.
- Configure multiple named Ollama deployments, check their connectivity, and
  import the same mirrored tags to selected targets. An offline target is
  reported independently and does not block the others.
- Back up models to portable archives, restore them on another machine, or
  copy/load them directly from another mirror directory (for example a USB
  disk or network share).
- Review every mirror operation before it starts: the TUI shows the number
  of tags/models and estimated download size, with unknown sizes reported
  honestly.
- Use the TUI command palette (`Ctrl+P`) for backup, restore, mirror-all-tags
  and cloud visibility.
- Interactive Textual TUI, scriptable CLI, and a FastAPI service with
  background jobs/WebSocket progress for future MCP integration.
- Authenticated WebUI with a model/tag tree, per-daemon status, mirror/import
  actions, live bandwidth and ETA, and a persistent access/change audit log.

## Why not just…?

| Alternative | Where it fits | What Ollama Mirror adds |
|-------------|---------------|------------------------|
| `ollama pull` on every daemon | Simple online installation | One shared verified cache, offline restore, central visibility and one-click/multi-target deployment |
| OCI registry proxy/cache | Organizations already operating a registry | No OCI registry required; pushes through each daemon's Ollama API instead of teaching it a new pull protocol |
| Copying `$OLLAMA_MODELS` between hosts | Emergency file-level migration | Verified manifests/blobs, safe multi-target restore, no direct writes into a running daemon's model store |
| Plain `tar` of `blobs/` | Minimal personal backup | Resumable downloads, integrity checks, restore validation, model metadata and a guided workflow |
| Re-downloading after model loss | When internet is always available | Predictable offline recovery and bandwidth reuse across daemons |

Choose a registry proxy if your infrastructure already standardizes on OCI
distribution. Choose Ollama Mirror when the problem is keeping open Ollama
models available and deployable across machines without depending on the public
registry at restore time.

## Troubleshooting

| Symptom | Likely cause | What to do |
|---------|--------------|------------|
| `Connection refused` from CLI or WebUI | Ollama or the Mirror service is not listening | Run `ollama-mirror daemon targets`; check `ollama serve`, `docker compose ps`, and the configured host/port. |
| `401 Unauthorized` from API or WebUI | Missing/wrong Bearer key or expired/invalid session | Retrieve the key from the first service log or run `ollama-mirror webui reset-key`; WebUI login uses the same key. |
| `401` in Docker after restart | Container started from an older volume or the key was rotated | Check the current container logs or reset the key; sessions do not survive key rotation. |
| Mirror import says `not in the mirror` | Wrong tag or mirror omitted it | Run `ollama-mirror mirror list`; mirror the exact `model:tag` first. |
| `--target office` reports unknown deployment | Name mismatch or missing config | Check `ollama_deployments`, restart the service, then run `daemon targets`. |
| One target fails while others succeed | Daemon offline, auth/network policy, disk pressure, or incompatible model | Fix only that target and retry; per-target results preserve successful imports. Check the daemon log and `df -h`. |
| Checksum or digest mismatch | Corrupt blob/cache/manifest | Run `ollama-mirror mirror verify`; delete the offending mirror entry and pull again. Do not edit blobs manually. |
| `no space left on device` before/during download | Mirror filesystem is full or reserve is too high | Free space, move `OLLAMA_MIRROR_MIRROR_DIR`, or lower `disk_space_reserve_bytes` if appropriate. |
| Catalog is empty or tags are missing | Upstream HTML changed, no tags cached yet, or network blocked | Run `ollama-mirror catalog refresh`; inspect `ollama-mirror catalog list`; enable verbose logs. |
| Cloud-only models are invisible | Cloud tags are hidden by default | Press `C` in the TUI or set `OLLAMA_MIRROR_INCLUDE_CLOUD=true`; they may not be deployable locally. |
| WebUI works locally but not from LAN | Service is bound to `127.0.0.1` or firewall/reverse proxy blocks it | Bind `0.0.0.0` explicitly, open the port, and preferably place the service behind TLS. Never publish legacy API without authentication. |
| WebSocket jobs do not update | Reverse proxy strips upgrades or times out | Enable WebSocket proxying and adequate read timeouts (`Upgrade`/`Connection` headers). |
| Backup restore is refused | Archive failed path/type/digest validation, or tag exists with different content | Validate the archive source, restore to a clean mirror, or use `--force` only after confirming the intended overwrite. |
| Model imports but daemon cannot load it | Unsupported/incomplete model format or daemon bug | Check `ollama show <model>` and daemon logs; report the architecture and Ollama version with a small reproduction model. |

## Troubleshooting checklist

1. Is the upstream network reachable from the mirror host?
2. Is each selected Ollama daemon reachable from the mirror host?
3. Is there enough disk space for remaining blobs plus the configured reserve?
4. Is the requested tag present in the mirror with `mirror list`?
5. Do `mirror verify` and, where relevant, `mirror backup --verify` pass?
6. Are API/WebUI requests carrying the generated Bearer key?
7. Do Docker logs contain the first-start admin key or an explicit startup error?

## Install from source

Requirements: Python 3.11+, enough disk space for the models you plan to keep,
and network access to `registry.ollama.ai` and `ollama.com` while mirroring or
refreshing the catalog. An Ollama daemon is only required to load models.

```bash
git clone https://github.com/kasp0r/ollama_mirror.git
cd ollama_mirror
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
```

The mirror directory can be tens or hundreds of GB. Configure it with
`OLLAMA_MIRROR_MIRROR_DIR` before the first mirror operation if the default is
not suitable.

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

# Start the HTTP API and authenticated WebUI
ollama-mirror serve
# WebUI: http://127.0.0.1:8765/webui
# The first admin key is printed once in the service log.
```

## Multiple Ollama deployments

`ollama_host` remains the **`default`** deployment for backward compatibility.
Add other local or remote daemons as named targets in `config.toml`:

```toml
ollama_host = "http://127.0.0.1:11434"

[ollama_deployments]
office = "http://192.168.1.20:11434"
edge = "https://ollama.edge.example"
```

Then select targets explicitly in the CLI (repeat `--target` as needed):

```bash
# Check every configured deployment
ollama-mirror daemon targets

# Inspect one deployment
ollama-mirror daemon list --target office

# Load from the central mirror into two daemons; no internet is required
ollama-mirror mirror import qwen3:4b --target office --target edge
```

Imports and daemon pulls return a result for every target/model pair. A failed
or offline deployment does not stop operations against the other targets, and
the CLI exits nonzero if any target fails. Without `--target`, operations use
only `default`. The TUI currently displays and imports into the default
deployment; target selection is available through the WebUI, CLI and HTTP API.

## Docker

A container image and Compose setup are provided. The image is Linux-first and
uses host networking so it can reach an Ollama daemon bound to the host's
`127.0.0.1:11434`. The mirror directory is bind-mounted at `/data`, and the
writable config file is stored at `/data/config.toml` so configuration
survives container restarts. WebUI credentials, sessions and audit history are
persisted separately in `/data/state/webui.sqlite3` on the same volume.

```bash
# Build the image
docker build -t ollama-mirror:local .

# Or use Compose (API on http://127.0.0.1:8765)
# The WebUI is at /webui; the first admin key appears in the API logs.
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

`OLLAMA_MIRROR_HOST_DIR` defaults to `./data/ollama_mirror`. Create that
directory before starting the container and set
`OLLAMA_MIRROR_UID`/`OLLAMA_MIRROR_GID` to its owner (`id -u`, `id -g`) so the
container can write to it. The WebUI requires an admin login and legacy API
routes require the same generated key as a Bearer credential. The Compose file
binds the combined service to localhost. Use TLS before exposing it to a LAN or
public interface.

Without Compose:

```bash
docker run --rm --network host \
  -v /path/to/ollama_mirror:/data \
  -e OLLAMA_MIRROR_OLLAMA_HOST=http://127.0.0.1:11434 \
  ollama-mirror:local mirror list

docker run --rm -it --network host \
  -v /path/to/ollama_mirror:/data \
  ollama-mirror:local tui

docker run --rm --network host \
  -v /path/to/ollama_mirror:/data \
  -e OLLAMA_MIRROR_API_HOST=127.0.0.1 \
  ollama-mirror:local serve
```

Without `-o`, a timestamped archive is written to the working directory
(`/data` in the container), which is persisted by the mirror mount. To write
it elsewhere, mount an additional host path:

```bash
docker compose --profile cli run --rm -v /path/to/backup:/backup \
  cli mirror backup -o /backup/ollama-mirror.tar

docker compose --profile cli run --rm -v /path/to/backup:/backup \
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
| `mirror import` | Load a model from a mirror into one or more Ollama daemons. |

### Backup a mirror or selected models

```bash
# Back up the whole mirror (the default output name includes a timestamp)
ollama-mirror mirror backup

# Back up selected models to a specific archive
ollama-mirror mirror backup qwen3:4b llama3.2:3b -o open-models.tar

# Hash all blobs before writing the archive (slower, but validates the backup)
ollama-mirror mirror backup --verify -o /mnt/usb/ollama-mirror.tar
```

An existing archive is never overwritten unless you pass `--force`.

Archives contain `backup.json`, an index, manifests and the required blobs.
They do not contain the catalog cache, host-specific configuration, locks or
partial downloads. Write the archive outside the mirror directory. Plain
`.tar` is recommended because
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

![Ollama Mirror terminal UI](docs/images/tui_screenshot.png)

The TUI uses a **tree** for model exploration:

- Top-level nodes are model families (`qwen3`, `llama3.1`, …).
- Expanding a family loads its tags as leaves (`4b`, `8b`, `latest`, …).
- Mirrored families/tags are shown in **green**, models installed in the
  Ollama daemon are shown in **cyan**, and selected nodes have a yellow `●`.
  Each row also has explicit `✓` markers, so status is visible without relying
  on color alone. Model rows show mirrored/Ollama tag summaries.
- Tags are loaded on demand and cached; mirrored/local tags are shown even
  when the full catalog tag list has not been fetched.

### Main screen

| Key | Action |
|-----|--------|
| `Up` / `Down` | Move through the tree |
| `Right` / `Enter` | Expand the highlighted model family |
| `Left` | Collapse the family, or move to the parent node |
| `/` | Focus the name/description filter |
| `Space` | Select/deselect the highlighted model family or tag |
| `a` | Select/deselect all filtered model families |
| `l` | Select/deselect model families with at least one tag installed in Ollama |
| `C` (Shift+C) | Show/hide cloud-tagged models and tags (hidden by default) |
| `m` | Mirror the selected tag(s); if none are selected, mirror `latest` for selected families or the highlighted tag |
| `P` (Shift+P) | Mirror **all tags** of selected/current model families |
| `Enter` on a tag | Toggle selection of that tag |
| `i` | Import selected mirrored tags, or all mirrored tags for selected/current families (works offline) |
| `d` | Delete selected mirrored tags, or all mirrored tags for selected/current families (confirmation required) |
| `c` | Open the configuration pane |
| `r` | Refresh catalog, mirror and daemon information (reloads expanded tags) |
| `Ctrl+P` | Open the command palette (backup, restore, mirror all tags, cloud toggle) |
| `Esc` | Clear the current selection |
| `q` | Quit |

`l` selects model **families**, not exact installed versions. Expand a family
or use the CLI when you need a specific version.

Every mirror operation opens a confirmation dialog showing how many tags and
model families will be downloaded and the estimated size. Press `y` to proceed
or `n`/`Esc` to cancel. Tag metadata may be fetched to calculate the estimate;
unknown sizes are reported rather than guessed.

### Common workflows

**Mirror a specific tag**

1. Expand a model family with `Right` or `Enter`.
2. Highlight a tag and press `m` (or select tags with `Space` first).
3. Review the tag count and estimated size, then press `y` to confirm.

**Mirror `latest` for several models**

1. Select model families with `Space` (or `a` for all filtered models).
2. Press `m`, review the summary, and press `y` to confirm.

**Mirror every version of a model family**

1. Highlight or select the family.
2. Press `P` and review the tag count and combined size.
3. Press `y` or click **Yes** to confirm. This can download a very large amount
   of data.

**Mirror models already installed in Ollama**

1. Press `l` to select catalog families with at least one installed tag.
2. Use `m`, `P`, or expand a family and select individual tags.

**Restore mirrored models into Ollama while offline**

1. Select the model family or the desired tag(s).
2. Press `i`. All mirrored tags for the selection are imported through the
   Ollama HTTP API. Selecting a family imports all of its mirrored tags.

**Remove models from the mirror**

- Press `d` on a model family to remove all of its mirrored tags.
- Press `d` on a tag to remove only that tag from the mirror.
- If you have selected tags with `Space`, `d` removes those selected tags.

All deletions require confirmation and only affect the mirror; they never
remove models from the Ollama daemon. Blobs still referenced by another
mirrored tag are kept.

### Command palette (Ctrl+P)

The command palette includes:

- **Backup mirror** — prompts for an archive path (by default a timestamped
  `.tar` in the current directory) and writes a portable backup.
- **Restore mirror** — prompts for a backup archive and restores it into the
  mirror, then refreshes the tree.
- **Mirror all tags** — same as `P` for the current/selected model families.
- **Toggle cloud tags** — same as `C`.

Backup and restore run as background operations with progress and log output.
The archive must not overwrite mirror metadata or live inside internal mirror
directories. Restore validates archive paths and checksums; it does not load
models into Ollama unless you subsequently press `i`.

### Filters, storage, offline use and configuration

- Filter model families by name/description, capability, size and update date.
  Mirrored families are listed first, followed by models installed in Ollama.
- Exact sizes and tag details are loaded on demand and cached.
- Cloud tags (`cloud`, `*-cloud`) are hidden by default so a mirror focuses on
  locally runnable open models. Press `C` to show them. Mixed families stay
  visible for their non-cloud tags; cloud-only families disappear when their
  tags are known. Hiding cloud also clears any selection of now-invisible
  cloud-only families or tags, so a hidden model is never mirrored/imported
  by accident.
- The storage lines show used/available space on the mirror disk and the
  Ollama models disk, plus space consumed by mirrored models.
- The selection line shows selected model/tag counts and, where known, the
  combined download size.
- The progress bar aggregates every blob downloaded or uploaded concurrently,
  so it advances monotonically instead of jumping between individual blobs.
- The TUI uses cached catalog/tag data and the mirror when offline. Tag details
  that were never cached require network access once.
- Set `ollama_models_dir` (or `OLLAMA_MODELS`) when the Ollama model store is
  not in the standard `~/.ollama/models` location.
- Press `c` to open the configuration pane. It validates values, checks that
  the mirror directory is writable, and can test connectivity to the daemon,
  registry and catalog.

## WebUI

The existing HTTP service also serves the WebUI; no separate frontend server
or Node.js build is required:

```bash
ollama-mirror serve
# Open http://127.0.0.1:8765/webui
```

It is enabled automatically in the Docker `api` service:

```bash
docker compose up -d --build api
# Retrieve the one-time generated admin key:
docker compose logs api
```

On the first startup with an empty WebUI database, the service logs a generated
key for the `admin` user. It is shown only at generation time. To replace a lost
key and revoke all existing browser sessions:

```bash
ollama-mirror webui reset-key
# Or, against the running container:
docker compose exec api ollama-mirror webui reset-key
```

`ollama-mirror webui info` shows the URL and state database path.

### WebUI configuration editor

Open **Config** in the WebUI to edit the same settings exposed by the TUI:
mirror/Ollama paths and deployment URLs, catalog/registry URLs, download and
upload limits, API/WebUI behavior, logging and disk-reserve settings. The
editor loads the active effective values, flags environment-variable overrides,
runs the shared validation/connectivity checks, and writes the TOML file
atomically. Configuration changes require restarting `serve` or the container;
the running process deliberately does not hot-reload partial settings. Env
overrides still take precedence after restart. Validate and save operations are
audited without recording field values.

The WebUI provides:

- A lazy-loaded tree of online catalog families and tags, merged with exact
  mirrored tags and the installed tags reported by every configured daemon.
  Badges distinguish **Online**, **Mirror**, and each named Ollama target.
- Multi-tag mirroring and offline import into selected targets, with target
  failures isolated in the same way as the CLI/API.
- Live operation progress showing percent, completed/total bytes, smoothed
  bandwidth and estimated time remaining when the total size is known.
- A **Backup / Restore drawer** for creating portable archives from selected
  tags or the whole mirror, downloading them, and restoring dropped files.
- A **Configuration drawer** with the same editable `OLLAMA_MIRROR_*` fields
  as the TUI, including effective values, environment-override warnings,
  validation and connectivity checks.
- Mirror storage summaries and a persistent table of logins, logouts, catalog
  access/refreshes, mirror requests, imports, backups, restores and config
  changes.

### Backup and restore files

Open **Backup / Restore** in the WebUI header. Backup uses the current tag
selection, or the entire mirror when no tags are selected. Optional full
verification hashes every blob before the archive is written. Completed backups
have a download link in the drawer and Operations panel.

Restore accepts `.tar`, `.tar.gz` and `.tgz` files by drag/drop or file picker.
The browser streams the file with `XMLHttpRequest.send(file)` and shows upload
bytes, bandwidth and ETA. It does not read the archive into memory. The server
streams the body to a temporary file, validates the archive, restores it as a
background job, and removes the uploaded temporary file afterward. Backup
downloads are chunked and support HTTP Range requests for resumable downloads.

`webui_max_upload_bytes = 0` means no application-level upload limit (the
default); set a positive byte limit if needed. The normal disk reserve also
applies to declared upload sizes. If a reverse proxy is used, enable large
request bodies and streaming there too. For nginx, for example:

```nginx
client_max_body_size 0;
proxy_request_buffering off;
```

Increase proxy timeouts for slow uploads/downloads. Backup download entries use
in-memory job history, so download the archive before restarting the service.
The archive itself is stored under `state/exports` on the mirror volume.

Credentials, sessions and audit history are stored in
`<mirror_dir>/state/webui.sqlite3`. Admin keys use salted PBKDF2-SHA256 hashes;
browser session tokens are hashed in SQLite. The session cookie is `HttpOnly`
and `SameSite=Strict`, and mutations require a per-session CSRF token. Repeated
failed logins are rate-limited. The database is mode `0600` inside a mode `0700`
state directory. Sessions expire after 12 hours by default.

Set `webui_enabled = false` to disable the interface. When running behind an
HTTPS reverse proxy, set `webui_cookie_secure = true`. The same generated admin
key authenticates both the WebUI and legacy API Bearer requests. Authentication
is enabled by default; disabling API authentication on a non-loopback bind
requires the explicit unsafe `api_allow_insecure_remote = true` override.

## API service

```bash
ollama-mirror serve                 # http://127.0.0.1:8765
# OpenAPI docs: http://127.0.0.1:8765/docs
```

Examples (use the generated admin key from the first service log):

```bash
export OLLAMA_MIRROR_ADMIN_KEY='replace-with-the-generated-key'
alias ollama-mirror-api='curl -H "Authorization: Bearer $OLLAMA_MIRROR_ADMIN_KEY"'

curl http://127.0.0.1:8765/health
ollama-mirror-api 'http://127.0.0.1:8765/api/v1/catalog/models?text=qwen&max_size_gb=16'
ollama-mirror-api -X POST http://127.0.0.1:8765/api/v1/mirror/pull \
  -H 'content-type: application/json' \
  -d '{"models": ["qwen3:4b"]}'
ollama-mirror-api http://127.0.0.1:8765/api/v1/jobs

# Configured deployments and their live status
ollama-mirror-api http://127.0.0.1:8765/api/v1/ollama/deployments

# Import from the mirror into selected deployments
ollama-mirror-api -X POST http://127.0.0.1:8765/api/v1/mirror/import \
  -H 'content-type: application/json' \
  -d '{"models": ["qwen3:4b"], "targets": ["office", "edge"]}'

# Models installed in one deployment
ollama-mirror-api 'http://127.0.0.1:8765/api/v1/daemon/models?target=office'
```

Long-running calls return a job. Poll `GET /api/v1/jobs/{id}` or connect to
`WS /api/v1/jobs/{id}/events` for progress. Jobs expose aggregate
`completed_bytes`, `total_bytes`, `bytes_per_second` and `eta_seconds` when
byte totals are known. Multi-target import/pull results contain per-target
statuses and errors. Legacy API routes require `Authorization: Bearer <key>`
by default, including the jobs WebSocket. Bind to localhost unless remote access
is required, and use TLS for remote credentials and sessions.

## Configuration

Settings can be changed in three ways:

1. The TUI configuration pane (`ollama-mirror tui`, press `c`).
2. `ollama-mirror config set ...` / `config unset ...`.
3. Environment variables or a `.env` file.

The persistent user config is a TOML file at
`~/.config/ollama-mirror/config.toml` (or `$XDG_CONFIG_HOME/ollama-mirror/config.toml`).
Set `OLLAMA_MIRROR_CONFIG_FILE` to use a different path. The TUI shows the
active path, validates values and connectivity, and applies changes to the
running TUI. API host/port changes take effect the next time `serve` starts.
If the config file is invalid, the TUI starts with defaults so you can repair
and save it; other commands report the error and exit.

```bash
ollama-mirror config path
ollama-mirror config show
ollama-mirror config set mirror_dir=/path/to/ollama_mirror \
  max_concurrent_downloads=4
ollama-mirror config set api_cors_origins=https://one.example,https://two.example
ollama-mirror config set ollama_deployments=office=http://192.168.1.20:11434,edge=https://ollama.edge.example
ollama-mirror config unset max_concurrent_downloads
ollama-mirror config validate            # schema, paths and connectivity
ollama-mirror config validate --offline  # skip network checks
```

Example `config.toml`:

```toml
mirror_dir = "/path/to/ollama_mirror"
ollama_host = "http://127.0.0.1:11434"
include_cloud = false
max_concurrent_downloads = 4
disk_space_reserve_bytes = 1000000000
api_host = "127.0.0.1"
api_port = 8765
api_auth_required = true
api_allow_insecure_remote = false
webui_enabled = true
webui_session_ttl_hours = 12
webui_cookie_secure = false
webui_audit_retention_days = 90
webui_max_upload_bytes = 0

[ollama_deployments]
office = "http://192.168.1.20:11434"
edge = "https://ollama.edge.example"
```

Precedence, highest first: constructor arguments, environment variables,
`.env`, the user TOML file, then built-in defaults. Environment overrides are
shown by `config show` and the TUI. The config file is written atomically with
mode `0600`; a previous version is kept as `config.toml.bak`.

| Variable | Default |
|----------|---------|
| `OLLAMA_MIRROR_MIRROR_DIR` | `./data/ollama_mirror` |
| `OLLAMA_MIRROR_OLLAMA_MODELS_DIR` | auto-detect `~/.ollama/models` |
| `OLLAMA_MIRROR_INCLUDE_CLOUD` | `false` |
| `OLLAMA_MIRROR_CONFIG_FILE` | `~/.config/ollama-mirror/config.toml` |
| `OLLAMA_MIRROR_OLLAMA_HOST` | `http://127.0.0.1:11434` (the `default` target) |
| `OLLAMA_MIRROR_OLLAMA_DEPLOYMENTS` | `{}` (JSON object or comma-separated `name=URL` entries) |
| `OLLAMA_MIRROR_REGISTRY_URL` | `https://registry.ollama.ai` |
| `OLLAMA_MIRROR_CATALOG_BASE_URL` | `https://ollama.com` |
| `OLLAMA_MIRROR_MAX_CONCURRENT_DOWNLOADS` | `3` |
| `OLLAMA_MIRROR_DISK_SPACE_RESERVE_BYTES` | `1000000000` |
| `OLLAMA_MIRROR_API_HOST` / `OLLAMA_MIRROR_API_PORT` | `127.0.0.1` / `8765` |
| `OLLAMA_MIRROR_API_AUTH_REQUIRED` | `true` |
| `OLLAMA_MIRROR_API_ALLOW_INSECURE_REMOTE` | `false` (unsafe override) |
| `OLLAMA_MIRROR_WEBUI_ENABLED` | `true` |
| `OLLAMA_MIRROR_WEBUI_SESSION_TTL_HOURS` | `12` |
| `OLLAMA_MIRROR_WEBUI_COOKIE_SECURE` | `false` |
| `OLLAMA_MIRROR_WEBUI_AUDIT_RETENTION_DAYS` | `90` |
| `OLLAMA_MIRROR_WEBUI_MAX_UPLOAD_BYTES` | `0` (unlimited) |

## Architecture

Ollama Mirror sits between online model sources, its own content-addressed
storage, and any number of Ollama deployments. The FastAPI service and CLI can
select named daemons independently; restores always use the Ollama HTTP API
and never write directly to a daemon's model directory.

```mermaid
flowchart LR
    subgraph Clients["Users and automation"]
        Browser["Browser<br/>authenticated WebUI"]
        TUI["Textual TUI"]
        CLI["Typer CLI"]
        APIClient["API clients<br/>future MCP"]
    end

    subgraph App["Ollama Mirror process"]
        HTTP["FastAPI<br/>legacy API + WebUI routes"]
        Jobs["JobManager<br/>bytes, bandwidth and ETA"]
        Service["MirrorService<br/>target resolution and failure isolation"]
        Store["Mirror store<br/>index, manifests and blobs"]
        State["WebUIState<br/>authentication, sessions and audit"]
        Config["Configuration<br/>env, .env and TOML"]

        HTTP -->|"operation jobs"| Jobs
        Jobs -->|"runners"| Service
        HTTP -->|"legacy operations"| Service
        HTTP -->|"WebUI auth and audit"| State
        Service --> Store
        Config --> HTTP
        Config --> Service
        Config --> State
    end

    subgraph Persistence["Persistent local state"]
        MirrorDisk[("Mirror disk<br/>./data/ollama_mirror")]
        StateDB[("state/webui.sqlite3<br/>hashed credentials and sessions<br/>audit history")]
        ArchiveFiles[("Archive files<br/>state/exports and uploads")]
    end

    subgraph Online["Internet - needed only for discovery and mirroring"]
        Registry["Ollama registry<br/>registry.ollama.ai"]
        Catalog["Ollama library<br/>ollama.com"]
    end

    subgraph Targets["Local or LAN Ollama deployments"]
        Default["default target<br/>ollama_host"]
        Named["Named targets<br/>ollama_deployments"]
        OllamaDisk[("Ollama model disks<br/>managed by each daemon")]
    end

    Browser -->|"session cookie + CSRF"| HTTP
    APIClient -->|"legacy API - Bearer admin key"| HTTP
    TUI --> Service
    CLI --> Service
    Store --> MirrorDisk
    State --> StateDB
    HTTP -->|"stream backup and restore archives"| ArchiveFiles
    Service --> Registry
    Service --> Catalog
    Service -->|"offline blob upload + create"| Default
    Service -->|"offline blob upload + create"| Named
    Default -->|"manages"| OllamaDisk
    Named -->|"manage"| OllamaDisk
```

The mirror disk and Ollama model disks can be the same filesystem or separate
machines. The TUI reports local disk usage where available; remote daemon disk
usage is not inferred. Because restores use the Ollama API, each daemon can
run as another user, in a container, or on another machine. WebUI credentials,
sessions and audit history use the separate SQLite state database, not the
mirror's content index.

### WebUI authentication and operations

```mermaid
sequenceDiagram
    actor A as Administrator
    participant B as Browser
    participant W as FastAPI WebUI routes
    participant DB as SQLite WebUI state
    participant J as JobManager
    participant S as MirrorService

    A->>B: Open /webui
    B->>W: GET /webui
    W-->>B: Local HTML/CSS/JS application
    A->>B: Submit username + generated admin key
    B->>W: POST /api/v1/webui/auth/login
    W->>DB: Load admin salt and PBKDF2 hash
    W->>W: Check login throttle and verify key
    W->>DB: Store hashed session token + audit login
    W-->>B: HttpOnly SameSite cookie + CSRF token

    B->>W: GET tree/jobs with session cookie
    W->>DB: Validate session and expiry
    W->>S: Read catalog, mirror and deployment inventories
    S-->>W: Merged model/tag tree
    W-->>B: Online, mirror and per-target status

    A->>B: Select tags/targets or open Backup & Restore
    B->>W: POST operation + session cookie + CSRF token
    W->>DB: Validate session + audit administrative change
    W->>J: Submit background operation
    J->>S: Mirror, import, backup or restore models
    J-->>B: Percent, bytes, bandwidth, ETA and per-target results
    B->>W: GET audit history
    W->>DB: Read access/change events
    W-->>B: Persistent audit table
```

The generated key and raw session token are never stored in plaintext. WebUI
authentication applies only to `/api/v1/webui`; legacy API clients use the same
generated admin key through HTTP Bearer authentication.

### Mirror and restore flow

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant Mirror as MirrorService
    participant Jobs as JobManager
    participant Registry as Ollama Registry
    participant Disk as Mirror disk
    participant Target as Selected Ollama target
    participant TargetDisk as Target model disk

    User->>Mirror: Mirror model tag
    Mirror->>Registry: Get manifest
    Registry-->>Mirror: Manifest, config and layers
    Mirror->>Registry: Download blobs using resumable requests
    Registry-->>Mirror: Blob data
    Mirror->>Mirror: Verify SHA 256 digests
    Mirror->>Disk: Atomically write blobs, manifest and index
    Mirror-->>Jobs: Publish per blob download events
    Jobs-->>User: Aggregate bytes, bandwidth and ETA

    Note over User,TargetDisk: Later, without internet. The mirror host must reach the selected target.
    User->>Mirror: Import model into one or more targets
    Mirror->>Disk: Read and verify manifest and blobs
    loop Each selected target independently
        alt Target is unreachable
            Mirror-->>Jobs: Record failure for this target only
        else Target is reachable
            Mirror->>Target: Check whether blob digest exists
            alt Blob is missing
                Mirror->>Target: Upload blob
                Mirror-->>Jobs: Publish upload progress
            end
            Mirror->>Target: Create model
            Target->>TargetDisk: Store model
            Mirror-->>Jobs: Record created or existing result
        end
    end
    Jobs-->>User: Per target outcomes and transfer statistics
```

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

# Install equivalent local Git hooks
pre-commit install
pre-commit run --all-files

# Build both wheel and source distribution
python -m build
```

`make hooks` installs the hooks and `make build` builds release artifacts.

### WebUI development server

Run the WebUI against an isolated development mirror and configuration:

```bash
./scripts/dev-webui.sh
# Or: make dev-webui
```

The script uses `.dev/webui`, which is ignored by Git and Docker and does not
modify your normal mirror or user configuration. It prints the `admin` key on
the first run and opens the service at `http://127.0.0.1:8765/webui`. State is
persistent across restarts, so the existing key is retained.

```bash
./scripts/dev-webui.sh --reset-key          # replace a lost key/revoke sessions
./scripts/dev-webui.sh --port 8876          # use another port
./scripts/dev-webui.sh --no-reload          # disable Python auto-reload
OLLAMA_MIRROR_OLLAMA_HOST=http://192.168.1.20:11434 ./scripts/dev-webui.sh
```

Python changes trigger auto-reload. HTML, CSS and JavaScript changes require
only a browser refresh. Set `OLLAMA_MIRROR_DEV_DIR` to use a different isolated
data directory. The script binds to localhost by default. Remote development
requires an explicit `--host` override; use TLS before sending admin keys over
an untrusted network.

### Docker development server

Build and start the real Compose API/WebUI container with isolated state:

```bash
./scripts/dev-docker.sh
# WebUI: http://127.0.0.1:8766/webui (native dev server uses :8765)

./scripts/dev-docker.sh --no-build       # reuse the current image
./scripts/dev-docker.sh --reset-key      # replace the container admin key
./scripts/dev-docker.sh --stop           # stop container, preserve .dev/docker
```

The launcher waits for the health endpoint, prints first-run admin-key details
and leaves the container running for manual testing. State is persistent in
`.dev/docker`; the normal mirror/config are not modified. Use `--host 0.0.0.0`
for explicit LAN testing and `--port` to change the port. The script currently
uses Linux host networking, matching `compose.yaml`.

### Release automation

Pushing a `v*` tag runs `.github/workflows/release.yml`. The workflow runs lint,
type checks and tests, verifies that the tag matches `ollama_mirror.__version__`,
builds and uploads the wheel/sdist, publishes the image to GHCR, and creates a
GitHub release containing the Python artifacts. Mark `v0.0.1` as a pre-release
when reviewing the generated release. See
[docs/release-checklist.md](docs/release-checklist.md) for the manual acceptance
checklist and completed real-model test.

See [AGENTS.md](AGENTS.md) for architecture and contribution conventions and
[TODO.md](TODO.md) for the development roadmap.

## Disclaimer

This project is independent and is **not an official Ollama repository**. It
is not affiliated with or endorsed by Ollama or any model publisher. The
software is provided "as is", without warranty, and the authors and
contributors take no responsibility for its use. See
[DISCLAIMER.md](DISCLAIMER.md) for the full notice.

## License

MIT. See [LICENSE](LICENSE). Model weights are not included and remain subject
to their respective licenses.

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
and [SECURITY.md](SECURITY.md).
