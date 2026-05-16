# SecondBrain — Developer Makefile
# Usage: make <target>

# PYTHON_BIN: pick the first python on PATH that matches our supported
# range (>=3.12,<3.14). Versioned interpreters come BEFORE plain `python3`
# so we prefer 3.12 even when `python3` symlinks to a newer release
# (e.g. Homebrew makes python3 -> python3.14, but protobuf and friends
# lack 3.14 wheels under opentelemetry's pinned ranges).
# Override with `make <target> PYTHON_BIN=/path/to/python3.12` if needed.
PYTHON_BIN ?= $(shell \
  for p in python3.12 python3.13 python3; do \
    if command -v $$p >/dev/null 2>&1 && \
       $$p -c 'import sys; sys.exit(0 if (3,12) <= sys.version_info < (3,14) else 1)' 2>/dev/null; then \
      echo $$p; exit 0; \
    fi; \
  done; \
  echo python3)
PYTHON := .venv/bin/python
PIP := .venv/bin/pip
SB := .venv/bin/sb
MIN_PYTHON := 3.12
MAX_PYTHON_EXCLUSIVE := 3.14
CONFIG_ROOT := $(CURDIR)/.secondbrain/config
LOCAL_CONFIG := $(CONFIG_ROOT)/config.yaml
LOCAL_STATE_DIR := $(CURDIR)/.secondbrain/state
DEMO_SOURCE_DIR := $(CURDIR)/demo_vault
LOCAL_VAULT_DIR := $(CURDIR)/.secondbrain/demo_vault
LOCAL_PROMPTS_DIR := $(LOCAL_VAULT_DIR)/_prompts
LOCAL_ENV := SB_CONFIG=$(LOCAL_CONFIG) SB_STATE_DIR=$(LOCAL_STATE_DIR) SB_VAULT_DIR=$(LOCAL_VAULT_DIR)

.PHONY: help test test-fast test-all test-slow test-integration test-changed \
       lint fmt eval eval-goldens data-agent-status context-index clean install \
       test-kernel test-meeting test-marketer test-decisions test-context-packs \
       test-travel test-autotune test-tools test-agent test-mcp test-voice test-chat \
       test-apple test-a2a test-traces test-memory test-runtime test-providers test-skills \
       test-tasks test-capture test-intelligence test-workflow test-infra \
       check-python check-venv-python quickstart test-patterns setup doctor-local quickstart-local quickstart-finish seed-demo-vault demo-knowledge \
       quickstart-docker docs-reference docs-check docs-serve

help:  ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

# ── Development setup ─────────────────────────────────────────────────────────

check-python:
	@$(PYTHON_BIN) -c 'import sys; minv=tuple(map(int, "$(MIN_PYTHON)".split("."))); maxv=tuple(map(int, "$(MAX_PYTHON_EXCLUSIVE)".split("."))); version=".".join(map(str, sys.version_info[:3])); raise SystemExit(0 if minv <= sys.version_info[:2] < maxv else f"SecondBrain supports Python >=$(MIN_PYTHON),<$(MAX_PYTHON_EXCLUSIVE); {sys.executable} is {version}. Install python3.12 or python3.13 (e.g. `brew install python@3.12`) or pass an explicit interpreter via `make setup PYTHON_BIN=/path/to/python3.12`.")'

check-venv-python:
	@$(PYTHON) -c 'import sys; minv=tuple(map(int, "$(MIN_PYTHON)".split("."))); maxv=tuple(map(int, "$(MAX_PYTHON_EXCLUSIVE)".split("."))); version=".".join(map(str, sys.version_info[:3])); raise SystemExit(0 if minv <= sys.version_info[:2] < maxv else f"SecondBrain supports Python >=$(MIN_PYTHON),<$(MAX_PYTHON_EXCLUSIVE); the current .venv uses {version}. Recreate it with `make setup PYTHON_BIN=/path/to/python3.12`.")'

setup: check-python seed-demo-vault  ## Create .venv, install editable package, and write a repo-local starter config
	$(PYTHON_BIN) -m venv .venv --prompt SecondBrain
	PIP_DISABLE_PIP_VERSION_CHECK=1 $(PYTHON) -m pip install --upgrade "pip>=24.0" "setuptools>=82.0.1" "wheel>=0.47.0"
	PIP_DISABLE_PIP_VERSION_CHECK=1 $(PIP) install --no-build-isolation -e .
	scripts/bootstrap-config --config-root $(CONFIG_ROOT) --repo-root $(CURDIR) --state-dir $(LOCAL_STATE_DIR) --vault-dir $(LOCAL_VAULT_DIR) --prompts-dir $(LOCAL_PROMPTS_DIR)
	@echo "Local config: $(LOCAL_CONFIG)"
	@echo "Run: make doctor-local"

install: check-venv-python  ## Install package in editable mode
	PIP_DISABLE_PIP_VERSION_CHECK=1 $(PYTHON) -m pip install --upgrade "pip>=24.0" "setuptools>=82.0.1" "wheel>=0.47.0"
	PIP_DISABLE_PIP_VERSION_CHECK=1 $(PIP) install --no-build-isolation -e ".[dev]"

seed-demo-vault:  ## Seed the mutable repo-local demo vault from committed fixtures
	mkdir -p $(LOCAL_VAULT_DIR)
	cp -R $(DEMO_SOURCE_DIR)/. $(LOCAL_VAULT_DIR)/

doctor-local:  ## Run doctor against the repo-local config/state/vault layout
	$(LOCAL_ENV) $(PYTHON) -m brain.cli doctor

demo-knowledge:  ## Run an offline-safe knowledge demo against the repo-local demo vault
	$(MAKE) seed-demo-vault
	$(LOCAL_ENV) $(PYTHON) -m brain.cli ingest $(LOCAL_VAULT_DIR)/00_inbox/orion-launch-notes.md
	$(LOCAL_ENV) $(PYTHON) -m brain.cli ingest $(LOCAL_VAULT_DIR)/03_decisions/2026-04-18-release-scope.md
	$(LOCAL_ENV) $(PYTHON) -m brain.cli ingest $(LOCAL_VAULT_DIR)/04_meetings/2026-04-19-product-sync.md
	$(LOCAL_ENV) $(PYTHON) -m brain.cli context index --json
	$(LOCAL_ENV) $(PYTHON) -m brain.cli ask "What are the main active priorities for the Orion release?" --no-synthesize

# ── Testing ───────────────────────────────────────────────────────────────────

# ── Test tiers ────────────────────────────────────────────────────────────────
# Three loops, in order of how often you should reach for them:
#
#   make test-memory-api   ~20s   smoke — everyday "did I break the Memory API"
#   make test-changed     varies map files in `git diff main...HEAD` to tests
#   make test             ~6 min  full fast tier — skips @slow / @integration
#   make test-all         ~20 min full suite (CI only)
#
# Marker discipline: heavy or out-of-process tests should carry
# `pytestmark = [pytest.mark.slow]` or `pytest.mark.integration`. Run
# `scripts/classify_slow_tests.py` + `scripts/apply_test_markers.py` to
# refresh markers. See tests/SLOW_TAIL.md.

test:  ## Fast tier — full pytest minus @slow / @integration (~6 min).
	$(PYTHON) -m pytest -q --tb=short -m "not slow and not integration"

test-fast: test  ## Alias for `make test` (kept for back-compat).

test-all:  ## Full suite including @slow + @integration. Long-running, CI tier.
	$(PYTHON) -m pytest -q --tb=short -m ""

test-slow:  ## Only @slow tests.
	$(PYTHON) -m pytest -q --tb=short -m "slow"

test-integration:  ## Only @integration tests.
	$(PYTHON) -m pytest -q --tb=short -m "integration"

test-changed:  ## Run tests mapped from `git diff` against main (default) or $(BASE).
	scripts/test-changed.sh $(BASE)

test-memory-api:  ## Run Memory API test surface only (~30s dev loop)
	$(PYTHON) -m pytest -q --tb=short \
	  tests/test_memory_api_v1_routes.py \
	  tests/test_memory_api_v1_e2e.py \
	  tests/test_memory_api_contract.py \
	  tests/test_serve_health.py \
	  tests/test_serve_metrics.py \
	  tests/test_serve_logging.py \
	  tests/test_chunk_quality.py \
	  tests/test_near_dup_dedup.py \
	  tests/test_memory_promotion.py \
	  tests/test_promotion_adapters.py \
	  tests/test_entity_extraction.py \
	  tests/test_entity_aware_retrieval.py \
	  tests/test_episodic_access_counters.py

# ── Domain test targets ──────────────────────────────────────────────────────

test-travel:  ## Run travel domain tests
	$(PYTHON) -m pytest tests/travel/ -v --tb=short

test-autotune:  ## Run autotune domain tests
	$(PYTHON) -m pytest tests/autotune/ -v --tb=short

test-tools:  ## Run tools domain tests
	$(PYTHON) -m pytest tests/tools/ -v --tb=short

test-agent:  ## Run agent domain tests
	$(PYTHON) -m pytest tests/agent/ -v --tb=short

test-context-packs:  ## Run context packs tests
	$(PYTHON) -m pytest tests/context/ -v --tb=short

test-tasks:  ## Run tasks domain tests
	$(PYTHON) -m pytest tests/tasks/ -v --tb=short

test-skills:  ## Run skills domain tests
	$(PYTHON) -m pytest tests/skills/ -v --tb=short

test-mcp:  ## Run MCP domain tests
	$(PYTHON) -m pytest tests/mcp/ -v --tb=short

test-voice:  ## Run voice domain tests
	$(PYTHON) -m pytest tests/voice/ -v --tb=short

test-chat:  ## Run chat domain tests
	$(PYTHON) -m pytest tests/chat/ -v --tb=short

test-apple:  ## Run Apple domain tests
	$(PYTHON) -m pytest tests/apple/ -v --tb=short

test-a2a:  ## Run A2A domain tests
	$(PYTHON) -m pytest tests/a2a/ -v --tb=short

test-traces:  ## Run traces domain tests
	$(PYTHON) -m pytest tests/traces/ -v --tb=short

test-memory:  ## Run memory domain tests
	$(PYTHON) -m pytest tests/memory/ -v --tb=short

test-runtime:  ## Run runtime domain tests
	$(PYTHON) -m pytest tests/runtime/ -v --tb=short

test-providers:  ## Run providers domain tests
	$(PYTHON) -m pytest tests/providers/ -v --tb=short

test-kernel:  ## Run kernel-only tests
	$(PYTHON) -m pytest tests/kernel/ -v --tb=short

test-meeting:  ## Run MeetingCopilotAgent tests
	$(PYTHON) -m pytest tests/meeting/ -v --tb=short

test-marketer:  ## Run marketer agent tests
	$(PYTHON) -m pytest tests/marketer/ -v --tb=short

test-decisions:  ## Run decision subsystem tests
	$(PYTHON) -m pytest tests/decision/ -v --tb=short

test-workflow:  ## Run workflow domain tests
	$(PYTHON) -m pytest tests/workflow/ -v --tb=short

test-intelligence:  ## Run intelligence domain tests
	$(PYTHON) -m pytest tests/intelligence/ -v --tb=short

test-capture:  ## Run capture domain tests
	$(PYTHON) -m pytest tests/capture/ -v --tb=short

test-infra:  ## Run infrastructure/cross-cutting tests
	$(PYTHON) -m pytest tests/infra/ -v --tb=short

test-patterns:  ## Run agent patterns library tests
	$(PYTHON) -m pytest tests/patterns/ -v --tb=short

bench-patterns:  ## Benchmark all agent patterns (offline, no API key required)
	$(PYTHON) brain/patterns/bench.py --runs 10

docs:  ## Build documentation with mkdocs
	NO_MKDOCS_2_WARNING=true $(PYTHON) -m mkdocs build

docs-serve:  ## Serve documentation locally with live reload
	NO_MKDOCS_2_WARNING=true $(PYTHON) -m mkdocs serve

docs-reference:  ## Regenerate auto-gen reference docs (cli, providers, decisions, pages-index)
	$(SB) docs all --write

docs-check:  ## Verify auto-gen docs are in sync + mkdocs builds cleanly (CI hook)
	$(SB) docs check
	NO_MKDOCS_2_WARNING=true $(PYTHON) -m mkdocs build --strict

# ── Linting / formatting ──────────────────────────────────────────────────────

lint:  ## Run ruff linter + layer-boundary check
	$(PYTHON) -m ruff check brain/ tests/ --select=E,W,F,I
	$(PYTHON) tools/check_layers.py

check-layers:  ## Run only the layer-boundary linter
	$(PYTHON) tools/check_layers.py

check-silent-failures:  ## Surface swallowed-exception / no-log handlers above baseline
	$(PYTHON) tools/check_silent_failures.py --min-severity high

check-test-quality:  ## Surface empty / no-assertion / unexplained-skip tests above baseline
	$(PYTHON) tools/check_test_quality.py --min-severity high

fmt:  ## Auto-format with ruff
	$(PYTHON) -m ruff format brain/ tests/

# ── Eval ──────────────────────────────────────────────────────────────────────

eval:  ## Run eval suite (core) + data-agent unit tests
	$(SB) eval run --suite core 2>/dev/null || $(PYTHON) -m pytest tests/ -k "eval or e2e" -q --tb=short
	$(PYTHON) -m pytest tests/data_agent/ -q --tb=short

eval-goldens:  ## Run golden SQL eval harness against all goldens/
	$(SB) eval run --json 2>/dev/null | python3 -c \
	  "import sys,json; r=json.load(sys.stdin); print(f\"Goldens: {r['passed']}/{r['total']} passed\"); sys.exit(0 if r['status']=='passed' else 1)"

eval-retrieval:  ## Benchmark all available embedding providers on retrieval goldens
	$(SB) embeddings benchmark --goldens brain/evals/fixtures/retrieval/seed_goldens.jsonl

eval-dogfood:  ## SB-on-SB dogfood eval — Memory API vs grep on SecondBrain's own corpus
	$(PYTHON) -m brain.evals.dogfood.runner

eval-memory-api:  ## Memory API v1 quality scorecard — published numbers for adoption decisions
	@echo "── Memory API v1 quality scorecard ──"
	@echo "(retrieval recall, precision, nDCG, MRR + latency)"
	$(SB) embeddings benchmark --goldens brain/evals/fixtures/retrieval/seed_goldens.jsonl --json 2>/dev/null \
	  | $(PYTHON) -c "import sys,json; d=json.load(sys.stdin); \
	    [print(f\"  {k:>22}: {v}\") for k,v in d.items()]" || true
	@echo ""
	@echo "── SQL goldens (data agent) ──"
	$(MAKE) eval-goldens
	@echo ""
	@echo "── Citation gate (Memory API contract test) ──"
	$(PYTHON) -m pytest tests/test_memory_api_contract.py -q --override-ini="addopts="

data-agent-status:  ## Show Data Agent readiness
	$(SB) data-agent status

context-index:  ## Compile the 6-layer Context Pyramid (run daily/after changes)
	$(SB) context index

# ── Demo ──────────────────────────────────────────────────────────────────────

demo:  ## Run demo script showing all three agents
	$(PYTHON) scripts/demo_agents.py

# ── Clean ─────────────────────────────────────────────────────────────────────

quickstart: quickstart-local  ## New-user quickstart using portable repo-local config and demo vault

quickstart-local:  ## Repo-local quickstart using portable config and demo vault
	$(MAKE) setup
	$(MAKE) doctor-local
	$(MAKE) demo-knowledge
	$(PYTHON) examples/patterns/01_react_agent.py
	$(MAKE) quickstart-finish

quickstart-finish:  ## Verify quickstart end-to-end and print contributor next-steps banner
	$(LOCAL_ENV) $(PYTHON) scripts/quickstart_finish.py

# ── Integration stack ─────────────────────────────────────────────────────────

check-stack:  ## Verify Ollama / n8n / Dify are reachable
	$(PYTHON) scripts/check_stack.py

stack-up:  ## Start optional self-hosted stack (Ollama + n8n + Dify)
	docker compose -f deploy/docker-compose.yml --env-file .env.stack up -d

stack-down:  ## Stop optional self-hosted stack
	docker compose -f deploy/docker-compose.yml down

stack-pull-models:  ## Pull default Ollama models into the running stack
	docker compose -f deploy/docker-compose.yml --profile pull-models run --rm ollama_pull

test-integrations:  ## Run integration adapter unit tests (no live services needed)
	$(PYTHON) -m pytest tests/test_ollama_embeddings.py tests/test_n8n_adapter.py tests/test_dify_adapter.py tests/test_integrations_disabled.py -v --tb=short

clean:  ## Remove Python cache files
	find . -type d -name __pycache__ -not -path "./.venv/*" -exec rm -rf {} + 2>/dev/null || true
	find . -type f -name "*.pyc" -not -path "./.venv/*" -delete 2>/dev/null || true

# ── Docker Memory API quickstart ──────────────────────────────────────────────

quickstart-docker:  ## Build + run the SecondBrain Memory API via docker compose
	@echo ""
	@echo "════════════════════════════════════════════════════════════════════"
	@echo "  SecondBrain — Docker Memory API quickstart"
	@echo "  Building image, starting daemon, waiting for /health to go green."
	@echo "════════════════════════════════════════════════════════════════════"
	@echo ""
	@TOKEN=$${SB_SERVE_TOKEN:-}; \
	if [ -z "$$TOKEN" ] || [ "$$TOKEN" = "changeme-please" ]; then \
	  TOKEN=$$(uv run sb serve-token show --create); \
	  echo "Generated SB_SERVE_TOKEN with sb serve-token."; \
	fi; \
	SB_SERVE_TOKEN="$$TOKEN" docker compose build || exit 1; \
	SB_SERVE_TOKEN="$$TOKEN" docker compose up -d
	@echo ""
	@echo "Waiting for http://localhost:8765/health (up to 180s)…"
	@i=0; while [ $$i -lt 60 ]; do \
	  if curl -fsS http://localhost:8765/health >/dev/null 2>&1; then \
	    echo "  ok — daemon is healthy."; \
	    break; \
	  fi; \
	  i=$$((i+1)); \
	  sleep 3; \
	done; \
	if ! curl -fsS http://localhost:8765/health >/dev/null 2>&1; then \
	  echo "  /health did not respond in 180s. Check: docker compose logs secondbrain"; \
	  exit 1; \
	fi
	@TOKEN=$${SB_SERVE_TOKEN:-$$(uv run sb serve-token show --create)}; \
	echo ""; \
	echo "════════════════════════════════════════════════════════════════════"; \
	echo "  SecondBrain Memory API is up at http://localhost:8765"; \
	echo "  Bearer token: $$TOKEN"; \
	echo ""; \
	echo "  Try the Memory API v1 memory recall route:"; \
	echo ""; \
	echo "    curl -H 'Authorization: Bearer '$$TOKEN \\"; \
	echo "      'http://localhost:8765/v1/memory/recall?query=hello&top_k=3'"; \
	echo ""; \
	echo "  Or hit the unauthenticated health probe:"; \
	echo ""; \
	echo "    curl http://localhost:8765/health"; \
	echo ""; \
	echo "  Logs:    docker compose logs -f secondbrain"; \
	echo "  Stop:    docker compose down"; \
	echo "════════════════════════════════════════════════════════════════════"
