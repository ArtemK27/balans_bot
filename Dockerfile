# Multi-stage Dockerfile for balans_bot v2
# Stage 1: Build Preact + TypeScript + Vite Mini App (runs in GitHub Actions, never on VPS)
# Stage 2: Build Python 3.13 virtualenv
# Stage 3: Minimal Python 3.13-slim runtime (~80-95 MB RAM, 0 MB Node.js on VPS)

FROM node:22-alpine AS frontend-builder

WORKDIR /frontend

COPY frontend/package.json frontend/package-lock.json* ./
RUN if [ -f package-lock.json ]; then npm ci; else npm install; fi

COPY frontend ./
RUN npm run build


FROM python:3.13-slim AS backend-builder

ENV PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY pyproject.toml ./
COPY backend ./backend
COPY migrations ./migrations

RUN pip install --upgrade pip && pip install .


FROM python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    DB_PATH="/app/data/balans.db" \
    BACKUP_DIR="/app/data/backups" \
    MIGRATIONS_DIR="/app/migrations" \
    FRONTEND_DIST_DIR="/app/frontend/dist" \
    HOST="0.0.0.0" \
    PORT="8000"

WORKDIR /app

COPY --from=backend-builder /opt/venv /opt/venv
COPY backend ./backend
COPY migrations ./migrations
COPY --from=frontend-builder /frontend/dist ./frontend/dist

RUN mkdir -p /app/data/backups

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"

CMD ["uvicorn", "--factory", "backend.main:get_asgi_app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
