# Dr. Net Analytics Backend API (`dr-net-be`)

First-party anonymous analytics ingestion and reporting API for the **Dr. Net** Android app, built with **Python + FastAPI + SQLAlchemy 2.0** and designed to run at **`https://drnet.dnskube.com`**.

## Features
- **Batched Ingestion (`POST /v1/events`)**: Accepts up to 50 interaction events per request (`202 Accepted`), matching `AnalyticsService` in `dr-net-app`.
- **Idempotent Deduplication**: Deduplicates on `event_id` (`ON CONFLICT DO NOTHING`) so retried batches from unstable mobile networks never create duplicate rows.
- **Privacy Guardrails**: Automatically strips sensitive keys (SSIDs, BSSIDs, IPs, Cell/Tower IDs, SIM/device identifiers) if ever sent, and never logs client IPs into the analytics table.
- **Hardened Ingestion**: Built-in sliding-window rate limiter (per IP & per `install_id`), 64 KB payload limit (`413`), strict UUID/schema validation, and optional `X-Ingest-Key`.
- **SQLite (WAL) or PostgreSQL**: Zero-config SQLite WAL mode by default; switch to PostgreSQL anytime by setting `DATABASE_URL`.
- **Admin Reporting API (`/v1/stats/*`)**: Protected by `X-Admin-Key` for overview metrics, DAU/session time series, language & version breakdown, Auto Test issue trends, and Speedtest averages.

---

## Endpoints

| Method | Path | Auth Header | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/health` | None | Health check (`{"status": "ok", "database": "ok"}`) |
| `POST` | `/v1/events` | `X-Ingest-Key` *(optional)* | Ingest a batch of Dr. Net interaction events (`202 Accepted`) |
| `POST` | `/v1/heartbeat` | `X-Ingest-Key` *(optional)* | Ingest a periodic background healthcheck heartbeat (`202 Accepted`) |
| `GET` | `/v1/stats/overview?days=30` | `X-Admin-Key` | Totals, unique installs/sessions, tabs, languages, versions, issue codes & speedtest averages |
| `GET` | `/v1/stats/daily?days=30` | `X-Admin-Key` | Daily active installs, sessions, and event counts |
| `GET` | `/v1/stats/events?limit=50` | `X-Admin-Key` | Inspect recent stored events (filterable by `event_name` / `install_id` / `source_ip`) |
| `GET` | `/v1/stats/heartbeats?limit=50` | `X-Admin-Key` | Inspect recent stored background heartbeats (filterable by `install_id` / `source_ip`) |
| `GET` | `/v1/stats/heartbeats/summary?days=30` | `X-Admin-Key` | Aggregated heartbeat totals, active installs (24h & window), connection types, versions & languages |

Interactive OpenAPI docs are available at `/docs`.

---

## Quick Start (Local Development)

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload --port 8000
```

Run tests:
```bash
pytest -v
```

---

## Docker Deployment (`https://drnet.dnskube.com`)

### 1. Start with SQLite (simplest)
```bash
cp .env.example .env
# Edit .env and set a strong DRNET_ADMIN_KEY (and optional DRNET_INGEST_KEY)
docker compose up -d --build
```

### 2. Start with PostgreSQL
Update `DATABASE_URL=postgresql+psycopg://drnet:<password>@postgres:5432/drnet` in `.env`, then:
```bash
docker compose --profile postgres up -d --build
```

### 3. Example Nginx Reverse Proxy (`drnet.dnskube.com`)
```nginx
server {
    listen 443 ssl http2;
    server_name drnet.dnskube.com;

    # TLS certificates (e.g., Let's Encrypt / Certbot)
    ssl_certificate /etc/letsencrypt/live/drnet.dnskube.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/drnet.dnskube.com/privkey.pem;

    client_max_body_size 64k;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

---

## Example `curl` Requests

### Ingest a Batch
```bash
curl -X POST https://drnet.dnskube.com/v1/events \
  -H "Content-Type: application/json" \
  -H "X-App-Version: 1.0.15+16" \
  -d '{
    "install_id": "550e8400-e29b-41d4-a716-446655440000",
    "session_id": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
    "app_version": "1.0.15+16",
    "platform": "android",
    "os_version": "14",
    "language": "en",
    "sent_at": "2026-12-13T00:05:12Z",
    "events": [
      {
        "event_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
        "name": "auto_test_completed",
        "timestamp": "2026-12-13T00:04:58Z",
        "screen": "auto_test",
        "properties": {
          "connection_type": "wifi",
          "has_ip": true,
          "issues_count": 1,
          "issue_codes": ["isp_dns_degraded"],
          "duration_ms": 14200
        }
      }
    ]
  }'
```

### Query Overview Stats
```bash
curl -H "X-Admin-Key: <your-admin-key>" \
  "https://drnet.dnskube.com/v1/stats/overview?days=30"
```
