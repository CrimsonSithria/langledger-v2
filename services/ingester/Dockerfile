# syntax=docker/dockerfile:1.7

# ---------- Stage 1: builder ----------
FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build

# Build deps (psycopg/asyncpg are pure-python or ship wheels, but keep gcc for safety)
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*

# Copy project metadata + source needed for install
COPY pyproject.toml README.md ./
COPY services/ingester ./services/ingester

# Install the project (and its runtime deps) into the system site-packages
RUN pip install --no-cache-dir .

# ---------- Stage 2: runtime ----------
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# curl is needed for the HEALTHCHECK
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -r langledger \
    && useradd -r -g langledger -d /app -s /usr/sbin/nologin langledger

WORKDIR /app

# Copy installed Python packages + console scripts from the builder
COPY --from=builder /usr/local/lib/python3.12 /usr/local/lib/python3.12
COPY --from=builder /usr/local/bin /usr/local/bin

# Copy source so uvicorn can import services.ingester.app.main
COPY services/ingester ./services/ingester
COPY pyproject.toml ./

RUN chown -R langledger:langledger /app

USER langledger

EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
    CMD curl -f http://localhost:8000/health || exit 1

CMD ["uvicorn", "services.ingester.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
