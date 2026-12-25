.PHONY: install test lint typecheck format check run-tui serve dev-webui dev-docker build hooks docker-build docker-up docker-down docker-tui docker-cli

install:
	pip install -e '.[dev]'

test:
	pytest

lint:
	ruff check .

typecheck:
	mypy src

format:
	ruff check --fix .
	ruff format .

check: lint typecheck test

run-tui:
	python -m ollama_mirror tui

serve:
	python -m ollama_mirror serve

dev-webui:
	./scripts/dev-webui.sh

dev-docker:
	./scripts/dev-docker.sh

build:
	python -m build

hooks:
	pre-commit install