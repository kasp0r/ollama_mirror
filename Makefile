.PHONY: install test lint typecheck format check run-tui serve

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