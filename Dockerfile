# Wann (Jarvis Edition) — Relay Server Production Dockerfile
# Build from monorepo root (`wann-jarvis/`):
#   docker build -f relay-server/Dockerfile -t wann-jarvis-relay .
# Compatible out-of-the-box with Railway, Render, and Fly.io ($PORT injection).

FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000 \
    SQLITE_DB_PATH=/data/wann_relay.db

WORKDIR /workspace

# Create non-root runtime user and persistent SQLite volume directory
RUN groupadd --system wann && \
    useradd --system --gid wann --create-home wann && \
    mkdir -p /data && \
    chown -R wann:wann /data /workspace

COPY relay-server/requirements.txt /workspace/relay-server/requirements.txt
RUN pip install --upgrade pip && \
    pip install -r /workspace/relay-server/requirements.txt

# Copy shared JSON Protocol v1.0 contract + Relay Server application code
COPY --chown=wann:wann shared /workspace/shared
COPY --chown=wann:wann relay-server/app /workspace/relay-server/app

WORKDIR /workspace/relay-server
USER wann

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.environ.get('PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3)" || exit 1

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
