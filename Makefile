.PHONY: fix check lint format types test security ci

fix:
	uv run ruff check --fix .
	uv run ruff format .

lint:
	uv run ruff check --output-format concise .

format:
	uv run ruff format --check .

types:
	uv run pyright

test:
	uv run pytest -q --tb=short

security:
	uv run bandit -r src -q
	uv run pip-audit
	gitleaks git --redact

check: lint format types test

ci: check security
