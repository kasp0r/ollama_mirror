# Security Policy

## Supported versions

Security fixes are applied to the latest released version. Until the project
publishes versioned releases, use the latest `main` branch and update
regularly.

## Reporting a vulnerability

Please do not report security vulnerabilities through public GitHub issues,
discussions, or pull requests.

Use GitHub's private vulnerability reporting for
[kasp0r/ollama_mirror](https://github.com/kasp0r/ollama_mirror/security/advisories/new)
if it is enabled. Otherwise, contact the maintainer privately through
[their GitHub profile](https://github.com/kasp0r).

Include as much detail as possible:

- Affected version or commit
- Operating system and deployment method (native, Docker, etc.)
- Steps to reproduce or a proof of concept
- Potential impact
- Any suggested mitigation

Please allow reasonable time for investigation and remediation before any
public disclosure.

## Security considerations for users

- The HTTP API has **no authentication** by default. Bind it to localhost or
  put it behind an authenticated, encrypted reverse proxy.
- The WebUI uses a generated admin key, hashed SQLite credentials and sessions,
  CSRF-protected mutations, secure response headers and login rate limiting.
  Its login protects only `/api/v1/webui`; it does **not** secure legacy API
  routes. Protect the combined service before exposing it to a LAN.
- The first admin key and keys produced by `webui reset-key` are intentionally
  printed for the operator. Do not paste them into issues or commit them. Use
  HTTPS and set `webui_cookie_secure = true` in deployed environments.
- Treat backup archives and mirror directories as untrusted input. Restore
  validates archive paths and content digests, but archives can still be very
  large.
- Keep `mirror_dir`, configuration files, `.env` files, API tokens, private
  keys, and credentials out of Git. See `.gitignore` and `.dockerignore`.
- Model files can be many gigabytes. Ensure adequate disk space and protect
  against untrusted manifests or registries.
- This project does not provide sandboxing for model execution. Running a
  model is subject to the Ollama daemon's security model and the model's own
  behavior.