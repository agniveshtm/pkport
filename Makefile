.PHONY: test lint

test:
	uv run pytest tests/

lint:
	uv run ruff check
	uv run ruff format --check
	uv run pyright
