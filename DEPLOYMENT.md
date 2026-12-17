# Cloud & Tablet Deployment Guide (Railway)

> For production RBAC, security headers, and backup/audit operations, see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

This repository packages **StructFlow** as a single-container full-stack service (FastAPI backend + compiled React/Vite frontend) designed for 24/7 cloud and tablet access on [Railway](https://railway.app/) (live Private Beta instance: `https://structural-1-production.up.railway.app`).

## 1. Deploy on Railway

1. Create a **New Project** in Railway and choose **Deploy from GitHub repo** pointing to this repository.
2. Railway automatically detects [`railway.json`](railway.json) and builds the multi-stage [`Dockerfile`](Dockerfile):
   - **Stage 1 (`node:20-slim`)**: builds `frontend/dist` with `npm ci && npm run build`.
   - **Stage 2 (`python:3.11-slim`)**: installs `backend/requirements.txt`, copies `backend/` and `frontend/dist`, and serves both API and SPA from a single `uvicorn` process.
3. Attach a **Persistent Volume**:
   - In your Railway service settings → **Volumes** → **Add Volume**.
   - Set **Mount Path** to `/app/data`.
   - **Runtime Ownership & Non-Root Privilege Drop**: At container startup, [`docker-entrypoint.sh`](docker-entrypoint.sh) ensures `${DATA_DIR:-/app/data}` exists and applies `chown -R appuser:appuser` when writable before dropping privileges via `exec gosu appuser "$@"`. As a result, `uvicorn` never stays running as `root` even when Railway mounts `/app/data` as `root` or `RAILWAY_RUN_UID=0` is set (and if the container is already booted as non-root `appuser`, it executes `uvicorn` directly).
4. Set **Environment Variables** in Railway → **Variables**:
   - `DATA_DIR=/app/data`
   - *(Optional)* `CORS_ORIGINS=https://structural-1-production.up.railway.app` (explicit origin without trailing slashes; never `*` with credentials in production).
   - **Phase 1 Beta Authentication & Per-User Isolation (Optional)**:
     - `AUTH_ENABLED=true` (omit or set `false` for open local development)
     - `AUTH_SECRET=<random-64-char-hex-secret>` (keeps signed `sao_session` cookies valid across container restarts)
     - `BETA_USERS=paul:scrypt$...,engr_juan:scrypt$...` (generate hashes with `python -m backend.app.auth hash-password`; plaintext passwords are rejected in production; each user's projects, imports, and exports are isolated under `/app/data/users/<username>/`)
     - `AUTH_ROLES=paul:admin,engr_juan:engineer` (explicit RBAC roles; unlisted users default to `viewer`)
     - `TRUSTED_PROXY_IPS=100.64.0.0/10` *(optional additional trusted reverse-proxy CIDRs for `X-Forwarded-For`/`X-Forwarded-Host`)*
     - `BOT_API_KEY=<random-api-key>` and optional `BOT_API_USER=paul` (allows `my-bots-room` or automation clients to authenticate via the `X-API-Key` header without a browser cookie)
5. Generate a public domain under **Settings → Networking → Generate Domain**.
6. Verify deployment health at:
   ```text
   https://<your-app>.up.railway.app/api/health
   ```
   Expected response:
   ```json
   {"status": "ok", "version": "1.2.0"}
   ```

## 2. Connect `my-bots-room` (Building AI Agent)

To let the **Building AI Agent** (`mode: "structural_office"`) in `my-bots-room` drive your 24/7 cloud instance instead of local port `8000`, set:

```bash
STRUCTURAL_OFFICE_URL=https://<your-app>.up.railway.app
```

in your `my-bots-room` environment before starting `server.py`.

## 3. Local Development (Unchanged)

- **Backend**: `uvicorn backend.app.main:app --reload --host 127.0.0.1 --port 8000`
- **Frontend**: `npm --prefix frontend run dev` (Vite proxies `/api` to `http://127.0.0.1:8000`)
- Local data continues to live in `./data/` when `DATA_DIR` is unset.
