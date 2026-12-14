# MtaaGrid Auto — application image.
#
# Stage 1 builds the React operator console with a pinned Node toolchain.
# Stage 2 is the runtime: a slim Python base, a non-root user, locked Python
# dependencies, and a readiness probe against /ready.
#
# No secret is baked into any layer: every credential arrives at runtime.

# --- operator console ------------------------------------------------------
FROM node:22-alpine AS console
WORKDIR /console
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# --- runtime ---------------------------------------------------------------
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    APP_ENV=production

WORKDIR /app

RUN useradd --create-home --shell /usr/sbin/nologin appuser

COPY requirements.lock requirements.txt ./
RUN pip install --no-cache-dir -r requirements.lock

COPY app ./app
COPY dashboard ./dashboard
COPY migrations ./migrations
COPY alembic.ini ./
COPY scripts ./scripts
COPY --from=console /console/dist ./frontend/dist

RUN chmod +x scripts/*.sh 2>/dev/null || true \
    && mkdir -p /app/var \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=4).status == 200 else 1)"

# --proxy-headers + the forwarded-allow-ips default keep the client IP honest
# behind the reverse proxy described in docs/DEPLOYMENT_GUIDE.md.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips 127.0.0.1"]
