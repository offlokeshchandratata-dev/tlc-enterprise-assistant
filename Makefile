.PHONY: install run worker migrate seed lint format typecheck test test-unit test-integration \
        eval eval-gate up up-obs down logs ps k8s-render k8s-validate

PY ?= python

install:
	$(PY) -m pip install -r requirements-dev.txt

# ------------------------------------------------------------- local processes
run:
	uvicorn app.main:create_app --factory --reload --host 0.0.0.0 --port 8000

worker:
	$(PY) -m app.workers.ingestion_worker

migrate:
	alembic upgrade head

seed:
	$(PY) -m app.scripts.seed

# ------------------------------------------------------------- quality
lint:
	ruff check app tests migrations
	ruff format --check app tests migrations

format:
	ruff check --fix app tests migrations
	ruff format app tests migrations

typecheck:
	mypy app

test: test-unit test-integration

test-unit:
	pytest tests/unit -q

test-integration:
	pytest tests/integration tests/e2e -m integration -q

eval:
	$(PY) -m app.evaluation.run

eval-gate:
	$(PY) -m app.evaluation.run --gate

# ------------------------------------------------------------- docker
up:
	docker compose up -d --build
	docker compose --profile demo run --rm seed

up-obs:
	docker compose --profile observability up -d

down:
	docker compose --profile observability --profile demo down

logs:
	docker compose logs -f api worker

ps:
	docker compose ps

# ------------------------------------------------------------- kubernetes
k8s-render:
	kustomize build infra/kubernetes/overlays/$(or $(ENV),dev)

k8s-validate:
	for env in dev staging prod; do echo '---'; kustomize build infra/kubernetes/overlays/$$env; done \
	  | kubeconform -summary -strict -ignore-missing-schemas -kubernetes-version 1.30.0 -
