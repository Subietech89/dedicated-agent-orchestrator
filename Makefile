.PHONY: install dev test lint typecheck build-frontend docker-build compose-dev verify

PYTHON ?= .venv/bin/python
UV ?= uv

install:
	$(UV) venv .venv
	$(UV) pip install --python $(PYTHON) -e ".[dev]"

dev:
	$(PYTHON) -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

mock-provider:
	$(PYTHON) -m uvicorn app.workers.mock_provider:app --host 0.0.0.0 --port 8081

lint:
	.venv/bin/ruff check app tests

typecheck:
	.venv/bin/mypy app

test:
	.venv/bin/pytest -v

build-frontend:
	cd frontend && npm ci && npm run build

docker-build:
	docker build -t dedicated-agent-orchestrator:0.1.0 .

compose-dev:
	docker compose -f docker-compose.dev.yml up --build

verify:
	./deploy/verify.sh
