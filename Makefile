.PHONY: setup test check eval seed policy-docs

setup:
	uv sync --all-groups
	uv run pre-commit install

test:
	uv run pytest

check:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy app
	uv run lint-imports
	uv run pytest

eval:
	uv run python -m scripts.generate_eval_datasets --check

seed:
	uv run python -m app.seed

policy-docs:
	uv run python -m scripts.generate_policy_docs --check
