# Website Audit Backend

FastAPI backend for two website-analysis tools consumed by a separate Next.js frontend:

- `POST /api/v1/trust-check`
  Fast rule-based domain trust scoring with WHOIS/RDAP, SSL, DNS, Safe Browsing, VirusTotal, and basic content heuristics.
- `POST /api/v1/site-report`
  Asynchronous website analysis with a desktop Playwright screenshot, DOM extraction, Claude scoring, and HTML report rendering.

## Stack

- FastAPI
- SQLAlchemy async + PostgreSQL
- Celery + Redis
- Playwright (Chromium)
- Pydantic v2
- httpx
- Jinja2

## Project Layout

```text
app/
  api/
  core/
  models/
  services/
  tasks/
  templates/
tests/
Dockerfile
docker-compose.yml
requirements.txt
```

## Quick Start With Docker

1. Copy the env file:

```powershell
Copy-Item .env.example .env
```

2. Fill in the API keys you plan to use:

- `ANTHROPIC_API_KEY`
- `GOOGLE_SAFE_BROWSING_API_KEY`
- `VIRUSTOTAL_API_KEY`

3. Start everything:

```bash
docker compose up --build
```

4. Verify the service:

```bash
curl http://localhost:8000/health
```

## Local Non-Docker Setup

1. Create and activate a virtualenv.
2. Install dependencies:

```powershell
python -m pip install -r requirements.txt
python -m playwright install chromium
```

If you're on Windows with Python 3.14, these pinned versions are chosen to avoid local Rust/MSVC builds. If you still hit wheel issues, Python 3.13 is the safest fallback.

3. Start Redis and PostgreSQL locally.
4. Run the API:

```bash
uvicorn app.main:app --reload
```

5. Run the worker:

```powershell
celery -A app.core.celery_app.celery_app worker --pool=solo --loglevel=INFO
```

On Windows, use `--pool=solo`. Celery's default process pool is unreliable on Windows and often fails with `PermissionError [WinError 5]`.

## Environment Variables

Core:

- `DATABASE_URL`
- `REDIS_URL`
- `FRONTEND_ORIGIN`
- `BASE_URL`
- `LOG_LEVEL`

External APIs:

- `ANTHROPIC_API_KEY`
- `ANTHROPIC_MODEL`
- `GOOGLE_SAFE_BROWSING_API_KEY`
- `VIRUSTOTAL_API_KEY`

Behavior:

- `SITE_REPORT_CACHE_TTL_SECONDS`
- `TRUST_CHECK_CACHE_TTL_SECONDS`
- `SITE_REPORT_RATE_LIMIT`
- `TRUST_CHECK_RATE_LIMIT`
- `SITE_REPORT_NAVIGATION_TIMEOUT_MS`
- `SITE_REPORT_PENDING_TIMEOUT_SECONDS`
- `CELERY_TASK_ALWAYS_EAGER`
- `STORAGE_DIR`
- `ANTHROPIC_REQUEST_TIMEOUT_SECONDS`
- `ARTIFACT_STORAGE_BACKEND`
- `ARTIFACT_BUCKET_NAME`
- `ARTIFACT_BUCKET_ENDPOINT`
- `ARTIFACT_BUCKET_REGION`
- `ARTIFACT_ACCESS_KEY_ID`
- `ARTIFACT_SECRET_ACCESS_KEY`
- `ARTIFACT_BUCKET_ADDRESSING_STYLE`

See `.env.example` for defaults.

Railway note:

- You can paste Railway's PostgreSQL `DATABASE_URL` directly into this app's `DATABASE_URL`.
- The backend normalizes `postgres://` or `postgresql://` into the async SQLAlchemy form automatically.
- You can paste Railway's Redis `REDIS_URL` directly into this app's `REDIS_URL`.
- For a full Railway deployment, set `ARTIFACT_STORAGE_BACKEND=s3` and point the artifact variables to a Railway Bucket.
- Set `BASE_URL` to the public Railway URL of the API service, because report HTML and artifact links are generated from it.
- If `BASE_URL` is omitted on Railway, the app falls back to `RAILWAY_PUBLIC_DOMAIN`.

## Endpoints

### `GET /health`

```json
{ "status": "ok" }
```

### `POST /api/v1/trust-check`

Request:

```json
{ "domain": "example.com" }
```

Response shape:

```json
{
  "domain": "example.com",
  "trust_score": 84,
  "risk_level": "low",
  "factors": [
    {
      "name": "ssl",
      "score": 85,
      "weight": 20,
      "contribution": 17.0,
      "explanation": "The site presents a third-party issued TLS certificate."
    }
  ]
}
```

Example:

```bash
curl -X POST http://localhost:8000/api/v1/trust-check \
  -H "Content-Type: application/json" \
  -d '{"domain": "example.com"}'
```

### `POST /api/v1/site-report`

Request:

```json
{ "url": "https://example.com" }
```

Immediate response:

```json
{
  "job_id": "8a1f8f11-3c95-4953-8cf2-7f3b366e5c16",
  "status": "pending",
  "cached": false
}
```

Example:

```bash
curl -X POST http://localhost:8000/api/v1/site-report \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.com"}'
```

### `GET /api/v1/site-report/{job_id}`

Response shape:

```json
{
  "status": "done",
  "report": {
    "report_id": "0cecdfd0-30bf-4fa4-b68f-2bd6854d1762",
    "url": "https://example.com/",
    "domain": "example.com",
    "overall_score": 81,
    "summary": "Clear offer with moderate proof gaps.",
    "sections": [],
    "technical_seo": [
      {
        "issue": "Canonical tag missing",
        "priority": "medium",
        "fix": "Add a canonical URL so search engines can consolidate duplicate or variant URLs correctly."
      }
    ],
    "markers": [],
    "extracted_sections": [],
    "desktop_screenshot_url": "http://localhost:8000/api/v1/site-report/<job>/artifacts/desktop.png",
    "mobile_screenshot_url": null
  },
  "html_url": "http://localhost:8000/api/v1/site-report/<job>/artifacts/report.html",
  "pdf_url": null,
  "error": null
}
```

Example:

```bash
curl http://localhost:8000/api/v1/site-report/<job_id>
```

## Notes

- Site-report results are cached per domain for 24 hours.
- Trust-check results are cached in Redis for 24 hours.
- Rate limiting is IP-based via `slowapi`.
- Tables are auto-created on startup for local development.
- Site-report failures are persisted as failed jobs with a readable error message.
- Claude vision requests are compressed to a smaller JPEG before upload so large full-page screenshots are less likely to trigger API payload validation errors.
- Anthropic requests use a longer dedicated timeout than the fast trust-check HTTP calls.
- Site-report artifacts are served through API artifact endpoints so the same URLs work with local filesystem storage and Railway Buckets.
- The site-report pipeline is optimized for speed by using a single desktop screenshot instead of separate desktop and mobile AI inputs.
- Site-report now includes a rule-based `technical_seo` section with issue, priority, and fix rows for the frontend table view.

## Railway Bucket Setup

For a full Railway deployment with separate `api` and `worker` services, use a Railway Bucket for report artifacts.

Required variables:

```env
ARTIFACT_STORAGE_BACKEND=s3
ARTIFACT_BUCKET_NAME=${{Bucket.BUCKET}}
ARTIFACT_BUCKET_ENDPOINT=${{Bucket.ENDPOINT}}
ARTIFACT_BUCKET_REGION=${{Bucket.REGION}}
ARTIFACT_ACCESS_KEY_ID=${{Bucket.ACCESS_KEY_ID}}
ARTIFACT_SECRET_ACCESS_KEY=${{Bucket.SECRET_ACCESS_KEY}}
ARTIFACT_BUCKET_ADDRESSING_STYLE=virtual
```

The API serves bucket-backed artifacts through:

- `GET /api/v1/site-report/{job_id}/artifacts/desktop.png`
- `GET /api/v1/site-report/{job_id}/artifacts/report.html`
## Tests

Unit tests cover trust-score calculation and an integration test covers the site-report job flow with mocked Playwright and Claude steps.

```bash
pytest tests/test_trust_check.py tests/test_site_report.py
```
