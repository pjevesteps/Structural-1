# StructFlow Production Deployment, Security & Operations Guide

> For Railway cloud and tablet deployment setup, see [DEPLOYMENT.md](../DEPLOYMENT.md) (live Private Beta URL: `https://structural-1-production.up.railway.app`).

This guide covers deploying **StructFlow** securely for an engineering office or controlled team environment (HTTPS, RBAC, secrets management, persistent storage backups, audit integrity monitoring, and release verification).

---

## 1. Required Environment Variables

Set these in your host/container secrets manager (never commit `.env` files with real credentials):

| Variable | Example | Purpose |
|---|---|---|
| `AUTH_ENABLED` | `true` | Enforce signed HttpOnly session cookies on all `/api/*` endpoints |
| `AUTH_SECRET` | `$(openssl rand -hex 32)` | Persistent HMAC-SHA256 signing secret (required so sessions survive restarts) |
| `BETA_USERS` | `engr_juan:StrongPass1!,viewer_ana:StrongPass2!` | Comma-separated `username:password` credentials |
| `AUTH_ROLES` | `engr_juan:engineer,viewer_ana:viewer,lead:admin` | Role-Based Access Control (`viewer` \| `engineer` \| `admin`). Only `engineer`/`admin` may approve designs |
| `CORS_ORIGINS` | `https://aseo.yourfirm.ph` | Explicit allowed origin(s) (never `*` with credentials in production) |
| `STRUCTURAL_AI_DATA_DIR` | `/var/lib/aseo/data` | Persistent mounted volume for projects, backups, imports, and audit logs |
| `GIT_COMMIT` | `0458138` | Optional explicit commit SHA stamped on V&V Certificates when `.git` is absent in containers |

---

## 2. HTTPS Reverse Proxy (Recommended)

Terminate TLS at Nginx, Caddy, or Railway/Cloudflare ingress and forward `X-Forwarded-Proto: https` so StructFlow automatically sets the `Secure` attribute on session cookies (`sao_session`):

```nginx
server {
    listen 443 ssl http2;
    server_name aseo.yourfirm.ph;

    client_max_body_size 55M; # matches StructFlow 50 MB PDF/CAD upload cap

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
    }
}
```

---

## 3. Data Persistence, Backups & Disaster Recovery

StructFlow persists projects atomically (`temp file → flush → fsync → os.replace`) with 3 rolling per-project backups under `<DATA_DIR>/backups/<project_id>/` and automatic recovery if a primary JSON is corrupted.

### Automated Backup & Restore Drill Script
Run the built-in operational drill script (archives `<DATA_DIR>`, verifies the tamper-evident `audit_log.jsonl` SHA-256 hash chain, validates every restored `ProjectState` JSON in an isolated temp folder, and checks the `VERIFIED_RELEASE` gate):

```bash
python scripts/backup_and_verify.py --out-dir /var/backups/aseo
```

### Recommended Daily Off-Host Backup Drill
1. Snapshot `<STRUCTURAL_AI_DATA_DIR>` nightly (encrypted `tar.gz` or volume snapshot to S3/GCS/B2).
2. Retain at least 30 daily + 12 monthly archives.
3. Quarterly restore test: extract into a staging volume, boot StructFlow, and verify:
   - `GET /api/health` returns `200 OK`
   - `GET /api/verification/audit-integrity` returns `{"valid": true}` (confirms the tamper-evident `audit_log.jsonl` SHA-256 hash chain is intact)
   - `POST /api/verification/run` returns `"release_gate": "VERIFIED_RELEASE"` (`15/15`)

---

## 4. Pre-Release & Branch Protection Checklist

Before promoting any build to production:
1. Enable **GitHub Branch Protection** on `main` requiring all 3 CI jobs to pass:
   - `Backend V&V Gate & Full Pytest Suite`
   - `Frontend Vite Production Build`
   - `Playwright Browser E2E Suite`
2. Run `POST /api/verification/run` after deployment and archive the commit-stamped **Software V&V Certificate PDF** (`GET /api/verification/report/pdf`).
3. Verify `GET /api/verification/audit-integrity` returns `"valid": true` in monitoring alerts.
