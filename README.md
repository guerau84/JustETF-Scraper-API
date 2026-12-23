# **Python-Just-ETF-Scraper**
This program is a web scraper for the JustETF website, developed in Python. <br>
It downloads the HTML page of a selected ETF using its ISIN and then parses it to extract key data. <br>
The program is entirely open-source and can be used to implement APIs, however, it is not highly time-efficient, and the execution time may vary due to several factors, the time required to collect all the data ranges from 1 to 5 seconds.
The program was originally written with the intention of transforming it into a Telegram bot in the future. <br>
There are two versions of the software: one in Italian and one in English. Only these two languages are currently supported. However, the program is designed in a way that allows easy adaptation to other languages, to do so, simply modify the parsing strings accordingly.

## Recommendations 
- Ensure that Python v3.12.7 or higher is installed for optimal performance.
- When implementing, use individual data-handling functions instead of the "scraper" function to improve execution time.

## Currently supported features
- Downloading the HTML file with the correct data from JustETF
- Parsing the HTML and extracting all relevant data for a given ETF’s ISIN
- Support for both English and Italian pages, with customized output for each language
- Structured data access via `getDataDict()` (dict / JSON-serializable)
- Optional persistence of each scrape on an external **PostgreSQL** database (Aiven.io)
- Public JSON **HTTP API** (FastAPI) with caching, CORS and rate limiting

## Issues
- Unfortunately, it's not possible to determine if an ISIN exists or not. If the ISIN does not exist, the program will encounter a general error.
- It is not possible, at the moment, to search for a product without knowing the ISIN (it’s impossible to search using only the ticker).

## How to use the plug-in
- Create a new folder in the path you like
- Open the terminal and navigate to the path with the command `cd`
- Use the command `git clone https://github.com/Quadra-Ryo/Python-JustETF-Scraper-API`
- Write as a first string on your code `from JustETFScraper_modern import *` to import the functions
- Use the functions as you like

## Structured data: `getDataDict(isin, language)`
While `scrape()` keeps returning the formatted string (backward compatible),
`getDataDict(isin, language)` returns clean, structured data:

```python
from JustETFScraper_modern import getDataDict
import json

data = getDataDict("IE00B4L5Y983", "en")
print(json.dumps(data, indent=2, ensure_ascii=False))
```

```json
{
  "isin": "IE00B4L5Y983",
  "language": "en",
  "name": "iShares Core MSCI World UCITS ETF USD (Acc)",
  "ticker": "IWDA",
  "url": "https://www.justetf.com/en/etf-profile.html?isin=IE00B4L5Y983#overview",
  "num_holdings": 1249,
  "top_10_weight_pct": 27.78,
  "holdings":  [{"name": "NVIDIA Corp.", "weight_pct": 5.79}, ...],
  "countries": [{"name": "United States", "weight_pct": 70.81}, ...],
  "sectors":   [{"name": "Technology", "weight_pct": 37.77}, ...],
  "general": {"index": "MSCI World", "ter": "0.20% p.a.", ...},
  "scraped_at": "2026-11-07T10:00:00Z"
}
```

Normalization rules:
- Percentages (`"5.79%"`, Italian `"5,79%"`) → `float`; `num_holdings` → `int`
- `general` keys use `snake_case`; missing values are `None` (not `"-"`)
- Returns `-1` for unsupported language, bad ISIN format or non-existent ISIN
  (same error contract as `scrape()`)

For programmatic use, `get_data(isin, language, max_age=None)` is the typed
core: instead of `-1` it raises `InvalidISINError`,
`UnsupportedLanguageError`, `ETFNotFoundError`, `UpstreamTimeoutError` or
`UpstreamError` (all subclasses of `ETFError`). `getDataDict()` is a thin
wrapper around it and keeps the old `-1` contract.

## Persistence on PostgreSQL (Aiven.io)
Scraped data can be stored on a managed [PostgreSQL](https://www.postgresql.org) database. The recommended provider is [Aiven.io](https://aiven.io), which offers a free PostgreSQL plan. The store uses `psycopg` 3 with a thread-safe connection pool and keeps the same best-effort contract as before.

### Setup
1. Create a **PostgreSQL** service in the [Aiven console](https://console.aiven.io) (the free plan is enough).
2. Copy the **Service URI** from the service overview.
3. Set the credentials - either copy `.env.example` to `.env` at the project root and fill it in (recommended; `postgres_store` picks it up automatically on import), or export the variables directly. Real environment variables always win over `.env` values, and `.env` is git-ignored, so credentials are never committed:
   ```bash
   cp .env.example .env
   # then edit .env:
   #   DATABASE_URL=postgres://avnadmin:<password>@<service>-<project>.aivencloud.com:<port>/defaultdb?sslmode=require
   ```
   ```bash
   # or without a .env file:
   set DATABASE_URL=postgres://avnadmin:<password>@...   # Windows cmd
   # (PowerShell: $env:DATABASE_URL=... / bash: export DATABASE_URL=...)
   ```
4. If the Aiven **allowed IP addresses** list is enabled, add the egress IP of the server running the API. Otherwise leave public access enabled.
5. TLS is enforced automatically: `sslmode=require` is added when the URI does not specify one. For strict checks set `PGSSLMODE=verify-full` and `PGSSLROOTCERT=./ca.pem` (the CA certificate downloaded from Aiven).

The standard libpq variables (`PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD`, `PGDATABASE`) can be used instead of `DATABASE_URL`.

### Usage
```python
import postgres_store

postgres_store.init_schema()            # creates the tables (idempotent)
postgres_store.store_etf(data)          # upsert one scrape (data = getDataDict output)
postgres_store.get_etf("IE00B4L5Y983", "en")  # read the latest snapshot back
postgres_store.history("IE00B4L5Y983")         # all stored scrapes (trend analysis)
postgres_store.close_pool()             # close the pool on shutdown
```

Every scrape performs one transaction: an upsert into `etfs` (primary key
`(isin, language)`), delete-then-insert of the holdings/countries/sectors rows,
and an append to `scrape_history`. End-to-end demo:
`python src/store_example.py [ISIN] [language]`.
When the credentials are missing the store functions skip gracefully with a
warning instead of crashing.

`scraped_at` is stored as `TIMESTAMPTZ` and converted to/from ISO-8601 `...Z`
at the store boundary, so the JSON response shape does not change.

### Tables
| Table | Content | Key |
|-------|---------|-----|
| `etfs` | one snapshot per ISIN+language | `(isin, language)` |
| `etf_holdings` | top 10 holdings, ranked | `(isin, language, rank)` |
| `etf_countries` | top 5 countries, ranked | `(isin, language, rank)` |
| `etf_sectors` | top 5 sectors, ranked | `(isin, language, rank)` |
| `scrape_history` | one row per scrape | `id` (uuid4 hex) |


## HTTP API (FastAPI)
The scraper can be exposed as a public JSON HTTP API. The API is a thin
FastAPI layer on top of the existing scraper and PostgreSQL store; the scraper
itself stays dependency-free.

### Install and run
```bash
pip install -r requirements.txt
uvicorn api:app --app-dir src --host 0.0.0.0 --port 8000

# development (auto-reload):
uvicorn api:app --app-dir src --reload
```

- Swagger UI: `http://localhost:8000/docs`
- ReDoc: `http://localhost:8000/redoc`
- OpenAPI schema: `http://localhost:8000/openapi.json`

### Endpoints
| Method | Route | Description |
|--------|-------|-------------|
| GET | `/` | Service info + link to `/docs` |
| GET | `/health` | `{status, database_configured, database, cache_ttl, version}` |
| GET | `/languages` | `{"languages":["en","it"],"default":"en"}` |
| GET | `/etf/{isin}` | Structured ETF data (same shape as `getDataDict()`) |
| GET | `/etf/{isin}/history` | Scrape history from PostgreSQL (newest first) |
| GET | `/etfs/popular` | Popular ETFs from the JustETF home page (`en`/`it`) |

`/etf/{isin}` query parameters:

| Parameter | Meaning |
|-----------|---------|
| `language` | `en` or `it`; falls back to `Accept-Language`, then `en` |
| `fresh` | `true` bypasses both the PostgreSQL snapshot and the in-memory cache |
| `max_age` | Per-request TTL override in seconds (`0`–`86400`) |

### Examples
```bash
curl -s "http://localhost:8000/etf/IE00B4L5Y983?language=en" | jq
curl -s -i "http://localhost:8000/etf/IE00B4L5Y983?fresh=true"
curl -s "http://localhost:8000/etf/IE00B4L5Y983/history?language=en" | jq
```

Successful `/etf/{isin}` responses carry metadata headers:

| Header | Meaning |
|--------|---------|
| `X-Data-Source` | `cache` (PostgreSQL or in-memory) or `scrape` (live JustETF) |
| `X-Cached-At` | ISO-8601 snapshot timestamp (cache hits) |
| `Cache-Control` | `public, max-age=<remaining TTL>` |
| `Access-Control-Expose-Headers` | Exposes `X-Data-Source` and `X-Cached-At` to browsers |

### Popular ETFs: `GET /etfs/popular`
Returns the "Popular ETFs and stocks" table of the JustETF home page as
structured data (the ETF table only; the twin stocks table is ignored). It
accepts the same `language`, `fresh` and `max_age` parameters and emits the
same metadata headers as `/etf/{isin}`. The list is cached in memory per
language (no PostgreSQL persistence in v1). Only `en` and `it` are supported:
`es` (or any other language) returns `400`.

```bash
curl -s "http://localhost:8000/etfs/popular?language=en" | jq
```

```json
{
  "language": "en",
  "source_url": "https://www.justetf.com/en/",
  "scraped_at": "2026-12-23T10:00:00Z",
  "count": 5,
  "etfs": [
    {
      "rank": 1,
      "isin": "IE00B4L5Y983",
      "name": "iShares Core MSCI World UCITS ETF USD (Acc)",
      "url": "https://www.justetf.com/en/etf-profile.html?isin=IE00B4L5Y983#overview",
      "fund_size_m_eur": 131982,
      "ter_pct": 0.2,
      "return_1y_pct": 17.06
    },
    {
      "rank": 2,
      "isin": "IE00B5BMR087",
      "name": "iShares Core S&P 500 UCITS ETF USD (Acc)",
      "url": "https://www.justetf.com/en/etf-profile.html?isin=IE00B5BMR087#overview",
      "fund_size_m_eur": 144207,
      "ter_pct": 0.07,
      "return_1y_pct": 17.59
    },
    {
      "rank": 3,
      "isin": "IE00BK5BQT80",
      "name": "Vanguard FTSE All-World UCITS ETF (USD) Accumulating",
      "url": "https://www.justetf.com/en/etf-profile.html?isin=IE00BK5BQT80#overview",
      "fund_size_m_eur": 61557,
      "ter_pct": 0.14,
      "return_1y_pct": 17.1
    },
    {
      "rank": 4,
      "isin": "IE00B579F325",
      "name": "Invesco Physical Gold ETC",
      "url": "https://www.justetf.com/en/etf-profile.html?isin=IE00B579F325#overview",
      "fund_size_m_eur": 23898,
      "ter_pct": 0.12,
      "return_1y_pct": -10.83
    },
    {
      "rank": 5,
      "isin": "DE000A27Z304",
      "name": "Bitwise Physical Bitcoin ETP",
      "url": "https://www.justetf.com/en/etf-profile.html?isin=DE000A27Z304#overview",
      "fund_size_m_eur": 455,
      "ter_pct": 2.0,
      "return_1y_pct": -45.74
    }
  ]
}
```

`rank` follows the order published by JustETF (never reordered by fund size)
and `fund_size_m_eur` is the published amount in millions of euros. Numeric
cells are interpreted according to `language` (`en`: `131,982` / `0.20%`;
`it`: `131.982` / `0,20%`) and become `null` when the published cell is empty
or a placeholder such as `-`.

### Cache and concurrency
1. **PostgreSQL snapshot** — if `scraped_at` is within `ETF_API_CACHE_TTL` it is
   served instantly (`X-Data-Source: cache`).
2. **In-memory cache** — parsed pages are kept per process with the same TTL.
3. **Live scrape** — only when both caches are stale; the result is stored in
   PostgreSQL best-effort. A database outage never breaks `/etf/{isin}`.

Simultaneous requests for the same `(isin, language)` are serialized to avoid
cache stampedes, and at most `ETF_API_SCRAPE_CONCURRENCY` upstream scrapes run
at once. If the queue is saturated the API returns `503` with `Retry-After`.

### Status codes
| Case | HTTP |
|------|------|
| Invalid ISIN format / unsupported language | `400` |
| ISIN not on JustETF | `404` |
| JustETF timeout | `504` |
| Other upstream failure (403/5xx/network) | `502` |
| Database unavailable on `/etf/{isin}/history` | `503` |
| Rate limit exceeded | `429` + `Retry-After` |
| Unexpected error | `500` (no traceback leaked) |

### Configuration
All variables are optional and can be set in `.env` (see `.env.example`) or in
the real environment:

| Variable | Default | Meaning |
|----------|---------|---------|
| `ETF_API_CACHE_TTL` | `300` | Snapshot freshness in seconds |
| `ETF_API_RATE_LIMIT` | `30` | Requests per minute per IP (`0` disables) |
| `ETF_API_SCRAPE_CONCURRENCY` | `3` | Max simultaneous upstream scrapes |
| `ETF_API_UPSTREAM_TIMEOUT` | `15` | JustETF request timeout in seconds |
| `ETF_API_CORS_ORIGINS` | `*` | Comma-separated allowed origins |
| `ETF_API_TRUST_PROXY` | `false` | Honour `X-Forwarded-For` behind a proxy |
| `DATABASE_URL` | — | Aiven Service URI (or `PGHOST`/`PG*` fallback) |
| `DB_POOL_MIN` | `1` | Minimum pooled PostgreSQL connections |
| `DB_POOL_MAX` | `5` | Maximum pooled PostgreSQL connections |
| `DB_POOL_TIMEOUT` | `10` | Seconds to wait for a pooled connection |
| `DB_CONNECT_TIMEOUT` | `10` | Seconds for the initial connection |
| `PGSSLMODE` | `require` | TLS mode (`verify-full` for strict checks) |
| `PGSSLROOTCERT` | — | Path to Aiven `ca.pem` with `verify-full` |

### Deployment notes
- The rate limiter is **per process**. Run with `--workers 1` initially (the
  PostgreSQL cache is already shared across processes); use Redis for a shared
  limiter if you scale horizontally.
- Add the API server's egress IP to the Aiven *allowed IP addresses* list when
  that feature is enabled. `DB_POOL_MAX=5` keeps the connection count within
  the free plan's limits.
- Terminate TLS with a reverse proxy (Caddy/Nginx) and manage the process with
  systemd or a container.
- Set `ETF_API_TRUST_PROXY=true` only when the service sits behind a trusted
  reverse proxy, so the limiter sees the real client IP.

### Tests
```bash
pip install -r requirements-dev.txt
pytest tests
```
The tests are network-free: the scraper and PostgreSQL store are mocked.
Set `POSTGRES_TEST_DATABASE_URL` to also run the opt-in integration test
against a real database.


## Execution time of all cases before the program returns
(Ryzen 7 5800H, 16GB DDR4 3200MHz, 30Mbps download speed):
- Case: Full page, language selected "it" = 1.317s
- Case: Full page, language selected "en" = 1.281s
- Case: Missing data, language selected "it" = 1.280s
- Case: Missing data, language selected "en" = 1.665s
- Case: Error type "Language not implemented" = 0.000s
- Case: Error type "ISIN bad format" = 0.001s
- Case: Error type "ISIN not existing" = 1.408s
- Case: getFile(isin, language) function called = 1.102s
- Case: getName(file, True) function called = 0.001s
- Case: getPercTenHoldings(file, language, True) function called = 0.001s
- Case: getGeneralInformations(file, language, True) function called = 0.001s
- Case: getTicker(tickerString, singleFunctionCall) function called = 0.001s
- Case: getTicker(tickerString, singleFunctionCall) function called = 0.001s
- Case: getHoldingsData(htmlFile, language, True) function called = 0.003s
- Case: getSectorsData(htmlFile, language, True) function called = 0.002s
- Case: getCountriesData(htmlFile, language, True) function called = 0.002s
