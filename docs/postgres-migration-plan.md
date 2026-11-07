# Migration plan: Turso DB (libSQL) → PostgreSQL on Aiven.io

**Status:** implemented
**Goal:** replace the current Turso persistence with a managed PostgreSQL
database on [Aiven.io](https://aiven.io), keeping the API contract, the data
shape and the database's *best-effort* behaviour unchanged.

---

## 1. Current context

Persistence is concentrated in `src/turso_store.py`, which talks to Turso's
HTTP endpoint (`POST {TURSO_URL}/v2/pipeline`) using only the standard library.
That module is consumed by:

- `src/api_service.py` — *cache-first* logic and `health()`
- `src/api.py` — HTTP handlers and `lifespan`
- `src/store_example.py` — end-to-end demo
- `tests/conftest.py` and `tests/test_api.py` — network-free tests
- `.env.example`, `README.md`, `docs/implementation-plan.md`,
  `docs/http-api-plan.md` — documentation and configuration

The scraper (`src/JustETFScraper_modern.py`), `src/data_models.py` and
`src/rate_limit.py` **do not** touch the database and need no changes.

---

## 2. Decisions

| Decision | Choice |
|----------|--------|
| Existing Turso data | **Not migrated.** Only code and schema are migrated; the API starts writing to Aiven with the new schema. |
| Name compatibility | **Full cleanup.** `turso_store.py` is removed, `/health` switches to `database_configured`, and tests/docs are updated. |
| `scraped_at` type | **`TIMESTAMPTZ`** in Postgres, converted to/from ISO-8601 `...Z` in the persistence layer so the JSON response does not change. |
| Driver | **`psycopg` 3 + `psycopg_pool` (synchronous).** Endpoints are `def` and FastAPI already runs them in a threadpool; the pool is thread-safe and avoids the TLS handshake on every request. |

> `psycopg` 3.3.x supports Python 3.10–3.15 and publishes a
> `cp315-win_amd64` wheel, so nothing needs to be compiled locally
> (Python 3.15.2).

---

## 3. Dependency

`requirements.txt`:

```text
fastapi>=0.115
uvicorn>=0.30
psycopg[binary,pool]>=3.3
```

The `pool` extra installs `psycopg_pool`; `binary` bundles `libpq`.

---

## 4. New `src/postgres_store.py`

Replaces `turso_store.py` while keeping the same public contract:

| Function | Contract |
|----------|----------|
| `is_configured()` | `True` if `DATABASE_URL` (or `PGHOST`) is set |
| `init_schema()` | `0` on success / `-1` on error, idempotent |
| `store_etf(data)` | `0` on success / `-1` on error, one transaction per scrape |
| `get_etf(isin, language)` | `dict` / `None` / `-1` |
| `history(isin, language=None)` | `list` / `None` / `-1` |
| `close_pool()` | closes the pool on *shutdown* |
| `load_dotenv()` | loads `.env` at import time (stdlib parser) so `ETF_API_*` settings keep working |

The functions still return `0`/`-1` and print readable messages; when
credentials are missing, persistence is skipped with a *warning* (an exception
is never raised to the caller).

### 4.1 Configuration

- `DATABASE_URL` — Aiven *Service URI* (preferred), for example:
  `postgres://avnadmin:<password>@<service>-<project>.aivencloud.com:<port>/defaultdb?sslmode=require`
- Fallback to libpq variables: `PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD`,
  `PGDATABASE`.
- `DB_POOL_MIN` (default `1`), `DB_POOL_MAX` (`5`), `DB_POOL_TIMEOUT` (`10`),
  `DB_CONNECT_TIMEOUT` (`10`).
- If the DSN does not include `sslmode`, `require` is added (Aiven requires
  TLS). `PGSSLMODE` allows `verify-full` and `PGSSLROOTCERT` points to `ca.pem`.
- `application_name=justetf-api`.

The `ConnectionPool` is created lazily (a lock-protected singleton) with
`row_factory=dict_row`, and closed on application *shutdown*.

### 4.2 Schema

```sql
CREATE TABLE IF NOT EXISTS etfs (
    isin                TEXT NOT NULL,
    language            TEXT NOT NULL,
    name                TEXT,
    ticker              TEXT,
    num_holdings        INTEGER,
    top10_weight_pct    DOUBLE PRECISION,
    index_name          TEXT,
    investment_focus    TEXT,
    fund_size           TEXT,
    ter                 TEXT,
    replication         TEXT,
    legal_structure     TEXT,
    strategy_risk       TEXT,
    sustainable         TEXT,
    fund_currency       TEXT,
    currency_hedged     TEXT,
    volatility_1y       TEXT,
    launch_date         TEXT,
    distribution_policy TEXT,
    fund_domicile       TEXT,
    fund_provider       TEXT,
    scraped_at          TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (isin, language)
);

CREATE TABLE IF NOT EXISTS etf_holdings (
    isin          TEXT NOT NULL,
    language      TEXT NOT NULL,
    rank          INTEGER NOT NULL,
    holding_name  TEXT NOT NULL,
    weight_pct    DOUBLE PRECISION,
    scraped_at    TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (isin, language, rank)
);

CREATE TABLE IF NOT EXISTS etf_countries (
    isin          TEXT NOT NULL,
    language      TEXT NOT NULL,
    rank          INTEGER NOT NULL,
    country_name  TEXT NOT NULL,
    weight_pct    DOUBLE PRECISION,
    scraped_at    TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (isin, language, rank)
);

CREATE TABLE IF NOT EXISTS etf_sectors (
    isin          TEXT NOT NULL,
    language      TEXT NOT NULL,
    rank          INTEGER NOT NULL,
    sector_name   TEXT NOT NULL,
    weight_pct    DOUBLE PRECISION,
    scraped_at    TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (isin, language, rank)
);

CREATE TABLE IF NOT EXISTS scrape_history (
    id               TEXT PRIMARY KEY,   -- uuid4 hex
    isin             TEXT NOT NULL,
    language         TEXT NOT NULL,
    scraped_at       TIMESTAMPTZ NOT NULL,
    num_holdings     INTEGER,
    top10_weight_pct DOUBLE PRECISION
);

CREATE INDEX IF NOT EXISTS idx_etfs_scraped_at
    ON etfs (scraped_at);

CREATE INDEX IF NOT EXISTS idx_history_isin_lang_scraped
    ON scrape_history (isin, language, scraped_at DESC);
```

> `rank` is a valid column name in PostgreSQL (it is not a reserved word), so
> it does not need quoting.

### 4.3 Writing

One transaction per scrape (`with pool.connection() as conn`), in the same
order as today:

1. `INSERT INTO etfs (...) VALUES (...) ON CONFLICT (isin, language) DO UPDATE SET col = EXCLUDED.col`
2. `DELETE` holdings/countries/sectors for `(isin, language)`
3. `executemany` the holdings/countries/sectors rows
4. `INSERT` into `scrape_history`

Changes compared to Turso:

- `%s` placeholders instead of `?`
- `EXCLUDED.col` instead of `excluded.col` (equivalent)
- `_rows_to_dicts()` goes away: `dict_row` returns dictionaries directly

### 4.4 Reading

- `get_etf()` returns the same `dict` as `getDataDict()`.
- `history()` returns rows with `scraped_at` as an ISO-8601 `...Z` string.
- `TIMESTAMPTZ` → `str` conversion at the store boundary:
  `datetime` UTC → `%Y-%m-%dT%H:%M:%SZ`, so the API JSON does not change and
  `api_service._parse_timestamp()` keeps working.

---

## 5. Changes per file

| File | Action | Change |
|------|--------|--------|
| `src/postgres_store.py` | create | Adaptation of `turso_store.py` (pool, `%s`, `TIMESTAMPTZ`, `close_pool`) |
| `src/turso_store.py` | delete | Replaced by the new module |
| `src/api_service.py` | modify | `import postgres_store as db_store`; `TursoUnavailableError` → `DatabaseUnavailableError`; `_turso_get`/`_turso_store` → `_db_get`/`_db_store`; `health()` → `{database_configured, database: "postgres", ...}`; `close_store()` |
| `src/api.py` | modify | Renamed exception handler; `lifespan` closes the pool on exit; description texts |
| `src/store_example.py` | modify | Postgres import and messages |
| `requirements.txt` | modify | `psycopg[binary,pool]>=3.3` |
| `.env.example` | modify | `DATABASE_URL` + pool variables; remove `TURSO_*` |
| `README.md` | modify | Persistence, Aiven setup (Service URI, TLS, IP allowlist), variables, `/health`, deployment, tests |
| `docs/implementation-plan.md` | modify | Turso → PostgreSQL references |
| `docs/http-api-plan.md` | modify | Turso → PostgreSQL references |
| `tests/conftest.py` | modify | Clear `DATABASE_URL`/`PG*`; mock `api_service.db_store.is_configured` |
| `tests/test_api.py` | modify | Rename mocks and the `/health` field |
| `tests/test_postgres_store.py` | create | Fake pool/cursor (no network) + integration test with `skipif` |

**Unchanged:** `src/data_models.py`, `src/JustETFScraper_modern.py`,
`src/rate_limit.py`, `src/JustETFScraper.py`, `src/modern_scraper.py`.

---

## 6. Aiven.io configuration

1. Create a **PostgreSQL** service (the free plan is enough).
2. Copy the **Service URI** from the Aiven console.
3. Create a `.env` file at the project root from `.env.example`:

   ```env
   DATABASE_URL=postgres://avnadmin:<password>@<service>-<project>.aivencloud.com:<port>/defaultdb?sslmode=require
   ```

4. If the *allowed IPs* list is enabled, add the egress IP of the server
   running the API. Otherwise, leave public access enabled.
5. Create the schema and test writes/reads:

   ```bash
   python src/store_example.py IE00B4L5Y983 en
   ```

> `.env` is already in `.gitignore`; credentials are never committed.

---

## 7. Verification

1. `python -m compileall src` — no syntax/import errors.
2. `pytest tests` — the whole suite runs without network (scraper and store
   mocked).
3. With `DATABASE_URL` configured:
   - `python src/store_example.py IE00B4L5Y983 en` → creates the schema, stores
     and reads the ETF back; `Stored data matches: True`.
   - Check in the Aiven console (or `psql`) that the 5 tables exist and the
     scrape rows are present.
4. Start the API and verify:
   - `GET /health` → `database_configured: true`
   - `GET /etf/IE00B4L5Y983` → `X-Data-Source: scrape` the first time and
     `cache` afterwards
   - `GET /etf/IE00B4L5Y983/history` → history with `scraped_at` in ISO-8601

---

## 8. Risks and mitigations

| Risk | Mitigation |
|------|------------|
| Aiven free plan connection limit | `DB_POOL_MAX=5` by default |
| Aiven requires TLS | `sslmode=require` by default; `verify-full` + `PGSSLROOTCERT` documented |
| *IP allowlist* blocks the API server | Document the step to add the egress IP |
| `scraped_at` type change (`TEXT` → `TIMESTAMPTZ`) | Explicit conversion in the store to keep the response format |
| Database outage | *Best-effort* behaviour is preserved: `/etf/{isin}` keeps working and `/history` returns `503` |
| Clients reading `turso_configured` | Documented as a breaking change (decision: full cleanup) |

---

## 9. Out of scope

- Migrating the historical data already stored in Turso to Postgres.
- Changing the logical table schema or the data shape.
- Replacing the rate limiter with a shared one (Redis) for horizontal scaling.
