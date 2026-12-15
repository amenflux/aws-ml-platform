# Common tasks. CI calls these same targets, so a green `make` is a green CI.

RENDERED := .build/rendered.yaml
CHART    := deploy/helm/inference-api
CI_VALUES := deploy/helm/ci-values.yaml

.PHONY: help up down test test-api test-ml test-contract lint helm-lint tf-validate scan

help:
	@grep -E '^[a-z-]+:.*?## ' $(MAKEFILE_LIST) | awk -F':.*?## ' '{printf "  %-14s %s\n", $$1, $$2}'

up: ## Start the local stack (API, Qdrant, Prometheus, Grafana, load generator)
	docker compose up -d --build

down: ## Stop the local stack
	docker compose down

test: test-api test-ml test-contract ## All tests

test-api: ## Inference API integration tests
	cd services/inference-api && pytest -q

test-ml: ## Train, evaluate and serve the model on synthetic data; build the pipeline
	cd ml && pytest -q

test-contract: ## Training/serving feature contract
	pytest -q tests/contract

lint: ## Ruff over all Python, terraform fmt over all infrastructure
	ruff check . && ruff format --check .
	terraform fmt -check -recursive infra

helm-lint: ## Lint the chart and render it to .build/ for validation and scanning
	helm lint --strict $(CHART) -f $(CI_VALUES)
	@mkdir -p $(dir $(RENDERED))
	helm template inference-api $(CHART) -n inference -f $(CI_VALUES) > $(RENDERED)

tf-validate: ## Validate every Terraform root
	for stack in infra/bootstrap infra/envs/dev; do \
		(cd $$stack && terraform init -backend=false -input=false > /dev/null && terraform validate) || exit 1; \
	done

scan: helm-lint ## Checkov over Terraform, rendered manifests, Dockerfiles and workflows
	checkov --config-file .checkov.yaml -d infra --framework terraform
	checkov --config-file .checkov.yaml -f $(RENDERED) --framework kubernetes
	checkov --config-file .checkov.yaml -d . --framework dockerfile github_actions
