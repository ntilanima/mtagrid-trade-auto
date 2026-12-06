# MtaaGrid Auto — Deployment Guide (Ubuntu VPS)

Target: a single Ubuntu 22.04/24.04 VPS running Docker Compose behind an nginx
reverse proxy with TLS, PostgreSQL, and the application on the loopback
interface only.

> **Safety:** this deployment stays in `TRADING_MODE=paper` with live trading
> disabled. Deploying does not authorise trading, and a connected broker account
> is never permission to trade.

---

## 1. Prerequisites

* Ubuntu 22.04+, a non-root sudo user, SSH key authentication.
* Docker Engine 24+ and the Compose plugin.
* A DNS A/AAAA record (e.g. `mtaagrid.example.com`) pointing at the host.
* A TLS certificate (certbot/Let's Encrypt is assumed below).
* 2 vCPU / 2 GB RAM / 20 GB SSD minimum for paper + backtests.

---

## 2. Host preparation

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y ufw fail2ban nginx certbot python3-certbot-nginx git curl

# Firewall: SSH + HTTP(S) only. Do NOT expose 8000 or 5432.
sudo ufw allow OpenSSH
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw --force enable
sudo ufw status verbose
```

Install Docker from Docker's repository (not the distro package), then verify:

```bash
docker --version && docker compose version
sudo usermod -aG docker "$USER"   # log out and back in
```

---

## 3. Get the code and configure the environment

```bash
sudo mkdir -p /opt/mtaagrid && sudo chown "$USER":"$USER" /opt/mtaagrid
cd /opt/mtaagrid
git clone <repository-url> .        # or rsync the working tree

cp .env.example .env.production
chmod 600 .env.production
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # API key
```

Edit `.env.production` — the minimum for a production start:

```ini
APP_ENV=production
LOG_JSON=true
LOG_LEVEL=INFO

# Security (the app refuses to start without these)
API_AUTH_ENABLED=true
API_KEY=<the 48-byte key you generated>
ALLOWED_HOSTS=mtaagrid.example.com,127.0.0.1
CORS_ALLOWED_ORIGINS=https://mtaagrid.example.com
RATE_LIMIT_ENABLED=true
SECURITY_HEADERS_ENABLED=true
TRUST_FORWARDED_HEADERS=true          # only behind the nginx below

# Database (compose injects the real URL from POSTGRES_*)
POSTGRES_PASSWORD=<long random password>

# Safety invariants — never change these
TRADING_MODE=paper
LIVE_TRADING_ENABLED=false
EXECUTION_ENABLED=false
EXECUTION_LAYER_ENABLED=false
MT5_SIMULATED=true
CTRADER_EXECUTION_ENABLED=false
CTRADER_EXECUTION_SIMULATED=true
HYBRID_DUAL_EXECUTION=false
MARKET_DATA_PROVIDER=synthetic        # or ctrader, read-only

# Optional monitoring
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
```

`EXECUTION_LAYER_ENABLED=false` is the recommended production posture for this
build: nothing is connected, so nothing can be sent. Turning it on is a separate
decision, documented in `docs/EXECUTION.md`. Both brokers then work in demo and
live; a **live** order additionally needs the full AM-1 conjunction, that
account's recorded authorisation, and (for MT5) `MT5_BRIDGE_ALLOW_LIVE=true` on
the Windows host.

---

## 4. Build and start

The image is built in two stages: a `node:22-alpine` stage runs `npm ci` and
`npm run build` for the React console, then the Python stage copies the bundle to
`/app/frontend/dist`, where FastAPI serves it at `/app`. Nothing else is needed.

```bash
docker compose -f docker-compose.prod.yml build
docker compose -f docker-compose.prod.yml up -d
docker compose -f docker-compose.prod.yml ps

curl -fsS http://127.0.0.1:8000/livez
curl -fsS http://127.0.0.1:8000/ready | python3 -m json.tool
```

The container runs `alembic upgrade head` before uvicorn, so the schema
(including `execution_control`) exists on first boot.

---

## 5. Reverse proxy and TLS

```bash
sudo cp deploy/nginx.conf /etc/nginx/sites-available/mtaagrid
sudo sed -i 's/mtaagrid.example.com/your.domain/g' /etc/nginx/sites-available/mtaagrid
sudo ln -s /etc/nginx/sites-available/mtaagrid /etc/nginx/sites-enabled/
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d your.domain --redirect
```

Verify from outside:

* `https://your.domain/` redirects to the React operator console (static shell);
* `https://your.domain/app/` serves it directly; `/dashboard` keeps the legacy page;
* `https://your.domain/api/status` returns `401` until the key is supplied;
* paste the API key into the console prompt and the safety strip fills in.

### Console without Docker (bare uvicorn)

```bash
cd /opt/mtaagrid/frontend && npm ci && npm run build   # needs Node 20+
cd /opt/mtaagrid && .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

A missing build is not fatal: `/app` then returns a page telling you to build it.

---

## 6. Service supervision

Docker's `restart: unless-stopped` supervises the containers. Also enable Docker
at boot:

```bash
sudo systemctl enable --now docker
```

### 6a. Process-per-engine (M7)

By default one API process supervises every engine with a thread each. For
isolation, set `ENGINE_RUNNER=process`: every engine becomes its own child process
(`python -m app.engines.runner --engine <id>`), so a hard crash takes one account
rather than the API. `docker-compose.prod.yml` sets this for you.

The child refuses to run unless `desired_state` is `RUNNING`, claims the durable
owner itself, reconciles the book on start and exits when the operator stops it.
`POST /api/engines/{id}/reconcile` answers `409 ENGINE_PROCESS_MODE` in this mode,
because the worker is not in the API process.

### 6b. Preflight before start

`python scripts/preflight.py` prints the readiness report and exits non-zero when a
check failed — wire it into `ExecStartPre` or the container entrypoint (both shipped
examples already do). `--strict` also fails on warnings.

```bash
cd /opt/mtaagrid && .venv/bin/python scripts/preflight.py   # 0 ready · 1 blocked · 2 strict warning
```

### 6c. Operator drills (no broker required)

```bash
.venv/bin/python scripts/drill_recovery.py        # restarts cannot re-arm trading
.venv/bin/python scripts/verify_authorisation.py  # live is refused in every layer
.venv/bin/python scripts/soak_demo.py --engines 4 --seconds 30
POSTGRES_VERIFY_URL=... .venv/bin/python scripts/verify_postgres.py
```

Run the first two after every upgrade and keep the output with the release notes.

If you prefer systemd over Compose restart policies, wrap it:

```ini
# /etc/systemd/system/mtaagrid.service
[Unit]
Description=MtaaGrid Auto
Requires=docker.service
After=docker.service network-online.target
[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=/opt/mtaagrid
ExecStart=/usr/bin/docker compose -f docker-compose.prod.yml up -d
ExecStop=/usr/bin/docker compose -f docker-compose.prod.yml down
[Install]
WantedBy=multi-user.target
```

---

## 7. Backups, restores and log rotation

```bash
# Nightly at 02:15 UTC
(crontab -l 2>/dev/null; echo '15 2 * * * cd /opt/mtaagrid && BACKUP_DIR=/opt/mtaagrid/backups ./scripts/backup_db.sh >> /opt/mtaagrid/backups/backup.log 2>&1') | crontab -

# Prove a restore monthly on a scratch host
./scripts/restore_db.sh --verify backups/<file>.sql.gz
```

Docker log rotation is configured in `docker-compose.prod.yml`
(`max-size=10m`, `max-file=5`). Application logs are JSON on stdout:
`docker compose -f docker-compose.prod.yml logs -f app`.

---

## 8. Upgrades and rollback

```bash
cd /opt/mtaagrid
git fetch --all && git checkout <tag-or-commit>
./scripts/backup_db.sh                      # backup BEFORE migrating
docker compose -f docker-compose.prod.yml build
docker compose -f docker-compose.prod.yml up -d
curl -fsS http://127.0.0.1:8000/ready
```

Rollback:

```bash
docker compose -f docker-compose.prod.yml down
git checkout <previous-commit>
# restore the database only if the previous release cannot read the new schema
./scripts/restore_db.sh --yes --force backups/<pre-upgrade>.sql.gz
docker compose -f docker-compose.prod.yml up -d --build
```

---

## 9. Scaling notes

* **Run exactly one uvicorn worker.** The execution engine, kill-switch cache and
  rate limiter are process state; multiple workers would each own an engine.
  Horizontal scaling requires: a Redis rate limiter, a leader-elected engine and
  a shared control store (the DB table already exists).
* PostgreSQL is the only supported production database; SQLite is refused when
  `APP_ENV=production`.
* Backtests are CPU-bound: keep `limit` modest on a 2 vCPU host, or run research
  on a separate instance against a read replica.

---

## 10. Pre-flight checklist

- [ ] `.env.production` is `600`, not committed, and contains no real broker credential
- [ ] `API_KEY` generated and stored in a password manager
- [ ] `ALLOWED_HOSTS` and `CORS_ALLOWED_ORIGINS` name the real domain
- [ ] `TRADING_MODE=paper`, `LIVE_TRADING_ENABLED=false`, `EXECUTION_ENABLED=false`
- [ ] `MT5_SIMULATED=true`, `CTRADER_EXECUTION_ENABLED=false`, `HYBRID_DUAL_EXECUTION=false`
- [ ] `/ready` returns 200 from the host, 401/404 from the internet for `/api`
- [ ] `/app/` renders the console and the safety strip shows `LIVE LOCKED`
- [ ] the console prompt accepts the API key and shows real account figures
- [ ] A backup exists and `restore_db.sh --verify` passes
- [ ] ufw allows only 22/80/443
- [ ] Containers restart after `sudo reboot`
