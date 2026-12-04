# syntax=docker/dockerfile:1

# ---------------------------------------------------------------------------
# Stage 1 — build the React bundle.
# Kept separate so Node and the ~300 MB of node_modules never reach the runtime
# image; only the compiled dist/ directory is carried forward.
# ---------------------------------------------------------------------------
FROM node:20-alpine AS frontend

WORKDIR /build/frontend

# Dependencies are copied and installed before the source so that editing a
# component does not invalidate the npm layer.
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund

COPY frontend/ ./
RUN npm run build


# ---------------------------------------------------------------------------
# Stage 2 — the runtime image: Django, gunicorn and the built bundle.
# ---------------------------------------------------------------------------
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DJANGO_DEBUG=False

WORKDIR /app

COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY backend/ ./backend/
# WhiteNoise serves this at the site root, so the SPA and the API share one
# origin and the deployment needs no CORS configuration.
COPY --from=frontend /build/frontend/dist ./frontend/dist

# Run as an unprivileged user.
RUN useradd --create-home --uid 10001 app \
    && mkdir -p /app/backend/staticfiles \
    && chown -R app:app /app
USER app

EXPOSE 8000

# One worker with several threads rather than several workers: the in-process
# cache for geocoding, routes and forecasts is then shared across all requests
# instead of being duplicated per worker, which matters a great deal on a
# 512 MB free tier. The work is entirely I/O bound on third-party APIs, so
# threads are the right concurrency model here.
CMD gunicorn config.wsgi:application \
    --chdir backend \
    --bind "0.0.0.0:${PORT:-8000}" \
    --workers 1 \
    --threads 8 \
    --timeout 120 \
    --access-logfile - \
    --error-logfile -
