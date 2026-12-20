# Contributing

Thank you for considering a contribution! This is an independent community
project; see [DISCLAIMER.md](DISCLAIMER.md) for the non-affiliation and
liability notice.

## Development setup

Python 3.11+ is required.

```bash
git clone https://github.com/kasp0r/ollama_mirror.git
cd ollama_mirror
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
```

Run the checks before opening a pull request:

```bash
pytest
ruff check .
mypy src
```

For Docker changes, also run:

```bash
docker build -t ollama-mirror:local .
docker compose config --quiet
```

## Pull requests

- Open an issue first for large features or design changes.
- Keep changes focused and add tests for new behavior.
- Mock all network access in unit tests; use the existing fixtures and
  `respx`.
- Update `README.md`, `AGENTS.md`, and `TODO.md` when behavior or architecture
  changes.
- Do not commit secrets, credentials, `.env` files, model blobs, backup
  archives, or private keys.
- By contributing, you agree that your contributions are licensed under the
  MIT License.

## Architecture and conventions

See [AGENTS.md](AGENTS.md) for the architecture, safety invariants, and
guidance for AI coding agents and human contributors.

## Reporting bugs

Use GitHub issues for non-sensitive bugs and feature requests. For security
issues, follow [SECURITY.md](SECURITY.md) instead.