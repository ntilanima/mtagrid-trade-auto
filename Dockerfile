# MtaaGrid Auto — application image.
#
# Deliberate choices:
#  * a slim, pinned Python base and a non-root user (no shell login);
#  * dependencies installed from requirements.lock for a reproducible build;
#  * a readiness probe against /ready, which fails when the database is
#    unreachable or the kill-switch state cannot be read;
#  * no secrets baked in: every credential arrives through the environment.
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

RUN chmod +x scripts/*.sh 2>/dev/null || true \
    && mkdir -p /app/var \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=4).status == 200 else 1)"

# --proxy-headers + the forwarded-allow-ips default keep the client IP honest
# behind the reverse proxy described in docs/DEPLOYMENT_GUIDE.md.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"]
