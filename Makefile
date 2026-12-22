PNPM ?= corepack pnpm

.PHONY: install dev serve test lint fmt web web-build check

install:
	uv sync --extra dev

dev:
	uv run densify serve --reload

serve:
	uv run densify serve

test:
	uv run pytest -q

lint:
	uv run ruff check src tests
	uv run mypy src

fmt:
	uv run ruff format src tests

web:
	$(PNPM) -C web dev

web-build:
	$(PNPM) -C web build

check: lint test web-build
