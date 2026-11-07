# Implementation Plan: HTTP API (FastAPI) — from CLI program to public HTTP service

This document describes the plan to turn the existing JustETF scraper
(currently a Python library / CLI-style program) into a **public HTTP JSON API**
with PostgreSQL-backed caching, CORS and IP-based rate limiting.

Decisions already agreed with the user:

- **Framework**: FastAPI + Uvicorn (2 new dependencies; the scraper itself stays stdlib-only).
- **Data source**: PostgreSQL cache with TTL — serve fresh snapshots instantly, scrape JustETF only when stale, then store.
- **Exposure**: public service (hosting TBD), **no API key**, permissive CORS, rate limiting per IP.
- Backwards compatibility is preserved: `scrape()`, `getDataDict()` and `postgres_store.*` keep their current contracts.

---

## 1. Architecture

```
HTTP client
   │
   ▼
src/api.py            FastAPI: routes, CORS, exception handlers, lifespan
   │
   ▼
src/api_service.py    Business logic: cache-first with TTL, locks, typed errors
   │            │
   ▼            ▼
JustETF      src/postgres_store.py
(scraper)    (snapshots + scrape_history)
```

- All modules stay **flat in `src/`** (no package), consistent with the existing
  flat imports (`from data_models import normalise`).
- `JustETFScraper_modern.py` must **not** import FastAPI — the library remains dependency-free.

---

## 2. Endpoints

| Method | Route | Description |
|---|---|---|
| GET | `/` | Basic info + link to `/docs` |
| GET | `/health` | `{status, database_configured, database, cache_ttl, version}` |
| GET | `/languages` | `{"languages":["en","it"],"default":"en"}` |
| GET | `/etf/{isin}?language=en&fresh=false&max_age=300` | ETF data (JSON) |
| GET | `/etf/{isin}/history?language=en` | Scrape history from PostgreSQL (`postgres_store.history`) |

Query parameter semantics:

- `language` — optional; if missing, try the `Accept-Language` header (first supported match), else `"en"`.
- `fresh=true` — bypass both the PostgreSQL snapshot and the in-memory cache, scrape live and store.
- `max_age` — integer seconds (0–86400); per-request TTL override of `CACHE_TTL`.

Response format (recommended): **flat ETF JSON** with the same shape as
`getDataDict()` (documented in README), plus metadata headers:

- `X-Data-Source: cache | scrape`
- `X-Cached-At: <ISO-8601 snapshot timestamp>` (cache hits)
- `Cache-Control: public, max-age=<remaining TTL>`
- `Access-Control-Expose-Headers: X-Data-Source, X-Cached-At` (alternative considered: `{"data": ..., "meta": ...}` envelope)

Examples:

```bash
curl -s "http://localhost:8000/etf/IE00B4L5Y983?language=en" | jq
curl -s -i "http://localhost:8000/etf/IE00B4L5Y983?fresh=true"
```

Swagger/OpenAPI is generated automatically at `/docs`, `/redoc` and `/openapi.json`.

Optional endpoints (not in first pass — ask before adding):

- `GET /etfs?language=en&limit=50&offset=0` — needs a new `list_etfs()` in `postgres_store`.
- `GET /etf/{isin}/text?language=en` — legacy formatted string from `scrape()`.

---

## 3. Error mapping (key design change)

Today `getDataDict()` returns `-1` for **every** failure (bad ISIN format,
unsupported language, non-existent ISIN, timeout, HTTP 403 …), so correct HTTP
status codes are impossible at the API layer. Solution: add a **typed-error
layer without breaking anything**.

### In `src/JustETFScraper_modern.py`

- New exceptions: `UnsupportedLanguageError`, `InvalidISINError`,
  `ETFNotFoundError`, `UpstreamTimeoutError`, `UpstreamError`.
- New `get_data(isin, language, max_age=None) -> dict` — the typed core that
  **raises** those exceptions.
- `getDataDict()` becomes a wrapper: `try: return get_data(...) except ETFError: return -1`
  (current contract and callers unchanged).
- `scrape()` is rewritten on top of `get_data()` while preserving the **exact**
  formatted string (verified by comparing output before/after).

### In `src/api.py` (FastAPI exception handlers)

| Case | HTTP |
|---|---|
| Invalid ISIN format | 400 |
| Unsupported language | 400 |
| ISIN not on JustETF (search/error page) | 404 |
| Timeout against JustETF | 504 |
| Other upstream failure (403/5xx/network) | 502 |
| Database unavailable on `/etf/{isin}/history` | 503 |
| Rate limit exceeded | 429 + `Retry-After` |
| Unexpected error | 500 (no traceback leaked to client) |

The database is **best-effort**: if `store_etf()` fails, the scrape response is still
200 and the failure is logged. A database outage must never take down the main
endpoint.

---

## 4. Two-level cache

1. **PostgreSQL (persistent)**: `get_etf()` → compare `scraped_at` against
   `CACHE_TTL_SECONDS` (default 300). Fresh enough → return without scraping.
2. **In-memory (per process)**: the current `_parsed_cache` **never expires**,
   which would break `?fresh` and the TTL. Change to `{key: (timestamp, data)}`
   with a configurable TTL, a `threading.Lock` for thread safety, and `clear_cache()`.

Additional concurrency controls:

- **Anti cache-stampede**: per-`(isin, language)` lock so two simultaneous
  requests don't trigger duplicate scrapes.
- **Upstream concurrency cap**: `Semaphore(SCRAPE_CONCURRENCY)` (default 3);
  if the wait/subscription budget is exhausted → 503 `server busy`.
- Endpoints are defined as **`def` (not `async`)** so Starlette runs them on its
  threadpool — correct for the blocking `urllib` I/O in the scraper.

Note: Python 3.11+ `datetime.fromisoformat` accepts the `...Z` timestamps used
by `data_models._utcnow_iso()`; malformed timestamps are treated as stale.

---

## 5. Rate limiting (no extra dependency)

Custom ASGI middleware in `src/rate_limit.py`:

- Sliding-window counter keyed by client IP (`scope["client"][0]`),
  configured via `RATE_LIMIT_PER_MINUTE` (default **30**).
- `X-Forwarded-For` is honoured **only** when `TRUST_PROXY=true` (for when the
  service sits behind Caddy/Nginx).
- Excluded paths: `/health`, `/docs`, `/redoc`, `/openapi.json`, `/`.
- On limit hit: `429 {"detail": "Rate limit exceeded"}` + `Retry-After` header.
- Periodic sweep of the IP map to bound memory growth.
- ⚠️ The limiter is **per process**: with multiple workers a shared store (e.g. Redis)
  would be required. Recommendation: run with `--workers 1` initially — the
  PostgreSQL cache already shares data across processes.

---

## 6. Configuration (`.env` / environment)

```ini
ETF_API_CACHE_TTL=300            # seconds
ETF_API_RATE_LIMIT=30            # requests/min/IP
ETF_API_SCRAPE_CONCURRENCY=3
ETF_API_UPSTREAM_TIMEOUT=15      # JustETF timeout (currently hardcoded at 30s)
ETF_API_CORS_ORIGINS=*
ETF_API_TRUST_PROXY=false
DATABASE_URL=postgres://...      # Aiven Service URI
PGHOST=...                       # libpq fallback (optional)
PGPORT=...
PGUSER=...
PGPASSWORD=...
PGDATABASE=...
DB_POOL_MIN=1
DB_POOL_MAX=5
DB_POOL_TIMEOUT=10
DB_CONNECT_TIMEOUT=10
```

- Documented in `.env.example` and README.
- `postgres_store.load_dotenv()` already runs at import, so these variables are
  picked up automatically from `.env` (real environment vars still win).

CORS policy (permissive as agreed):

```python
allow_origins=["*"], allow_methods=["GET"], allow_headers=["*"]
```

---

## 7. Files to create / modify

| File | Action | Content |
|---|---|---|
| `src/JustETFScraper_modern.py` | modify | Typed exceptions, `get_data()`, `getDataDict()` wrapper, TTL + lock in `_parsed_cache`, configurable upstream timeout |
| `src/api_service.py` | create | PostgreSQL cache-first logic, TTL checks, locks, error→HTTP translation |
| `src/api.py` | create | FastAPI app: routes, CORS, exception handlers, lifespan (`init_schema()` on startup) |
| `src/rate_limit.py` | create | ASGI rate-limit middleware |
| `requirements.txt` | create | `fastapi`, `uvicorn`, `psycopg[binary,pool]` |
| `requirements-dev.txt` | create | `pytest`, `httpx` (TestClient) |
| `.env.example` | modify | New variables above |
| `README.md` | modify | "HTTP API" section: startup, endpoints, curl examples, status codes, deployment notes |
| `tests/test_api.py` / `tests/conftest.py` | create | Network-free tests (scraper + PostgreSQL mocked) |

Unchanged: `src/JustETFScraper.py`, `src/modern_scraper.py`, `src/ApiUsageExample.py`, `src/data_models.py`.

---

## 8. Running

```bash
pip install -r requirements.txt
uvicorn api:app --app-dir src --host 0.0.0.0 --port 8000
# development:
uvicorn api:app --app-dir src --reload
```

Swagger UI: `http://localhost:8000/docs`.
For a public deployment, terminate TLS with a reverse proxy (Caddy/Nginx) and
manage the process with systemd (or the optional Docker setup).

---

## 9. Tests (no network)

- Each typed exception maps to the correct HTTP status.
- Fresh PostgreSQL snapshot → `X-Data-Source: cache`; stale → scrape + store; `fresh=true` bypasses both levels.
- Database not configured → API still works, `/etf/{isin}/history` → 503.
- Database unavailable at runtime (`-1` from store) → main endpoint still 200.
- Rate limiting: N-1 requests OK, Nth → 429 with `Retry-After`.
- Regression: `getDataDict()` still returns `-1` / `scrape()` still returns the same string.

---

## 10. Implementation order

1. Scraper: typed exceptions + `get_data()` + TTL/thread-safe cache → verify `scrape()` output unchanged.
2. Service layer: PostgreSQL cache-first + `history` wiring.
3. FastAPI app: routes + exception handlers + CORS.
4. Rate limiting middleware.
5. Tests + `requirements*.txt` + README + `.env.example`.

---

## 11. Optional follow-ups (decide later)

- `GET /etfs...` listing endpoint (+ `list_etfs()` in `postgres_store`).
- `GET /etf/{isin}/text` legacy formatted output.
- `Dockerfile` + `docker-compose.yml` for deployment.
- Structured (JSON) logging and `X-Request-ID` middleware.
