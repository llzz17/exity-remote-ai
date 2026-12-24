# syntax=docker/dockerfile:1
#
# EXITY REMOTE AI relay image: builds the mobile PWA and serves it from the
# relay itself. Build context is the REPOSITORY ROOT:
#
#   docker build -f deploy/relay.Dockerfile -t exity-relay:1.0.0 .
#
# or via compose (see deploy/docker-compose.yml).

# --------------------------------------------------------------- mobile (PWA)
FROM node:22-alpine AS mobile-build
WORKDIR /build

# package*.json copies package.json and, when present, package-lock.json.
COPY apps/mobile/package*.json ./
RUN if [ -f package-lock.json ]; then \
        npm ci --no-audit --no-fund; \
    else \
        npm install --no-audit --no-fund; \
    fi

COPY apps/mobile/ ./
RUN npm run build

# --------------------------------------------------------------- relay runtime
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Install only the relay package and its runtime dependencies.
COPY apps/relay/pyproject.toml /app/apps/relay/pyproject.toml
COPY apps/relay/exity_relay /app/apps/relay/exity_relay
RUN pip install --no-cache-dir /app/apps/relay

# Built PWA (Vite dist) served by the relay at /.
COPY --from=mobile-build /build/dist /app/static

ENV EXITY_RELAY_STATIC_DIR=/app/static \
    EXITY_RELAY_DATA_DIR=/data \
    EXITY_RELAY_HOST=0.0.0.0 \
    EXITY_RELAY_PORT=8787 \
    EXITY_RELAY_LOG_LEVEL=INFO

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin relay \
    && mkdir -p /data \
    && chown -R relay:relay /data

# SQLite database lives in the relay_data volume mounted here.
VOLUME ["/data"]
EXPOSE 8787
USER relay

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8787/api/health', timeout=3).status == 200 else 1)"]

CMD ["python", "-m", "exity_relay"]
