# Optional Self-Hosted Stack

Starts Ollama, n8n, and Dify in Docker so SecondBrain can use them locally.
SecondBrain itself runs on the host — these are external dependencies.

## Prerequisites

- Docker + Docker Compose v2
- ~8 GB RAM recommended (Dify stack is heavy)
- For GPU: NVIDIA GPU + `nvidia-container-toolkit`

## Quick start

```bash
# 1. Copy and edit the env template
cp deploy/.env.stack.example .env.stack
$EDITOR .env.stack          # set strong passwords + API keys

# 2. Start the stack
docker compose -f deploy/docker-compose.yml --env-file .env.stack up -d

# 3. Pull Ollama models (one-time, takes a few minutes)
docker compose -f deploy/docker-compose.yml --env-file .env.stack \
  --profile pull-models run --rm ollama_pull

# 4. Verify everything is healthy
python scripts/check_stack.py

# 5. Set SecondBrain env vars (add to your .env file)
cat >> .env <<'EOF'
SB_OLLAMA_HOST=http://localhost:11434
SB_OLLAMA_MODEL=qwen3.5:9b
SB_OLLAMA_EMBED_MODEL=nomic-embed-text

SB_N8N_ENABLED=true
SB_N8N_BASE_URL=http://localhost:5678
SB_N8N_API_KEY=<paste N8N_API_KEY from .env.stack>

SB_DIFY_ENABLED=true
SB_DIFY_BASE_URL=http://localhost/v1
SB_DIFY_API_KEY=<paste the app API key from the Dify web UI>
EOF

# 6. Test
sb n8n status
sb dify status
```

## Services and ports

| Service | Default port | Notes |
|---|---|---|
| Ollama | 11434 | Local LLM + embeddings daemon |
| n8n | 5678 | Workflow automation UI + REST API |
| Dify (nginx) | 80 | Reverse proxy → API + web UI |
| Dify web UI | (via nginx) | Access at http://localhost |

## GPU support (Ollama)

Uncomment the `deploy:` block in `docker-compose.yml` under the `ollama` service.
Requires `nvidia-container-toolkit` installed on the host.

## Linux networking note

Dify containers cannot reach `localhost:11434` on the host.
Set `DIFY_OLLAMA_BASE_URL` to the Docker bridge IP instead:

```bash
# Find your bridge IP
ip route show default | awk '/default/ {print $3}'
# Usually 172.17.0.1 or 172.18.0.1

# In .env.stack:
DIFY_OLLAMA_BASE_URL=http://172.17.0.1:11434
```

On Mac/Windows, `host.docker.internal` works (already the default).

## Stopping

```bash
docker compose -f deploy/docker-compose.yml down       # stop, keep data
docker compose -f deploy/docker-compose.yml down -v    # stop + wipe all volumes
```

## Make targets

```bash
make stack-up            # start the stack
make stack-down          # stop the stack
make stack-pull-models   # pull default Ollama models
make check-stack         # verify all services are reachable
make test-integrations   # run adapter unit tests (no live services needed)
```

## Architecture

See `docs/integrations_architecture.md` for the full design, trust boundaries,
and the MCP migration path (the preferred long-term shape for n8n integration).
