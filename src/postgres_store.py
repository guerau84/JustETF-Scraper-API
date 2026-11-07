#!/usr/bin/env python3
"""
postgres_store - persistence layer for scraped ETF data on PostgreSQL (Aiven)

Replaces the previous Turso (libSQL) store while keeping the same public
contract. It uses psycopg 3 with a thread-safe connection pool, which is a
good fit because the FastAPI endpoints are synchronous (`def`) and already run
in Starlette's threadpool.

Data sent/stored is the structured dict produced by
`JustETFScraper_modern.getDataDict()` / `data_models.normalise()`.

Configuration (read from environment variables only, never hardcoded):
- DATABASE_URL        Aiven "Service URI" (preferred), e.g.
                      postgres://avnadmin:<password>@<service>-<project>.aivencloud.com:<port>/defaultdb?sslmode=require
- or the libpq variables PGHOST, PGPORT, PGUSER, PGPASSWORD, PGDATABASE
- DB_POOL_MIN         minimum pooled connections (default 1)
- DB_POOL_MAX         maximum pooled connections (default 5)
- DB_POOL_TIMEOUT     seconds to wait for a pooled connection (default 10)
- DB_CONNECT_TIMEOUT  seconds for the initial connection (default 10)
- PGSSLMODE           TLS mode (default require; use verify-full for strict TLS)
- PGSSLROOTCERT       path to the Aiven `ca.pem` when using verify-full

They can be exported in the shell or kept in a `.env` file at the project
root (see `.env.example` for a template). On import this module picks up a
`.env` if present; variables already present in the environment are never
overridden (the real environment always wins).

Error contract (consistent with the scraper): the public functions print a
readable message and return -1 on failure, 0 on success, and skip gracefully
with a warning when the database is not configured.

Schema (tables):
- etfs            one row per (isin, language), upserted on every scrape
- etf_holdings    top 10 holdings,   keyed by (isin, language, rank)
- etf_countries   top 5 countries,   keyed by (isin, language, rank)
- etf_sectors     top 5 sectors,     keyed by (isin, language, rank)
- scrape_history  one row per scrape (historical trend analysis)
"""
import os
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, Union

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


# =============================================================================
# .env file support (no external dependencies)
# =============================================================================

def _parse_dotenv_file(path: str) -> List[str]:
    """Parse a .env file and set the variables in os.environ.

    Rules (dotenv conventions):
    - `KEY=VALUE` lines, whitespace ignored around key and value
    - `# comment` lines and inline blank lines are skipped
    - optional `export ` prefix is allowed
    - single/double quotes surrounding the value are stripped
    - variables already present in os.environ are NOT overridden
      (real environment wins, .env is just a convenience)

    Returns the list of keys loaded.
    """
    loaded: List[str] = []
    with open(path, encoding="utf-8-sig") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.lower().startswith("export "):
                line = line[7:].lstrip()
            if "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("\"", "'"):
                value = value[1:-1]
            if key and key not in os.environ:
                os.environ[key] = value
                loaded.append(key)
    return loaded


def load_dotenv(path: Optional[str] = None) -> int:
    """
    Load settings from a `.env` file into os.environ (existing variables
    are not overridden, so real environment variables always win).

    Search order for the file:
    1. explicit `path` argument
    2. `./.env`  (current working directory)
    3. `<project root>/.env`  (repository root, computed from this module)

    Returns 0 when a file was loaded (or no file found - persistence simply
    relies on DATABASE_URL / PG* variables), -1 on a file error. Credentials
    are never printed.
    """
    candidates = []
    if path:
        candidates.append(path)
    candidates.append(".env")
    candidates.append(os.path.abspath(
        os.path.join(os.path.dirname(__file__), os.pardir, ".env")))

    for candidate in candidates:
        if os.path.isfile(candidate):
            try:
                keys = _parse_dotenv_file(candidate)
            except OSError as e:
                print(f"WARNING: could not read {candidate}: {e}")
                return -1
            if keys:
                print(f"DEBUG: loaded {len(keys)} variable(s) from {candidate}")
            return 0
    return 0


# Pick up a .env file at import time (before any credentials are checked).
load_dotenv()


# =============================================================================
# Environment / configuration
# =============================================================================

APPLICATION_NAME = "justetf-api"

_PG_ENV_MAP = (
    ("PGHOST", "host"),
    ("PGPORT", "port"),
    ("PGUSER", "user"),
    ("PGPASSWORD", "password"),
    ("PGDATABASE", "dbname"),
)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return int(default)


def is_configured() -> bool:
    """True when DATABASE_URL or the libpq PGHOST variable is set."""
    return bool(os.environ.get("DATABASE_URL") or os.environ.get("PGHOST"))


def _warn_missing_credentials() -> None:
    print("WARNING: database credentials not configured "
          "(set DATABASE_URL or PGHOST); persistence skipped")


def _conninfo() -> str:
    """Build the libpq connection string, enforcing TLS by default.

    Aiven requires TLS: when the DSN does not specify `sslmode`, `require`
    is added (PGSSLMODE can override it, e.g. `verify-full` with
    PGSSLROOTCERT pointing at the Aiven `ca.pem`).
    """
    dsn = (os.environ.get("DATABASE_URL") or "").strip()
    sslmode = (os.environ.get("PGSSLMODE") or "").strip() or "require"
    sslrootcert = (os.environ.get("PGSSLROOTCERT") or "").strip()

    if dsn:
        params = conninfo_to_dict(dsn)
    else:
        params = {}
        for env_name, key in _PG_ENV_MAP:
            value = (os.environ.get(env_name) or "").strip()
            if value:
                params[key] = value

    if "sslmode" not in params:
        params["sslmode"] = sslmode
    if sslrootcert and "sslrootcert" not in params:
        params["sslrootcert"] = sslrootcert
    return make_conninfo("", **params)


def _connection_kwargs() -> Dict[str, Any]:
    """Per-connection libpq settings."""
    return {
        "application_name": APPLICATION_NAME,
        "connect_timeout": max(1, _env_int("DB_CONNECT_TIMEOUT", 10)),
        "row_factory": dict_row,
    }


def _create_pool() -> ConnectionPool:
    pool_min = max(0, _env_int("DB_POOL_MIN", 1))
    pool_max = max(1, _env_int("DB_POOL_MAX", 5))
    if pool_max < pool_min:
        pool_max = pool_min
    return ConnectionPool(
        conninfo=_conninfo(),
        kwargs=_connection_kwargs(),
        min_size=pool_min,
        max_size=pool_max,
        timeout=float(max(1, _env_int("DB_POOL_TIMEOUT", 10))),
        open=True,
    )


# Lazy, lock-protected singleton. Creating the pool does not open a
# connection synchronously, so an unreachable database cannot break imports.
_pool: Optional[ConnectionPool] = None
_pool_lock = threading.Lock()


def _get_pool() -> ConnectionPool:
    """Return the shared pool, creating it on first use."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = _create_pool()
    return _pool


def close_pool() -> int:
    """Close the connection pool (application shutdown). 0 = ok, -1 = failure."""
    global _pool
    with _pool_lock:
        pool = _pool
        _pool = None
    if pool is None:
        return 0
    try:
        pool.close()
        return 0
    except Exception as e:
        print(f"ERROR: could not close the PostgreSQL pool: {e}")
        return -1


# =============================================================================
# Timestamp helpers (TIMESTAMPTZ <-> ISO-8601 `...Z`)
# =============================================================================

def _to_timestamp(value: Any) -> Optional[datetime]:
    """Convert an ISO-8601 string (e.g. `...Z`) or datetime to UTC datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _to_iso_utc(value: Any) -> Optional[str]:
    """Convert a datetime (or string) to the API's ISO-8601 `...Z` format."""
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return str(value)


# =============================================================================
# Schema (from docs/postgres-migration-plan.md)
# =============================================================================

_SCHEMA_STATEMENTS = [
    """CREATE TABLE IF NOT EXISTS etfs (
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
    )""",
    """CREATE TABLE IF NOT EXISTS etf_holdings (
        isin          TEXT NOT NULL,
        language      TEXT NOT NULL,
        rank          INTEGER NOT NULL,
        holding_name  TEXT NOT NULL,
        weight_pct    DOUBLE PRECISION,
        scraped_at    TIMESTAMPTZ NOT NULL,
        PRIMARY KEY (isin, language, rank)
    )""",
    """CREATE TABLE IF NOT EXISTS etf_countries (
        isin          TEXT NOT NULL,
        language      TEXT NOT NULL,
        rank          INTEGER NOT NULL,
        country_name  TEXT NOT NULL,
        weight_pct    DOUBLE PRECISION,
        scraped_at    TIMESTAMPTZ NOT NULL,
        PRIMARY KEY (isin, language, rank)
    )""",
    """CREATE TABLE IF NOT EXISTS etf_sectors (
        isin          TEXT NOT NULL,
        language      TEXT NOT NULL,
        rank          INTEGER NOT NULL,
        sector_name   TEXT NOT NULL,
        weight_pct    DOUBLE PRECISION,
        scraped_at    TIMESTAMPTZ NOT NULL,
        PRIMARY KEY (isin, language, rank)
    )""",
    """CREATE TABLE IF NOT EXISTS scrape_history (
        id               TEXT PRIMARY KEY,
        isin             TEXT NOT NULL,
        language         TEXT NOT NULL,
        scraped_at       TIMESTAMPTZ NOT NULL,
        num_holdings     INTEGER,
        top10_weight_pct DOUBLE PRECISION
    )""",
    """CREATE INDEX IF NOT EXISTS idx_etfs_scraped_at
        ON etfs (scraped_at)""",
    """CREATE INDEX IF NOT EXISTS idx_history_isin_lang_scraped
        ON scrape_history (isin, language, scraped_at DESC)""",
]


# =============================================================================
# Public API
# =============================================================================

def init_schema() -> int:
    """Create the tables if they do not exist yet. 0 = ok, -1 = failure."""
    if not is_configured():
        _warn_missing_credentials()
        return 0
    try:
        pool = _get_pool()
        with pool.connection() as conn:
            with conn.cursor() as cur:
                for sql in _SCHEMA_STATEMENTS:
                    cur.execute(sql)
        return 0
    except psycopg.Error as e:
        print(f"ERROR: PostgreSQL error while initializing the schema: {e}")
        return -1
    except Exception as e:
        print(f"ERROR: Unexpected error while initializing the PostgreSQL schema: {e}")
        return -1


_ETFS_COLUMNS = [
    ("isin", "isin"),
    ("language", "language"),
    ("name", "name"),
    ("ticker", "ticker"),
    ("num_holdings", "num_holdings"),
    ("top10_weight_pct", "top_10_weight_pct"),
    ("index_name", ("general", "index")),
    ("investment_focus", ("general", "investment_focus")),
    ("fund_size", ("general", "fund_size")),
    ("ter", ("general", "ter")),
    ("replication", ("general", "replication")),
    ("legal_structure", ("general", "legal_structure")),
    ("strategy_risk", ("general", "strategy_risk")),
    ("sustainable", ("general", "sustainable")),
    ("fund_currency", ("general", "fund_currency")),
    ("currency_hedged", ("general", "currency_hedged")),
    ("volatility_1y", ("general", "volatility_1y")),
    ("launch_date", ("general", "launch_date")),
    ("distribution_policy", ("general", "distribution_policy")),
    ("fund_domicile", ("general", "fund_domicile")),
    ("fund_provider", ("general", "fund_provider")),
    ("scraped_at", "scraped_at"),
]


def _etfs_values(data: Dict) -> List[Any]:
    """Extract the etfs column values from a structured data dict."""
    values = []
    for col, source in _ETFS_COLUMNS:
        if isinstance(source, tuple):
            _, key = source
            value = (data.get("general") or {}).get(key)
        else:
            value = data.get(source)
        if col == "scraped_at":
            value = _to_timestamp(value)
        values.append(value)
    return values


def store_etf(data: Dict) -> int:
    """
    Persist one structured ETF data dict produced by getDataDict()/normalise().

    One scrape -> one transaction:
    - upsert into `etfs` (INSERT ... ON CONFLICT DO UPDATE)
    - delete + reinsert holdings/countries/sectors rows for (isin, language)
    - append one row to `scrape_history`

    Returns 0 on success, 0 (skipped, with a warning) when the database is
    not configured, -1 on failure.
    """
    if not is_configured():
        _warn_missing_credentials()
        return 0

    if not isinstance(data, dict) or not data.get("isin") or not data.get("language"):
        print("ERROR: store_etf requires a dict with at least 'isin' and 'language'")
        return -1

    isin = str(data["isin"])
    language = str(data["language"])
    scraped_at = _to_timestamp(data.get("scraped_at"))
    stats = (data.get("num_holdings"), data.get("top_10_weight_pct"))

    columns = ", ".join(col for col, _ in _ETFS_COLUMNS)
    placeholders = ", ".join("%s" for _ in _ETFS_COLUMNS)
    update_set = ", ".join(f"{col} = EXCLUDED.{col}"
                          for col, _ in _ETFS_COLUMNS
                          if col not in ("isin", "language"))
    etfs_sql = (f"INSERT INTO etfs ({columns}) VALUES ({placeholders}) "
                f"ON CONFLICT (isin, language) DO UPDATE SET {update_set}")

    statement_map = (
        ("etf_holdings", "holding_name", "holdings"),
        ("etf_countries", "country_name", "countries"),
        ("etf_sectors", "sector_name", "sectors"),
    )

    try:
        pool = _get_pool()
        with pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(etfs_sql, _etfs_values(data))

                for table, name_col, list_key in statement_map:
                    cur.execute(
                        f"DELETE FROM {table} WHERE isin = %s AND language = %s",
                        (isin, language))
                    rows = [
                        (isin, language, rank, item.get("name"),
                         item.get("weight_pct"), scraped_at)
                        for rank, item in enumerate(data.get(list_key) or [], start=1)
                    ]
                    if rows:
                        cur.executemany(
                            f"INSERT INTO {table} "
                            f"(isin, language, rank, {name_col}, weight_pct, scraped_at) "
                            f"VALUES (%s, %s, %s, %s, %s, %s)",
                            rows)

                cur.execute(
                    "INSERT INTO scrape_history "
                    "(id, isin, language, scraped_at, num_holdings, top10_weight_pct) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    (uuid.uuid4().hex, isin, language, scraped_at,
                     stats[0], stats[1]))
        return 0
    except psycopg.Error as e:
        print(f"ERROR: PostgreSQL error while storing ETF data: {e}")
        return -1
    except Exception as e:
        print(f"ERROR: Unexpected error while storing ETF data: {e}")
        return -1


def get_etf(isin: str, language: str) -> Union[Dict, None, int]:
    """
    Read back the latest stored snapshot for (isin, language).

    Returns a dict with the same shape as getDataDict()'s output, None when
    the ISIN/language is not stored, or -1 on failure.
    """
    if not is_configured():
        _warn_missing_credentials()
        return 0

    isin = isin.upper()
    language = language.lower()

    try:
        pool = _get_pool()
        with pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM etfs WHERE isin = %s AND language = %s",
                    (isin, language))
                row = cur.fetchone()
                if not row:
                    return None

                cur.execute(
                    "SELECT holding_name, weight_pct FROM etf_holdings "
                    "WHERE isin = %s AND language = %s ORDER BY rank",
                    (isin, language))
                holdings = [
                    {"name": r["holding_name"], "weight_pct": r["weight_pct"]}
                    for r in cur.fetchall()
                ]

                cur.execute(
                    "SELECT country_name, weight_pct FROM etf_countries "
                    "WHERE isin = %s AND language = %s ORDER BY rank",
                    (isin, language))
                countries = [
                    {"name": r["country_name"], "weight_pct": r["weight_pct"]}
                    for r in cur.fetchall()
                ]

                cur.execute(
                    "SELECT sector_name, weight_pct FROM etf_sectors "
                    "WHERE isin = %s AND language = %s ORDER BY rank",
                    (isin, language))
                sectors = [
                    {"name": r["sector_name"], "weight_pct": r["weight_pct"]}
                    for r in cur.fetchall()
                ]
    except psycopg.Error as e:
        print(f"ERROR: PostgreSQL error while reading ETF data: {e}")
        return -1
    except Exception as e:
        print(f"ERROR: Unexpected error while reading ETF data: {e}")
        return -1

    return {
        "isin": row["isin"],
        "language": row["language"],
        "name": row["name"],
        "ticker": row["ticker"],
        "url": f"https://www.justetf.com/{row['language']}/etf-profile.html?isin={row['isin']}#overview",
        "num_holdings": row["num_holdings"],
        "top_10_weight_pct": row["top10_weight_pct"],
        "holdings": holdings,
        "countries": countries,
        "sectors": sectors,
        "general": {
            "index": row["index_name"],
            "investment_focus": row["investment_focus"],
            "fund_size": row["fund_size"],
            "ter": row["ter"],
            "replication": row["replication"],
            "legal_structure": row["legal_structure"],
            "strategy_risk": row["strategy_risk"],
            "sustainable": row["sustainable"],
            "fund_currency": row["fund_currency"],
            "currency_hedged": row["currency_hedged"],
            "volatility_1y": row["volatility_1y"],
            "launch_date": row["launch_date"],
            "distribution_policy": row["distribution_policy"],
            "fund_domicile": row["fund_domicile"],
            "fund_provider": row["fund_provider"],
        },
        "scraped_at": _to_iso_utc(row["scraped_at"]),
    }


def history(isin: str, language: Optional[str] = None) -> Union[List[Dict], None, int]:
    """
    Return the scrape_history rows for an ISIN (optionally filtered by
    language), newest first. Returns a list of dicts, None when no history
    exists, or -1 on failure.
    """
    if not is_configured():
        _warn_missing_credentials()
        return 0

    isin = isin.upper()
    if language:
        sql = ("SELECT id, isin, language, scraped_at, num_holdings, top10_weight_pct "
               "FROM scrape_history WHERE isin = %s AND language = %s "
               "ORDER BY scraped_at DESC")
        args: Tuple[Any, ...] = (isin, language.lower())
    else:
        sql = ("SELECT id, isin, language, scraped_at, num_holdings, top10_weight_pct "
               "FROM scrape_history WHERE isin = %s ORDER BY scraped_at DESC")
        args = (isin,)

    try:
        pool = _get_pool()
        with pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, args)
                rows = cur.fetchall()
    except psycopg.Error as e:
        print(f"ERROR: PostgreSQL error while reading scrape history: {e}")
        return -1
    except Exception as e:
        print(f"ERROR: Unexpected error while reading scrape history: {e}")
        return -1

    if not rows:
        return None
    for row in rows:
        row["scraped_at"] = _to_iso_utc(row.get("scraped_at"))
    return rows


# =============================================================================
# Self-test / demo (no network when credentials are missing)
# =============================================================================
if __name__ == "__main__":
    print(f".env file loaded: {load_dotenv() == 0}")
    print(f"PostgreSQL configured: {is_configured()}")
    if not is_configured():
        print("Set DATABASE_URL (or PGHOST) environment variables to use this module.")
        print("Example: see store_example.py for the end-to-end workflow.")
    else:
        if init_schema() == 0:
            print("Schema initialized OK (all tables exist)")
        close_pool()
