SHELL := /bin/bash
.DEFAULT_GOAL := help

-include make.local.mk

BUILD_DATE := $(shell date +%Y%m%d)
GIT_COMMIT := $(shell git rev-parse HEAD 2>/dev/null)
GIT_SHORT := $(shell printf "%s" "$(GIT_COMMIT)" | cut -c1-4)

IMAGE_TAG ?= $(BUILD_DATE)-$(GIT_SHORT)
REGISTRY ?= nmhhht2-registry.cucloud.cn
PROJECT ?= eureka
IMAGE_NAME ?= eureka
ARCH ?= amd64
IMAGE_REPOSITORY ?= $(REGISTRY)/$(PROJECT)/$(IMAGE_NAME)
TARGET_PLATFORM ?= linux/$(ARCH)
RELEASE_NAME ?= eureka-v2
SERVICE ?= api
APPLY ?= 0
TARGET ?= business
OPS_SCHEMA_COMPATIBLE ?= 0
IMAGE := $(IMAGE_REPOSITORY):$(IMAGE_TAG)
STATE := $(shell git rev-parse --git-path eureka-release)/$(IMAGE_REPOSITORY)/$(ARCH)/$(IMAGE_TAG)
export DEPLOY_VALUES IMAGE_PULL_SECRET_NAME PRELOADED_IMAGE_NODE
export MIGRATION_SECRET_NAME RUNTIME_DATABASE_ROLE TARGET OPS_SCHEMA_COMPATIBLE
export GIT_COMMIT IMAGE_REPOSITORY IMAGE_TAG TARGET_PLATFORM KUBE_CONTEXT NAMESPACE RELEASE_NAME IMAGE STATE

.PHONY: help check test lint build push deploy release status logs rollback clean verify-image verify-target verify-source smoke verify-release-target
help: ## Show available commands
	@awk 'BEGIN {FS=":.*## "} /^[a-z-]+:.*## / {printf "%-16s %s\n", $$1, $$2}' $(firstword $(MAKEFILE_LIST))
check: ## Check local tools
	@set -e; for cmd in git uv docker kubectl helm; do command -v $$cmd >/dev/null; done; docker info >/dev/null; git rev-parse --is-inside-work-tree >/dev/null
verify-image:
	@test -n "$$IMAGE_REPOSITORY" && [[ $$IMAGE_TAG =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}$$ ]] || { echo 'Set IMAGE_REPOSITORY and a valid IMAGE_TAG'; exit 1; }
verify-target:
	@test -n "$(KUBE_CONTEXT)" && test -n "$(NAMESPACE)" || { echo 'Set KUBE_CONTEXT and NAMESPACE'; exit 1; }
	@kubectl --context "$(KUBE_CONTEXT)" get namespace "$(NAMESPACE)" >/dev/null
verify-source:
	@test -z "$$(git status --porcelain)" || { echo 'Commit changes before building a release'; exit 1; }
	@test "$$GIT_COMMIT" = "$$(git rev-parse HEAD)" || { echo 'GIT_COMMIT must equal HEAD when building'; exit 1; }
verify-release-target:
	@case "$(TARGET)" in business|ops|all) ;; *) echo "TARGET must be business, ops or all" >&2; exit 2;; esac
	@if [ "$(TARGET)" != business ]; then case "$(NAMESPACE)" in eureka-dev|alpha-eureka-dev) ;; *) echo "Ops target requires an approved namespace" >&2; exit 2;; esac; fi
	@if [ "$(TARGET)" = all ]; then case "$(NAMESPACE):$(RELEASE_NAME)" in eureka-dev:eureka-v2|alpha-eureka-dev:alpha-eureka-v2) ;; *) echo "Business release must match the Ops namespace" >&2; exit 2;; esac; fi
	@if [ "$(TARGET)" = ops ] && [ "$(APPLY)" = 1 ] && [ "$(OPS_SCHEMA_COMPATIBLE)" != 1 ]; then echo "Ops-only rollout requires verified schema compatibility (OPS_SCHEMA_COMPATIBLE=1)" >&2; exit 2; fi
test: ## Run local tests including integration group
	uv run --locked --group integration pytest -q
lint: ## Check Helm chart
	helm lint deploy/helm/eureka
build: verify-image verify-source ## Build local image for remote architecture
	bash scripts/build.sh
push: verify-image ## Push image and record registry digest
	@set -euo pipefail; mkdir -p "$$STATE"; if [[ -f "$$STATE/digest" ]]; then unlink "$$STATE/digest"; fi; \
	 docker push "$$IMAGE" | tee "$$STATE/push.log"; \
	 digest=$$(awk '/digest: sha256:/ {for(i=1;i<=NF;i++) if($$i=="digest:") print $$(i+1)}' "$$STATE/push.log" | tail -1); \
	 [[ $$digest =~ ^sha256:[0-9a-f]{64}$$ ]] || { echo 'Registry digest missing'; exit 1; }; \
	 printf '%s\n' "$$IMAGE_REPOSITORY@$$digest" > "$$STATE/digest"
deploy: verify-image verify-target verify-release-target ## Preview target (business/ops/all); APPLY=1 performs update
	@set -euo pipefail; ref=$$(cat "$$STATE/digest"); digest=$${ref##*@}; \
	 [[ $$ref == "$$IMAGE_REPOSITORY@$$digest" && $$digest =~ ^sha256:[0-9a-f]{64}$$ ]] || { echo 'Invalid image reference'; exit 1; }; \
	 echo "Target: $(KUBE_CONTEXT) / $(NAMESPACE) / $(RELEASE_NAME) / $$ref"; \
	 IMAGE_DIGEST="$$digest" APPLY="$(APPLY)" bash scripts/deploy.sh
smoke: verify-target ## Run existing remote smoke tests
	bash scripts/smoke-test.sh
release: verify-image verify-target verify-source verify-release-target ## Test, lint, build, push, deploy selected target (APPLY=1 required)
	@test "$(APPLY)" = 1 || { echo 'Use make release APPLY=1 to authorize the update'; exit 1; }
	$(MAKE) test
	$(MAKE) lint
	$(MAKE) build IMAGE_TAG="$$IMAGE_TAG" GIT_COMMIT="$$GIT_COMMIT"
	$(MAKE) push IMAGE_TAG="$$IMAGE_TAG"
	$(MAKE) deploy IMAGE_TAG="$$IMAGE_TAG" APPLY=1
	@if [ "$(TARGET)" != ops ]; then $(MAKE) smoke; fi
status: verify-target ## Show Helm and Kubernetes status
	helm status "$(RELEASE_NAME)" --kube-context "$(KUBE_CONTEXT)" -n "$(NAMESPACE)"
	kubectl --context "$(KUBE_CONTEXT)" -n "$(NAMESPACE)" get deploy,pods,svc -l app.kubernetes.io/instance="$(RELEASE_NAME)"
logs: verify-target ## Follow selected service logs (DEPLOYMENT must be explicit)
	@test -n "$(DEPLOYMENT)" || { echo 'Set DEPLOYMENT to the actual deployment name'; exit 1; }
	kubectl --context "$(KUBE_CONTEXT)" -n "$(NAMESPACE)" logs -f "deployment/$(DEPLOYMENT)" --tail=100
rollback: verify-target ## Roll back to explicit compatible REVISION (APPLY=1)
	@test "$(APPLY)" = 1 && [[ "$(REVISION)" =~ ^[1-9][0-9]*$$ ]] || { echo 'Set APPLY=1 and a verified compatible REVISION'; exit 1; }
	helm rollback "$(RELEASE_NAME)" "$(REVISION)" --kube-context "$(KUBE_CONTEXT)" -n "$(NAMESPACE)" --wait --timeout 10m
clean: ## Remove local test/build caches only
	rm -rf .pytest_cache .ruff_cache dist build
