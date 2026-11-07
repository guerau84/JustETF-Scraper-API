# Implementation Plan: Structured Data & PostgreSQL Persistence

This document describes the plan to (1) expose ETF data as clean, structured Python
objects instead of formatted strings, and (2) persist scraped data into an external
managed **PostgreSQL** database (Aiven.io).

> The original implementation used Turso (libSQL). It was replaced by PostgreSQL;
> see `docs/postgres-migration-plan.md` for the migration decisions.

---

## 1. Goals

| # | Goal | Status |
|---|------|--------|
| 1 | Add `getDataDict(isin, language)` returning structured data (dict / JSON-serializable) | ✅ Done |
| 2 | Persist data to PostgreSQL with an upsert-based schema | ✅ Done |
| 3 | Keep backward compatibility: `scrape()` keeps returning the formatted string | ✅ Done |
| 4 | Clean up debug HTML artifacts in `resources/` | ✅ Done |

### Current state (as of 2026-11-07)

- `src/JustETFScraper_modern.py` is a working rewrite of the original scraper:
  - Uses browser-like HTTP headers + gzip decompression (the original got HTTP 403).
  - Parses the new JustETF HTML layout via `data-testid` attributes using
    `html.parser.HTMLParser` (no third-party dependencies).
  - Caches parsed results in memory (`_parsed_cache`) keyed by `ISIN_language`.
  - Detects unsupported languages, bad ISIN formats and non-existent ISINs
    (the site returns a search page instead of a 404 for missing ISINs).
- Original `src/JustETFScraper.py` remains in the repo but is broken against the
  current JustETF site; `src/modern_scraper.py` is a standalone test script used
  during development.

### Implementation status (2026-11-07) — all goals complete

- `src/data_models.py` — `normalise()` + helpers (`_pct_to_float`,
  `_count_to_int`, `_snake_case`); self-test with the local fixture HTML
  (`python src/data_models.py`, no network).
- `src/JustETFScraper_modern.py` — added `getDataDict()`; `scrape()` output is
  unchanged; shared `_validate_input()` helper. Bonus bugfix: the holdings
  count parser now accepts `.` as a thousands separator (Italian pages
  previously returned e.g. `249` instead of `1249`).
- `src/postgres_store.py` — PostgreSQL client (`init_schema`, `store_etf`,
  `get_etf`, `history`, `close_pool`); psycopg 3 connection pool, skips
  gracefully without `DATABASE_URL`/`PGHOST`.
- `src/store_example.py` — end-to-end demo (`python src/store_example.py [ISIN] [language]`).
- `resources/` — debug `etf_<ISIN>_<lang>.html` files removed (fixtures for the
  offline self-tests now need to be regenerated with `getFile()` when needed).
- `README.md` — documents `getDataDict`, env vars and PostgreSQL/Aiven setup.

---

## 2. Structured data model

`getDataDict(isin, language)` will return:

```python
{
  "isin": "IE00B4L5Y983",
  "language": "en",
  "name": "iShares Core MSCI World UCITS ETF USD (Acc)",
  "ticker": "IWDA",
  "url": "https://www.justetf.com/en/etf-profile.html?isin=IE00B4L5Y983#overview",
  "num_holdings": 1249,               # int
  "top_10_weight_pct": 27.78,         # float
  "holdings": [                        # list of dicts, max 10 items
      {"name": "NVIDIA Corp.", "weight_pct": 5.79},
      ...
  ],
  "countries": [                       # list of dicts, max 5 items
      {"name": "United States", "weight_pct": 70.81},
      ...
  ],
  "sectors": [                         # list of dicts, max 5 items
      {"name": "Technology", "weight_pct": 37.77},
      ...
  ],
  "general": {                         # dict of string keys -> values
      "index": "MSCI World",
      "investment_focus": "Equity, World",
      "fund_size": "EUR 131,829 m",
      "ter": "0.20% p.a.",
      "replication": "Optimized sampling",
      "legal_structure": "ETF",
      "strategy_risk": "Long-only",
      "sustainable": "No",
      "fund_currency": "USD",
      "currency_hedged": "No",
      "volatility_1y": "10.86%",
      "launch_date": "25 September 2009",
      "distribution_policy": "Accumulating",
      "fund_domicile": "Ireland",
      "fund_provider": "iShares"
  },
  "scraped_at": "2026-11-07T10:00:00Z"  # UTC ISO-8601 timestamp
}
```

### Normalization rules

- All percentage strings (`"5.79%"`, `"5,79%"`) are converted to `float`.
  - Italian pages use `","` as decimal separator → replace with `"."` first.
- `num_holdings` is `int` (locale thousands separators removed).
- Keys in `general` use `snake_case`.
- Missing values are `None` (not `"-"`).
- The function returns `-1` for unsupported language / bad ISIN format, matching
  the existing error contract of `scrape()`.

---

## 3. PostgreSQL schema

The store uses `psycopg` 3 with `psycopg_pool` (synchronous). Endpoints are
`def` functions, so FastAPI already runs them in a threadpool; the pool is
thread-safe and avoids a TLS handshake on every request. Aiven requires TLS,
so `sslmode=require` is added when the DSN does not specify one.

### Tables

```sql
CREATE TABLE IF NOT EXISTS etfs (
    isin              TEXT NOT NULL,
    language          TEXT NOT NULL,
    name              TEXT,
    ticker            TEXT,
    num_holdings      INTEGER,
    top10_weight_pct  DOUBLE PRECISION,
    index_name        TEXT,
    investment_focus  TEXT,
    fund_size         TEXT,
    ter               TEXT,
    replication       TEXT,
    legal_structure   TEXT,
    strategy_risk     TEXT,
    sustainable       TEXT,
    fund_currency     TEXT,
    currency_hedged   TEXT,
    volatility_1y     TEXT,
    launch_date       TEXT,
    distribution_policy TEXT,
    fund_domicile     TEXT,
    fund_provider     TEXT,
    scraped_at        TIMESTAMPTZ NOT NULL,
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

CREATE TABLE IF NOT EXISTS etf_countries (   -- same shape for sectors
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
    id            TEXT PRIMARY KEY,      -- uuid4 hex
    isin          TEXT NOT NULL,
    language      TEXT NOT NULL,
    scraped_at    TIMESTAMPTZ NOT NULL,
    num_holdings  INTEGER,
    top10_weight_pct DOUBLE PRECISION
);

CREATE INDEX IF NOT EXISTS idx_etfs_scraped_at
    ON etfs (scraped_at);

CREATE INDEX IF NOT EXISTS idx_history_isin_lang_scraped
    ON scrape_history (isin, language, scraped_at DESC);
```

External keys are not enforced by FK constraints at first (keeps migrations
simple), but every write is performed inside one transaction for the same ISIN.
`rank` is a valid, non-reserved column name in PostgreSQL.

### Write strategy

- One scrape → one transaction (`with pool.connection()`): all statements
  commit together or roll back together.
- `INSERT ... ON CONFLICT DO UPDATE` (upsert) for `etfs`, and delete-then-insert
  for the holdings/countries/sectors rows of the same `(isin, language)`
  (simpler and idempotent than per-row upserts when ranks change).
- One row appended to `scrape_history` per scrape.
- `%s` placeholders instead of `?`; `EXCLUDED.col` instead of `excluded.col`.

### Credentials

- Read from environment variables only:
  - `DATABASE_URL` — Aiven Service URI (preferred), e.g.
    `postgres://avnadmin:<password>@<service>-<project>.aivencloud.com:<port>/defaultdb?sslmode=require`
  - or the libpq variables `PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD`, `PGDATABASE`
  - `PGSSLMODE` / `PGSSLROOTCERT` for strict TLS (`verify-full` + Aiven `ca.pem`)
- Pool tuning: `DB_POOL_MIN` (1), `DB_POOL_MAX` (5), `DB_POOL_TIMEOUT` (10),
  `DB_CONNECT_TIMEOUT` (10).
- Never hardcode or commit them. Add `.env` (if used) to `.gitignore`.

---

## 4. Files to create / modify

| File | Action | Content |
|------|--------|---------|
| `docs/implementation-plan.md` | create | This document |
| `src/data_models.py` | create | `normalise(raw: dict) -> dict` + helpers (`_pct_to_float`, `_snake_case`, etc.) |
| `src/postgres_store.py` | create | PostgreSQL client: `init_schema()`, `store_etf(data: dict)`, `get_etf(isin, language)`, `history(isin)`, `close_pool()` |
| `src/JustETFScraper_modern.py` | modify | Add `getDataDict(isin, language)`; keep `scrape()` unchanged; add internal raw-data access helper `_get_parsed_data()` already exists |
| `src/store_example.py` | create | End-to-end demo: scrape → `getDataDict` → `store_etf` → query back |
| `resources/` | cleanup | Delete debug `etf_<ISIN>_<lang>.html` files; keep pattern of emptying `etf.html` after use |
| `README.md` | modify | Document the new functions, env vars and PostgreSQL/Aiven setup |
| `.gitignore` | verify | Ensure `.env` ignored |

---

## 5. PostgreSQL driver and connection handling

- `ConnectionPool` is created lazily (lock-protected singleton), with
  `row_factory=dict_row` and `application_name=justetf-api`.
- `close_pool()` is called from the FastAPI `lifespan` on shutdown.
- Public functions keep the scraper's style: readable printed message,
  `return -1` on failure, no exceptions leaked to callers.
- Timestamps: `TIMESTAMPTZ` in the database; conversion to/from ISO-8601
  `...Z` happens at the store boundary so the JSON contract is unchanged.
- The pool is thread-safe, which matches the synchronous (`def`) endpoints
  running in Starlette's threadpool.

---

## 6. Implementation order

1. `src/data_models.py` – normalization layer + unit checks with fixture HTML
   (no network).
2. `getDataDict()` in `JustETFScraper_modern.py` – wire normalization to parser
   output; test with ISINs `IE00B4L5Y983` (en/it) and `IE00B4ND3602` (no holdings).
3. `src/postgres_store.py` – schema init + upsert logic (guarded by env vars;
   skip gracefully with a warning if credentials missing).
4. `src/store_example.py` – demo script wiring everything together.
5. Verify persistence: query rows back through `get_etf()` after storing.
6. Docs + cleanup.

---

## 7. Test matrix

| Case | Verifies |
|------|----------|
| `getDataDict("IE00B4L5Y983", "en")` | full normalisation, types, 10 holdings |
| `getDataDict("IE00B4L5Y983", "it")` | decimal comma → float conversion |
| `getDataDict("IE00B4ND3602", "en")` | ETF without holdings → empty lists, `None` counts |
| `getDataDict("IE00B4L5Y983", "de")` | unsupported language → `-1` |
| `getDataDict("I000B4L5Y983", "en")` | bad ISIN format → `-1` |
| `getDataDict("IE69B4L5Y983", "en")` | non-existent ISIN → `-1` |
| store → retrieve same ISIN twice | upsert does not duplicate rows |
| store gold ETC then MSCI World | heterogeneous ETF types coexist |
| env vars missing | graceful skip/warning, no crash |

---

## 8. Assumptions & decisions

- **Backwards compatibility**: `scrape()` signature and string output unchanged;
  structured access is a new function.
- **PostgreSQL over SQLite-file**: user explicitly wants an external, managed DB.
  `psycopg` 3 + `psycopg_pool` add one dependency but provide TLS, pooling and
  proper `TIMESTAMPTZ` support. If offline mode is needed later, a local SQLite
  mirror could be added behind the same `postgres_store` interface.
- **Historical data**: `scrape_history` keeps one row per scrape so fund size /
  top-10 weight evolution can be analysed later without schema changes.
- **Language as part of the key**: en/it scrapes of the same ISIN are stored
  separately (tickers differ per market, e.g. IWDA vs SWDA).
- **No ORMs / no pandas** – stdlib only, consistent with the project's style.
