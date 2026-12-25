# Release 0.0.1 checklist

The first release should be marked as a pre-release until the remaining manual
checks are complete. CI covers Python 3.11/3.12, lint, type checks, unit tests
and a Docker build. The tag-driven release workflow additionally builds Python
artifacts and publishes GHCR/GitHub releases.

## Completed real-model validation

Validated on 2026-12-24 with Ollama daemon version 0.40.25 and
`smollm2:135m` (270.9 MB, six blobs, manifest digest prefix `9077fe9d2ae1`):

- [x] Mirrored the real model from `registry.ollama.ai` into an isolated mirror.
- [x] Verified every manifest and blob with `mirror verify`.
- [x] Imported through the Ollama HTTP API with external HTTP/HTTPS/ALL proxies
      pointed at an unreachable loopback endpoint and loopback excluded.
- [x] Confirmed `ollama show` metadata and ran the imported model successfully.
- [x] Wrote a verified backup archive, restored it into a fresh mirror and
      verified the restored copy.
- [x] Removed only the test model from the daemon afterwards; pre-existing
      models were not changed.

The test used `.dev/release-test`, which is excluded from Git and Docker.

## Remaining acceptance checks

- [ ] Mirror a multi-GB model, interrupt it, restart and verify resumed bytes.
- [ ] Test a vision/projector or multi-layer model, or document the limitation.
- [x] Start a fresh-volume development Docker container and validate health,
      first-key retrieval, API Bearer auth, WebUI login, catalog/daemon tree,
      backup download/Range requests and restore upload (`scripts/dev-docker.sh`).
- [ ] Exercise a fresh Docker volume with a real offline model import.
- [ ] Run browser smoke tests for login/logout, key reset, tree loading,
      mirror/import, backup download, drag/drop restore, progress/ETA and
      per-target errors.
- [ ] Verify remote LAN access over TLS with API Bearer and WebUI credentials.
- [ ] Build the wheel/sdist, install the wheel into a clean environment and
      repeat a CLI/WebUI smoke test.
- [ ] Set the package version to `0.0.1`, update the changelog/release notes,
      and review all staged files for credentials or model data.

## Tagging

Only tag after the checks above and normal CI are green:

```bash
git tag v0.0.1
git push origin v0.0.1
```

The release workflow rejects a tag that does not match the package version.
Review the generated GitHub release and mark `0.0.1` as a pre-release.
