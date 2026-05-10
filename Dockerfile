# syntax=docker/dockerfile:1.7
#
# SecondBrain — substrate runtime image.
#
# Multi-stage build:
#   builder  — compiles wheels and installs the package + reranker extra.
#   runtime  — slim image with only the venv, source, and a non-root user.
#
# The image binds `sb serve` to 0.0.0.0:8765. Persistent data lives under
# /data/state and /data/vault (volume mount points, declared at the bottom).

# ───────────────────────────── builder stage ─────────────────────────────
FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

# Build deps for sentence-transformers, chromadb, lxml, numpy wheels, etc.
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        gcc \
        g++ \
        git \
        libgomp1 \
        libxml2-dev \
        libxslt1-dev \
        libffi-dev \
        libssl-dev \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Create the venv we'll ship to the runtime stage.
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"
RUN pip install --upgrade "setuptools>=77" wheel pip

# Install torch from the CPU-only wheel index BEFORE the editable install so
# the resolver doesn't pull the default GPU build (which drags in CUDA, cuDNN,
# Triton, NCCL — ~3 GB of unused weight). sentence-transformers + the rest of
# the stack pick up the already-satisfied torch. The CPU torch wheel pulls
# transitive deps that pin setuptools < 77, so we re-upgrade afterwards (the
# editable install of pyproject.toml requires SPDX-style `license = "MIT"`,
# which is a setuptools >= 77 feature).
RUN pip install --index-url https://download.pytorch.org/whl/cpu \
        torch torchvision torchaudio \
    && pip install --upgrade "setuptools>=77"

# Bring in the package source. .dockerignore strips state/, vault/, tests/, .git/, etc.
WORKDIR /app
COPY . /app

# Editable install with the reranker extra (sentence-transformers crossencoders).
# --no-build-isolation reuses the venv's pinned setuptools; matches the Makefile.
RUN pip install --no-build-isolation -e ".[reranker]"

# ───────────────────────────── runtime stage ─────────────────────────────
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH="/opt/venv/bin:${PATH}" \
    SB_STATE_DIR=/data/state \
    SB_VAULT_DIR=/data/vault \
    HF_HOME=/data/state/hf_cache \
    SENTENCE_TRANSFORMERS_HOME=/data/state/hf_cache \
    XDG_CACHE_HOME=/data/state/cache

# Runtime-only system deps: libgomp for sentence-transformers, libxml2/libxslt
# for parsed-document extras, curl for the healthcheck.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libgomp1 \
        libxml2 \
        libxslt1.1 \
        curl \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Non-root user for security. UID/GID 1000 is the conventional first user.
RUN groupadd --system --gid 1000 sb \
    && useradd  --system --uid 1000 --gid sb --create-home --home-dir /home/sb sb

# Copy the prebuilt venv and the source tree from the builder stage.
COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /app /app

# Persistent mount points. Pre-create with proper ownership so volumes work
# even when the host bind-mount starts empty.
RUN mkdir -p /data/state /data/vault /data/state/hf_cache /data/state/cache \
    && chown -R sb:sb /data /app

WORKDIR /app
USER sb

EXPOSE 8765

# `sb serve` hardcodes host=127.0.0.1; for container access we boot the same
# FastAPI app via uvicorn at 0.0.0.0. ensure_local_auth_token honours
# SB_SERVE_TOKEN so the bearer token from compose flows through unchanged.
CMD ["sh", "-c", "python -c 'from brain.serve import create_serve_app, ensure_local_auth_token; import uvicorn; t,_=ensure_local_auth_token(); print(\"[sb] serve token loaded\"); uvicorn.run(create_serve_app(auth_token=t), host=\"0.0.0.0\", port=8765, log_level=\"info\")'"]

VOLUME ["/data/state", "/data/vault"]
