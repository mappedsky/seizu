# bash needed for pipefail
SHELL := /bin/bash

args = `arg="$(filter-out $@,$(MAKECMDGOALS))" && echo $${arg:-${1}}`

# Automatically include --profile auth if auth is enabled in .env
AUTH_PROFILE := $(shell grep -q 'DEVELOPMENT_ONLY_REQUIRE_AUTH=true' .env 2>/dev/null && echo '--profile auth' || echo '')
# Automatically include --profile external-mcp when its local integration is enabled.
# The local gateway signs users in through Authentik, so it brings the auth profile.
EXTERNAL_MCP_PROFILE := $(shell grep -q '^MCP_EXTERNAL_ENABLED=true' .env 2>/dev/null && echo '--profile external-mcp --profile auth' || echo '')
# Automatically include the local trace collector when enabled in .env.
OTEL_PROFILE := $(shell grep -q '^OTEL_COLLECTOR_ENABLED=true' .env 2>/dev/null && echo '--profile tracing' || echo '')
# Automatically include the local KMS emulator when `make kms_enable` has run.
KMS_PROFILE := $(shell grep -q '^KMS_EMULATOR_ENABLED=true' .env 2>/dev/null && echo '--profile kms' || echo '')
COMPOSE_PROFILES := $(AUTH_PROFILE) $(EXTERNAL_MCP_PROFILE) $(OTEL_PROFILE) $(KMS_PROFILE)
# Every profile a toggle above can turn on.
OPTIONAL_PROFILES := --profile auth --profile external-mcp --profile tracing --profile kms

# Graph credentials from .env, which `make arcadedb` fills in, as Compose resolves
# them (quoting, comments, interpolation, shell overrides), so they match what the
# services are given. Neo4j runs without authentication in dev and ignores them.
compose_env = $(shell docker compose config --environment 2>/dev/null | sed -n 's/^$(1)=//p' | tail -n 1)
# The writer identities, for the integration tests that check what each may do.
# Exported to the recipe and passed by name, so no password is on a command line.
GRAPH_WRITER_IDENTITIES := GRAPH_SYNC_NEO4J_USER GRAPH_SYNC_NEO4J_PASSWORD CARTOGRAPHY_NEO4J_USER CARTOGRAPHY_NEO4J_PASSWORD
GRAPH_IDENTITY_ENV := $(foreach key,$(GRAPH_WRITER_IDENTITIES),-e $(key))
# Expanded only by the recipes that use it.
CARTOGRAPHY_NEO4J_USER = $(call compose_env,CARTOGRAPHY_NEO4J_USER)
# Manual cartography runs sign in as cartography's identity when one is set.
CARTOGRAPHY_AUTH_ARGS = $(if $(CARTOGRAPHY_NEO4J_USER),--neo4j-user=$(CARTOGRAPHY_NEO4J_USER) --neo4j-password-env-var=NEO4J_PASSWORD,)

# The environment lives in the image, so a dependency change is a rebuild. A
# `uv sync` in `docker compose run --rm` is discarded with the container it ran
# in, and the test container that follows never sees it. Cached when
# pyproject.toml and uv.lock have not moved.
.PHONY: build
build:
	docker compose build seizu

# Deprecated alias: syncing a throwaway container never affected anything.
.PHONY: uv_sync
uv_sync: build

junit:
	mkdir -p junit

.PHONY: test
test: test_unit test_frontend

.PHONY: test_unit
test_unit: junit build
	docker compose run --rm --no-deps seizu uv run --frozen --no-sync pytest --strict --junitxml=coverage/unit.xml --cov=reporting --cov=seizu_schema --cov=seizu_cli --cov=cartography_sync --cov-fail-under=0 --cov-report=html:coverage/cov_html --cov-report=xml:coverage/cov.xml --cov-report=json:coverage/cov.json --cov-report=term --no-cov-on-fail tests/unit
	docker compose run --rm --no-deps seizu scripts/check_unit_coverage.py

.PHONY: test_critical_branches
test_critical_branches: junit build
	docker compose run --rm --no-deps seizu scripts/test_critical_branches.sh

.PHONY: test_mutations
test_mutations: build
	docker compose run --rm --no-deps seizu scripts/test_mutations.sh

# Against whichever graph database the dev stack runs (make neo4j_current,
# neo4j_latest or arcadedb).
.PHONY: test_integration
test_integration test_query_validator_live test_graph_live: export GRAPH_SYNC_NEO4J_USER = $(call compose_env,GRAPH_SYNC_NEO4J_USER)
test_integration test_query_validator_live test_graph_live: export GRAPH_SYNC_NEO4J_PASSWORD = $(call compose_env,GRAPH_SYNC_NEO4J_PASSWORD)
test_integration test_query_validator_live test_graph_live: export CARTOGRAPHY_NEO4J_USER = $(call compose_env,CARTOGRAPHY_NEO4J_USER)
test_integration test_query_validator_live test_graph_live: export CARTOGRAPHY_NEO4J_PASSWORD = $(call compose_env,CARTOGRAPHY_NEO4J_PASSWORD)
test_integration: config_setup
	docker compose run --rm -e TEST_POSTGRES_URL=postgresql://seizu:seizu@postgres:5432/seizu $(GRAPH_IDENTITY_ENV) seizu uv run --frozen --no-sync pytest -o cache_dir=/tmp/pytest_cache tests/integration -v

.PHONY: test_query_validator_live
test_query_validator_live: config_setup
	docker compose run --rm $(GRAPH_IDENTITY_ENV) -e HYPOTHESIS_STORAGE_DIRECTORY=/tmp/hypothesis seizu uv run --frozen --no-sync pytest -o cache_dir=/tmp/pytest_cache tests/integration/reporting/services/query_validator_test.py -v

# The validator and per-engine tests, against whichever graph database
# `make neo4j_current|neo4j_latest|arcadedb` selected.
.PHONY: test_graph_live
test_graph_live: config_setup
	docker compose run --rm $(GRAPH_IDENTITY_ENV) -e HYPOTHESIS_STORAGE_DIRECTORY=/tmp/hypothesis seizu uv run --frozen --no-sync pytest -o cache_dir=/tmp/pytest_cache tests/integration/reporting/services/query_validator_test.py tests/integration/reporting/services/graph_engine_test.py -v

# Verifies every cartography_sync registry flag exists in the pinned image's
# CLI — run after bumping the Dockerfile.cartography pin.
.PHONY: cartography_contract_test
cartography_contract_test: build_cartography_worker
	docker run --rm --network none --entrypoint python ghcr.io/mappedsky/seizu-cartography -m cartography_sync.contract_check

.PHONY: remediation_smoke
# Manual, real-network smoke test of the CVE remediation sandbox path. Runs in
# the temporal worker service so it inherits the SANDBOX_*/REMEDIATION_* config.
# Default: the two-sandbox git auth+handoff path (install gh, clone, extract a
#   patch, push it from a fresh sandbox, delete the branch).
#   Requires REMEDIATION_GITHUB_TOKEN (+ SANDBOX_API_KEY on E2B). Usage:
#     make remediation_smoke SMOKE_REPO=org/repo
# SMOKE_FORK=1 (or REMEDIATION_USE_FORK=true in .env): exercise the fork path —
#   ensure the bot fork, push the branch to the fork, delete it there. SMOKE_REPO
#   then only needs read/fork access. Usage:
#     make remediation_smoke SMOKE_REPO=org/repo SMOKE_FORK=1
# SMOKE_PROXY=1: instead probe the credential proxy (boot a private LiteLLM proxy,
#   mint a key, reach it from a second sandbox). Requires SANDBOX_AGENT_* with a
#   real provider key (+ SANDBOX_AGENT_MODEL for opencode). Usage:
#     make remediation_smoke SMOKE_PROXY=1
# SMOKE_MODEL=1: run the coding-agent CLI once with a run's real env and check
#   its model answers -- the model credentials, including Bedrock role
#   credentials (SANDBOX_AGENT_MODEL_PROVIDER=bedrock). Usage:
#     make remediation_smoke SMOKE_MODEL=1
# Sandboxes open where a run's would: E2B, or on bedrock the coding agent's own
#   runtime (SANDBOX_AGENT_BEDROCK_*).
remediation_smoke:
	docker compose run --rm --no-deps -e SMOKE_REPO="$(SMOKE_REPO)" -e SMOKE_FORK="$(SMOKE_FORK)" \
		-e SMOKE_PROXY="$(SMOKE_PROXY)" -e SMOKE_MODEL="$(SMOKE_MODEL)" \
		seizu-temporal-worker uv run --frozen --no-sync python -m scripts.remediation_smoke

# Runs on the host, not in a container: it recreates the seizu service between
# arms, which it could not do from inside that service. Standard library only,
# so the host needs no project environment.
chat_harness:
	python3 -m scripts.chat_harness --samples $(or $(SAMPLES),4) \
		--turns $(or $(TURNS),2) --user-id $(USER_ID) \
		$(if $(PROMPTS),--prompts $(PROMPTS),) --arms $(ARMS)

.PHONY: test_frontend
test_frontend:
	@docker compose run --rm --no-deps seizu-node bun run type-check

# Runs on the host: the hooks need git, which the container does not have.
# The mypy hook shells out to `uv run`, which creates the project environment
# on first use.
.PHONY: lint
lint:
	pre-commit run --all-files

.PHONY: lock
lock:
	docker compose run --rm seizu uv lock

.PHONY: lock_update
lock_update:
	docker compose run --rm seizu uv lock --upgrade

.PHONY: rebuild
rebuild:
	docker compose build seizu
	docker compose run --rm --no-deps seizu-node bun run build

# Build the cartography sync-worker image (Dockerfile.cartography: pinned
# upstream cartography + the cartography_sync activity worker).
.PHONY: build_cartography_worker
build_cartography_worker:
	docker compose build seizu-cartography-worker

# Recompiles the sync worker's hash-locked requirements.txt from
# requirements.in. Hashes cover every platform's wheels; the Python version
# matches the pinned cartography image's interpreter.
.PHONY: lock_cartography_requirements
lock_cartography_requirements:
	docker compose run --rm --no-deps seizu uv pip compile --generate-hashes \
		--universal --python-version 3.13 --no-header \
		-o cartography_sync/requirements.txt cartography_sync/requirements.in

.PHONY: drop_db
drop_db: down
	@echo "Removing postgres_data volume..."
	@docker volume rm -f seizu_postgres_data
	@echo "Done. Run 'make up' to recreate and 'make seed_dashboard' to reseed."

.PHONY: drop_auth_db
drop_auth_db:
	docker compose --profile auth stop authentik-server authentik-worker authentik-postgresql
	docker compose --profile auth rm -f authentik-server authentik-worker authentik-postgresql
	@echo "Removing authentik_postgres_data volume..."
	docker volume rm -f seizu_authentik_postgres_data
	@echo "Done. Run 'make up' to recreate Authentik."

.PHONY: seed_dashboard
seed_dashboard:
	docker compose $(COMPOSE_PROFILES) run --rm seizu uv run --frozen --no-sync python -m seizu_cli --api-url http://seizu:8080 seed --config .config/dev/seizu/reporting-dashboard.yaml $(ARGS)

.PHONY: schema
schema: generate_openapi
	docker compose run --rm seizu uv run --frozen --no-sync python -m reporting.schema.cli export > schema/reporting-schema.json
	docker compose run --rm --no-deps seizu uv run --frozen --no-sync python -m reporting.schema.cli export-sandbox-protocol > schema/sandbox-protocol-v1.json

# Export the OpenAPI spec from the FastAPI app (no backend connections required).
.PHONY: generate_openapi
generate_openapi:
	docker compose run --rm --no-deps -e CHAT_ENABLED=true -e GRAPH_SYNC_ENABLED=true seizu uv run --frozen --no-sync python -c "from reporting.app import create_app; import json; app = create_app(); print(json.dumps(app.openapi()))" > schema/openapi.json

# Generate a client library from schema/openapi.json using openapi-generator-cli.
# Usage: make generate_client LANG=go
#        make generate_client LANG=typescript-fetch
#        make generate_client LANG=java
# See https://openapi-generator.tech/docs/generators for all supported languages.
LANG ?= python
.PHONY: generate_client
generate_client: generate_openapi
	docker run --rm \
		-v $(PWD):/local \
		openapitools/openapi-generator-cli generate \
		-i /local/schema/openapi.json \
		-g $(LANG) \
		-o /local/generated/$(LANG)-client \
		--package-name seizu_client

# Build the standalone Seizu server package (wheel + sdist). Output lands in dist/.
.PHONY: build_server
build_server:
	docker compose run --rm --no-deps seizu-node bun run build
	docker compose run --rm seizu uv build --package seizu --wheel

# Build the separately releasable seizu-cli package (wheel + sdist).
.PHONY: build_cli
build_cli:
	docker compose run --rm seizu uv build --package seizu-cli --wheel

.PHONY: docs
# Builds the Sphinx site via docs/build.sh, which uses its own isolated
# virtualenv under docs/.venv. No schema generation is needed — the docs
# do not consume the JSON schema anymore.
docs:
	@bash docs/build.sh

.PHONY: bun
bun:
	@docker compose run seizu-node bun $(call args)

.PHONY: setup
config_setup:
	@./.config/setup.sh

.PHONY: check_legacy_persistence_config
check_legacy_persistence_config:
	@if grep -Eq '^(REPORT_STORE_BACKEND|DYNAMODB_TABLE_NAME|DYNAMODB_REGION|DYNAMODB_ENDPOINT_URL|DYNAMODB_CREATE_TABLE|CHAT_CHECKPOINT_BACKEND|CHAT_CHECKPOINT_TABLE_NAME|CHAT_CHECKPOINT_ENABLE_COMPRESSION|CHAT_CHECKPOINT_S3_BUCKET|CHAT_CHECKPOINT_S3_ENDPOINT_URL|CHAT_CHECKPOINT_S3_KEY_PREFIX|CHAT_CHECKPOINT_TTL_SECONDS)=' .env 2>/dev/null; then \
		echo "Removed DynamoDB persistence settings remain in .env." >&2; \
		echo "Migrate first, then remove them; see docs/root/install/upgrading.md#migrating-from-dynamodb-to-postgresql." >&2; \
		exit 1; \
	fi

# Removes the containers of optional services whose toggle is now off, so
# disabling one takes effect on the next `make up` without a `make down`, and a
# Docker restart cannot bring it back under its restart policy.
.PHONY: remove_disabled_services
remove_disabled_services: config_setup
	@disabled=$$(comm -12 \
		<(comm -23 <(docker compose $(OPTIONAL_PROFILES) config --services | sort) \
			<(docker compose $(COMPOSE_PROFILES) config --services | sort)) \
		<(docker compose $(OPTIONAL_PROFILES) ps -a --services | sort)); \
	if [ -n "$$disabled" ]; then \
		echo "Removing disabled services:" $$disabled; \
		docker compose $(OPTIONAL_PROFILES) rm --stop --force $$disabled; \
	fi

.PHONY: up
up: config_setup check_legacy_persistence_config remove_disabled_services
	docker compose $(COMPOSE_PROFILES) up $(call args)

.PHONY: down
down:
	# Stop optional services even after their startup toggles have been disabled.
	docker compose --profile '*' down

# The graph database the dev stack runs as its `neo4j` service. Each switch
# writes COMPOSE_FILE and GRAPH_DB_ENGINE to .env; see scripts/dev_graph_engine.py.
.PHONY: neo4j_current
neo4j_current: config_setup
	@python3 scripts/dev_graph_engine.py neo4j_current
	@echo "Neo4j current dev database selected (neo4j:5.26, volume neo4j_data). Run 'make down && make up' to apply."

.PHONY: neo4j_latest
neo4j_latest: config_setup
	@mkdir -p ./.compose/neo4j-latest/logs ./.compose/neo4j-latest/plugins
	@python3 scripts/dev_graph_engine.py neo4j_latest
	@echo "Neo4j latest database selected (volume neo4j_latest_data). Run 'make down && make up' to apply."

.PHONY: arcadedb
arcadedb: config_setup
	@python3 scripts/dev_graph_engine.py arcadedb
	@echo "ArcadeDB selected (volume arcadedb_data), with a user per service. Run 'make down && make up' to apply."

.PHONY: auth_enable
auth_enable:
	@perl -pi -e 's/DEVELOPMENT_ONLY_REQUIRE_AUTH=false/DEVELOPMENT_ONLY_REQUIRE_AUTH=true/' .env
	@echo "Auth enabled in .env. Run 'make down && make up' to apply."

.PHONY: auth_enable_bootstrap
auth_enable_bootstrap:
	@grep -q '^SESSION_TOKEN_ENCRYPTION_KEY=.\+' .env 2>/dev/null \
		|| echo "SESSION_TOKEN_ENCRYPTION_KEY=$$(openssl rand -base64 32)" >> .env
	@grep -q '^REPORT_QUERY_SIGNING_SECRET=.\+' .env 2>/dev/null \
		|| echo "REPORT_QUERY_SIGNING_SECRET=$$(openssl rand -hex 64)" >> .env
	@$(MAKE) auth_enable
	@echo "Secrets written to .env. Run 'make down && make up' to apply."

.PHONY: auth_disable
auth_disable:
	@perl -pi -e 's/DEVELOPMENT_ONLY_REQUIRE_AUTH=true/DEVELOPMENT_ONLY_REQUIRE_AUTH=false/' .env
	@# The external MCP gateway signs users in through Authentik, so it would keep the auth profile running.
	@if grep -q '^MCP_EXTERNAL_ENABLED=true' .env 2>/dev/null; then \
		python3 scripts/dev_external_mcp.py disable; \
		echo "External MCP disabled too: its gateway signs users in through Authentik. 'make external_mcp_enable' turns it back on."; \
	fi
	@echo "Auth disabled in .env. Run 'make down && make up' to apply."

.PHONY: otel_enable
otel_enable:
	@test -f .env || cp .env.example .env
	@set -e; for setting in OTEL_COLLECTOR_ENABLED=true TELEMETRY_ENABLED=true TELEMETRY_OTLP_ENDPOINT=http://otel-collector:4318/v1/traces; do \
		key=$${setting%%=*}; \
		if grep -q "^$$key=" .env; then \
			SEIZU_OTEL_KEY="$$key" SEIZU_OTEL_SETTING="$$setting" perl -pi -e 's/^\Q$$ENV{SEIZU_OTEL_KEY}\E=.*/$$ENV{SEIZU_OTEL_SETTING}/' .env; \
		else \
			echo "$$setting" >> .env; \
		fi; \
	done
	@echo "Local tracing enabled in .env. Run 'make down && make up' to apply."

.PHONY: otel_disable
otel_disable:
	@test -f .env || cp .env.example .env
	@grep -q '^OTEL_COLLECTOR_ENABLED=' .env \
		&& perl -pi -e 's/^OTEL_COLLECTOR_ENABLED=.*/OTEL_COLLECTOR_ENABLED=false/' .env \
		|| echo 'OTEL_COLLECTOR_ENABLED=false' >> .env
	@perl -pi -e 's|^TELEMETRY_OTLP_ENDPOINT=http://otel-collector:4318/v1/traces\s*$$|TELEMETRY_OTLP_ENDPOINT=\n|' .env
	@echo "Local tracing disabled in .env. Run 'make down && make up' to apply."

# Puts every dev MCP server behind the local Pomerium gateway (user_oauth) and
# writes the settings that needs into .env; see scripts/dev_external_mcp.py.
.PHONY: external_mcp_enable
external_mcp_enable:
	@python3 scripts/dev_external_mcp.py enable
	@echo "External MCP enabled. Run 'make down && make up', then connect each gateway on Chat Connections."

.PHONY: external_mcp_disable
external_mcp_disable:
	@python3 scripts/dev_external_mcp.py disable
	@echo "External MCP disabled in .env. Run 'make down && make up' to apply."

.PHONY: kms_enable
kms_enable:
	@python3 scripts/dev_kms.py enable
	@echo "KMS emulator enabled. Run 'make down && make up'; browsers sign in again, and existing vault grants still open."

.PHONY: kms_disable
kms_disable:
	@python3 scripts/dev_kms.py disable
	@echo "KMS emulator disabled in .env. Run 'make down && make up'; anything sealed under it no longer opens."

.PHONY: reseal_vault
reseal_vault:
	docker compose $(COMPOSE_PROFILES) run --rm seizu uv run --frozen --no-sync python -m reporting.commands.reseal_vault

.PHONY: apoc_enable
apoc_enable:
	@grep -q 'NEO4J_PLUGINS=' .env 2>/dev/null \
		&& perl -pi -e 's/NEO4J_PLUGINS=.*/NEO4J_PLUGINS=["apoc"]/' .env \
		|| echo 'NEO4J_PLUGINS=["apoc"]' >> .env
	@echo "APOC enabled in .env. Run 'make down && make up' to apply (downloads on first start)."

.PHONY: apoc_disable
apoc_disable:
	@grep -q 'NEO4J_PLUGINS=' .env 2>/dev/null \
		&& perl -pi -e 's/NEO4J_PLUGINS=.*/NEO4J_PLUGINS=/' .env \
		|| true
	@rm -f .compose/neo4j/plugins/apoc-*.jar
	@echo "APOC disabled. Run 'make down && make up' to apply."

.PHONY: restart
restart:
	docker compose restart $(call args)

.PHONY: logs
logs:
	docker compose logs -f $(call args)

.PHONY: sync_aws
sync_aws:
	docker compose run cartography --neo4j-uri=bolt://neo4j:7687 $(CARTOGRAPHY_AUTH_ARGS) --selected-modules=create-indexes,aws,analysis --aws-sync-all-profiles --permission-relationships-file=/etc/cartography/permission_relationships.yaml

.PHONY: sync_k8s
sync_k8s:
	docker compose run cartography --neo4j-uri=bolt://neo4j:7687 $(CARTOGRAPHY_AUTH_ARGS) --selected-modules=create-indexes,kubernetes,analysis --k8s-kubeconfig=/etc/cartography/kube.config

.PHONY: sync_crowdstrike
sync_crowdstrike:
	docker compose run cartography --neo4j-uri=bolt://neo4j:7687 $(CARTOGRAPHY_AUTH_ARGS) --selected-modules=create-indexes,crowdstrike,analysis --crowdstrike-client-id-env-var=CARTOGRAPHY_CROWDSTRIKE_CLIENT_ID --crowdstrike-client-secret-env-var=CARTOGRAPHY_CROWDSTRIKE_CLIENT_SECRET

.PHONY: sync_github
sync_github:
	docker compose run cartography --neo4j-uri=bolt://neo4j:7687 $(CARTOGRAPHY_AUTH_ARGS) --selected-modules=create-indexes,github,analysis --github-config-env-var=CARTOGRAPHY_GITHUB_CONFIG

.PHONY: sync_cve
sync_cve:
	docker compose run cartography --neo4j-uri=bolt://neo4j:7687 $(CARTOGRAPHY_AUTH_ARGS) --selected-modules=create-indexes,cve,analysis --cve-enabled

.PHONY: sync_cve_metadata
sync_cve_metadata:
	docker compose run cartography --neo4j-uri=bolt://neo4j:7687 $(CARTOGRAPHY_AUTH_ARGS) --selected-modules=create-indexes,cve_metadata,analysis --cve-metadata-nist-api-key-env-var=CARTOGRAPHY_NIST_NVD_TOKEN

.PHONY: walkthroughs
walkthroughs:
	@# Re-record the splash-carousel GIFs into images/. Needs a Chrome with
	@# --remote-debugging-port reachable at CDP_HOST, its window visible on an
	@# awake display, and the dev stack up. Pass CLIPS to record a subset.
	@# See docs/walkthrough-recording-steps.md.
	CDP_HOST=$(or $(CDP_HOST),127.0.0.1:9222) \
	SEIZU_URL=$(or $(SEIZU_URL),http://localhost:3000) \
	node scripts/walkthroughs/record-all.mjs $(CLIPS)
