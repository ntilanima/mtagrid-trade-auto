# Deployment — Contabo VPS (MtaaGrid Auto)

**Status: not deployed.** The host has not been measured yet, so this is the
procedure, not a record. §4 says what must be filled in before it becomes one.

The host also runs the **MtaaGrid production stack** (project `mtaagrid`, ports
3000/3001/3002). It has priority over this deployment in every conflict.

---

## 1. Measure before touching anything

```bash
bash scripts/audit_host.sh            # human-readable
bash scripts/audit_host.sh --json     # machine-readable, no writes anywhere
bash scripts/audit_host.sh --priority # the rules for this host
```

The script installs nothing, starts nothing, creates no directory, restarts no
service and writes nothing outside `/tmp`. `tests/test_deployment_isolation.py`
asserts that it cannot: any line that could change the host fails the suite.

**Deploy only if** `memory_available − 20 % ≥ ~2 GiB` and a free port is
reported. If those numbers are not there, paper trading stays on the laptop and
the host gets resized first.

Worked example from the development machine (2026-12-04), for calibration only:

```
os: Ubuntu 25.10 · cpus: 4 · memory: 14.8 GiB total, 5.0 GiB available
disk /: 267G total, 154G free · docker 29.1.3 · compose 2.40.3
containers: uno-db-1, uno-redis-1, kita-*, mtaagrid-verify-db (exited)
suggested free port: 8010
```

---

## 2. Directory

```
/opt/forex-autobot/      owner: the deploy user, mode 0750
├── app/  migrations/  scripts/  deploy/  frontend/
├── docker-compose.prod.yml
├── .env.production      (0600, from .env.production.example)
├── backups/             (0700, backed up off-host)
└── logs/
```

`/opt/mtaagrid` is never read, written or referenced by this deployment.

---

## 3. First deployment

```bash
# 1) code, as its own checkout — never inside /opt/mtaagrid
sudo git clone git@github.com:ntilanima/mtagrid-trade-auto.git /opt/forex-autobot
cd /opt/forex-autobot

# 2) secrets (nothing here is committed)
cp .env.production.example .env.production && chmod 600 .env.production
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'   # API_KEY
python3 -m app.credentials.cipher --generate                    # CREDENTIAL_ENCRYPTION_KEY
# edit POSTGRES_PASSWORD (and the DATABASE_URL copy of it)

# 3) prove the host can take it, before starting anything
bash scripts/audit_host.sh

# 4) build and start ONLY this project
docker compose -f docker-compose.prod.yml --project-name forex-autobot up -d --build
docker compose -f docker-compose.prod.yml ps
docker compose -f docker-compose.prod.yml logs --tail 60 app

# 5) prove the MtaaGrid stack is untouched
docker compose ls
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:3002/health || true
```

The container runs `alembic upgrade head && python scripts/preflight.py` before
uvicorn, so a database that is not migrated, or authentication that is disabled
in production, stops the start instead of serving.

---

## 4. Record the deployment here (fill in on the day)

| Item | Value |
|---|---|
| Date / operator | |
| `scripts/audit_host.sh` JSON | attached |
| Available RAM after deployment | |
| Port bound | |
| MtaaGrid containers before / after | same? |
| `preflight` summary | ok / warn / fail |
| `/ready` reachable through nginx | yes / no |

---

## 5. TLS and reverse proxy

```bash
sudo cp deploy/nginx/auto.mtaagrid.com.conf /etc/nginx/sites-available/auto.mtaagrid.com
sudo ln -s /etc/nginx/sites-available/auto.mtaagrid.com /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d auto.mtaagrid.com
```

The site file defines `limit_req_zone` usage; if `/etc/nginx/nginx.conf` does not
already define the `forex_api` zone, add the line it documents at the top of the
file. **Do not edit the MtaaGrid site config.**

Exposure rules: the API listens on `127.0.0.1:8010` only; Postgres publishes no
port; there is no worker listener; `/docs` returns 404 in production.

---

## 6. Verification after a deploy

```bash
curl -fsS https://auto.mtaagrid.com/livez
curl -fsS -H "X-API-Key: $API_KEY" https://auto.mtaagrid.com/ready
curl -fsS -H "X-API-Key: $API_KEY" https://auto.mtaagrid.com/api/deployment/readiness
curl -fsS -o /dev/null -w '%{http_code}\n' https://auto.mtaagrid.com/api/mt5/orders   # expect 403
```

Then, from the repository: `python scripts/verify_authorisation.py` (9/9) — the
same nine refusals must hold on the server as on the laptop.

---

## 7. Restart, rollback, and the one rule

```bash
# restart only this project
docker compose -f docker-compose.prod.yml restart app

# roll back to a previous commit
git checkout <sha> && docker compose -f docker-compose.prod.yml up -d --build

# roll back a migration
docker compose -f docker-compose.prod.yml exec app alembic downgrade -1
```

**Never**, on this host: `docker system prune`, `docker volume prune`,
`docker network prune`, `docker compose down` outside `forex-autobot`, or a
blanket `systemctl restart`. Each of those can take MtaaGrid down, and none of
them is ever required to deploy this project.

---

## 8. Backups

```bash
BACKUP_DIR=/opt/forex-autobot/backups DATABASE_URL=postgresql://forex:...@127.0.0.1:5432/forex \
  bash scripts/backup_db.sh
bash scripts/restore_db.sh --verify /opt/forex-autobot/backups/<file>.sql.gz
```

Backups live under this project's directory, never in MtaaGrid's. Restore is
rehearsed before the deployment is considered finished — an untested backup is a
hope, not a backup.
