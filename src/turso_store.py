#!/usr/bin/env python3
"""
turso_store - persistence layer for scraped ETF data on Turso DB (libSQL)

Talks to the Turso HTTP API (SQL over HTTP, `POST {TURSO_URL}/v2/pipeline`)
using only the standard library (urllib) - no extra dependencies and no
ORM. Data sent/stored is the structured dict produced by
`JustETFScraper_modern.getDataDict()` / `data_models.normalise()`.

Credentials (read from environment variables only, never hardcoded):
- TURSO_URL    e.g. "https://mydb-xxxx.turso.io"
- TURSO_TOKEN  auth token (Bearer JWT, created with `turso db tokens create`)

They can be exported in the shell or kept in a `.env` file at the project
root (see `.env.example` for a template). On import this module picks up a
`.env` if present; variables already present in the environment are never
overridden (the real environment always wins).

Error contract (consistent with the scraper): the public functions print a
readable message and return -1 on failure, 0 on success, and skip gracefully
with a warning when the credentials are not configured.

Schema (tables):
- etfs            one row per (isin, language), upserted on every scrape
- etf_holdings    top 10 holdings,   keyed by (isin, language, rank)
- etf_countries   top 5 countries,   keyed by (isin, language, rank)
- etf_sectors     top 5 sectors,     keyed by (isin, language, rank)
- scrape_history  one row per scrape (historical trend analysis)
"""
import json
import os
import uuid
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from typing import Any, Dict, List, Optional, Tuple, Union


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
    Load credentials from a `.env` file into os.environ (existing variables
    are not overridden, so real environment variables always win).

    Search order for the file:
    1. explicit `path` argument
    2. `./.env`  (current working directory)
    3. `<project root>/.env`  (repository root, computed from this module)

    Returns 0 when a file was loaded (or no file found - persistence simply
    relies on TURSO_URL/TURSO_TOKEN), -1 on a file error. Credentials are
    never printed.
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

def is_configured() -> bool:
    """True when both TURSO_URL and TURSO_TOKEN are set."""
    return bool(os.environ.get("TURSO_URL") and os.environ.get("TURSO_TOKEN"))


def _warn_missing_credentials() -> None:
    print("WARNING: Turso credentials not configured "
          "(set TURSO_URL and TURSO_TOKEN); persistence skipped")


# =============================================================================
# HTTP plumbing
# =============================================================================

class _TursoStoreError(Exception):
    """Internal error wrapper: HTTP/network errors with a readable message."""


def _arg(value: Any) -> Dict:
    """Encode a Python value as a typed Hrana argument for the pipeline."""
    if value is None:
        return {"type": "null", "value": None}
    if isinstance(value, bool):
        return {"type": "integer", "value": int(value)}
    if isinstance(value, int):
        return {"type": "integer", "value": value}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    return {"type": "text", "value": str(value)}


def _pipeline(statements: List[Tuple[str, List[Any]]],
              use_baton: Optional[str] = None) -> Tuple[Any, List[Dict]]:
    """
    Execute a batch of statements through the Turso /v2/pipeline endpoint.

    statements: list of (sql, args) tuples
    Returns (baton, results): results[i] is the decoded result of statement i
    ({"cols": [...], "rows": [[...], ...], ...}).

    Retries once on transient network/HTTP errors before failing.
    """
    url = os.environ["TURSO_URL"].rstrip("/") + "/v2/pipeline"
    token = os.environ["TURSO_TOKEN"]
    body = json.dumps(_pipeline_body(statements, use_baton)).encode("utf-8")

    request = Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )

    last_error = None
    for attempt in range(2):  # retry once on transient errors
        try:
            with urlopen(request, timeout=30) as response:
                payload = json.loads(response.read().decode("utf-8"))
            return payload.get("baton"), _decode_results(payload)
        except (URLError, TimeoutError, ConnectionError) as e:
            last_error = _TursoStoreError(f"Turso network error: {e}")
        except HTTPError as e:
            try:
                detail = e.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                detail = ""
            if e.code in (429, 500, 502, 503, 504):
                last_error = _TursoStoreError(f"Turso transient HTTP error {e.code}: {detail}")
            else:
                raise _TursoStoreError(f"Turso HTTP error {e.code}: {detail}") from e

    raise last_error


def _pipeline_body(statements: List[Tuple[str, List[Any]]],
                   use_baton: Optional[str]) -> Dict:
    """Build the JSON body for a pipeline request."""
    body: Dict[str, Any] = {"requests": [], "baton": use_baton}
    for sql, args in statements:
        stmt: Dict[str, Any] = {"sql": sql}
        if args:
            stmt["args"] = [_arg(a) for a in args]
        body["requests"].append({"type": "execute", "stmt": stmt})
    body["requests"].append({"type": "close"})
    return body


def _decode_results(payload: Dict) -> List[Dict]:
    """Decode pipeline results into [{'cols', 'rows', ...}, ...].

    Raises _TursoStoreError on the first statement-level error.
    """
    results = []
    for i, result in enumerate(payload.get("results", [])):
        if result.get("type") == "error" or "error" in result:
            message = result.get("error", {}).get("message", str(result))
            raise _TursoStoreError(f"Turso statement {i} failed: {message}")
        inner = result.get("response", {}).get("result", {})
        rows = []
        # rows is a list of rows; each row is a list of typed values
        for row in inner.get("rows", []):
            rows.append([_decode_value(v) for v in row])
        cols = [col.get("name") if isinstance(col, dict) else col
                for col in inner.get("cols", [])]
        results.append({"cols": cols, "rows": rows,
                        "affected_row_count": inner.get("affected_row_count")})
    return results


def _decode_value(typed: Any) -> Any:
    """Decode a typed Hrana value {'type': ..., 'value': ...} to a Python value."""
    if not isinstance(typed, dict):
        return typed
    if typed.get("type") == "blob":
        return typed.get("base64")
    return typed.get("value")


def _rows_to_dicts(cols: List, rows: List[List]) -> List[Dict]:
    """Zip decoded rows with column names into plain dicts."""
    return [dict(zip(cols, row)) for row in rows]


# =============================================================================
# Schema (from docs/implementation-plan.md)
# =============================================================================

_SCHEMA_STATEMENTS = [
    """CREATE TABLE IF NOT EXISTS etfs (
        isin              TEXT NOT NULL,
        language          TEXT NOT NULL,
        name              TEXT,
        ticker            TEXT,
        num_holdings      INTEGER,
        top10_weight_pct  REAL,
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
        scraped_at        TEXT NOT NULL,
        PRIMARY KEY (isin, language)
    )""",
    """CREATE TABLE IF NOT EXISTS etf_holdings (
        isin          TEXT NOT NULL,
        language      TEXT NOT NULL,
        rank          INTEGER NOT NULL,
        holding_name  TEXT NOT NULL,
        weight_pct    REAL,
        scraped_at    TEXT NOT NULL,
        PRIMARY KEY (isin, language, rank)
    )""",
    """CREATE TABLE IF NOT EXISTS etf_countries (
        isin          TEXT NOT NULL,
        language      TEXT NOT NULL,
        rank          INTEGER NOT NULL,
        country_name  TEXT NOT NULL,
        weight_pct    REAL,
        scraped_at    TEXT NOT NULL,
        PRIMARY KEY (isin, language, rank)
    )""",
    """CREATE TABLE IF NOT EXISTS etf_sectors (
        isin          TEXT NOT NULL,
        language      TEXT NOT NULL,
        rank          INTEGER NOT NULL,
        sector_name   TEXT NOT NULL,
        weight_pct    REAL,
        scraped_at    TEXT NOT NULL,
        PRIMARY KEY (isin, language, rank)
    )""",
    """CREATE TABLE IF NOT EXISTS scrape_history (
        id            TEXT PRIMARY KEY,
        isin          TEXT NOT NULL,
        language      TEXT NOT NULL,
        scraped_at    TEXT NOT NULL,
        num_holdings  INTEGER,
        top10_weight_pct REAL
    )""",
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
        _pipeline([(sql, []) for sql in _SCHEMA_STATEMENTS])
        return 0
    except _TursoStoreError as e:
        print(f"ERROR: {e}")
        return -1
    except Exception as e:
        print(f"ERROR: Unexpected error while initializing Turso schema: {e}")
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
            values.append((data.get("general") or {}).get(key))
        else:
            values.append(data.get(source))
    return values


def store_etf(data: Dict) -> int:
    """
    Persist one structured ETF data dict produced by getDataDict()/normalise().

    One scrape -> one pipeline batch:
    - upsert into `etfs` (INSERT ... ON CONFLICT DO UPDATE)
    - delete + reinsert holdings/countries/sectors rows for (isin, language)
    - append one row to `scrape_history`

    Returns 0 on success, 0 (skipped, with a warning) when credentials are
    missing, -1 on failure.
    """
    if not is_configured():
        _warn_missing_credentials()
        return 0

    if not isinstance(data, dict) or not data.get("isin") or not data.get("language"):
        print("ERROR: store_etf requires a dict with at least 'isin' and 'language'")
        return -1

    isin = str(data["isin"])
    language = str(data["language"])
    stats = (data.get("num_holdings"), data.get("top_10_weight_pct"))

    columns = ", ".join(col for col, _ in _ETFS_COLUMNS)
    placeholders = ", ".join("?" for _ in _ETFS_COLUMNS)
    update_set = ", ".join(f"{col} = excluded.{col}"
                          for col, _ in _ETFS_COLUMNS
                          if col not in ("isin", "language"))
    etfs_sql = (f"INSERT INTO etfs ({columns}) VALUES ({placeholders}) "
                f"ON CONFLICT (isin, language) DO UPDATE SET {update_set}")

    statements: List[Tuple[str, List[Any]]] = []
    statements.append((etfs_sql, _etfs_values(data)))

    statement_map = (
        ("etf_holdings", "holding_name", "holdings"),
        ("etf_countries", "country_name", "countries"),
        ("etf_sectors", "sector_name", "sectors"),
    )
    for table, name_col, list_key in statement_map:
        statements.append((f"DELETE FROM {table} WHERE isin = ? AND language = ?",
                           [isin, language]))
        for rank, item in enumerate(data.get(list_key) or [], start=1):
            statements.append(
                (f"INSERT INTO {table} (isin, language, rank, {name_col}, weight_pct, scraped_at) "
                 f"VALUES (?, ?, ?, ?, ?, ?)",
                 [isin, language, rank, item.get("name"), item.get("weight_pct"),
                  data.get("scraped_at")]))

    statements.append(
        ("INSERT INTO scrape_history (id, isin, language, scraped_at, num_holdings, top10_weight_pct) "
         "VALUES (?, ?, ?, ?, ?, ?)",
         [uuid.uuid4().hex, isin, language, data.get("scraped_at"), stats[0], stats[1]]))

    try:
        _pipeline(statements)
        return 0
    except _TursoStoreError as e:
        print(f"ERROR: {e}")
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
    requests: List[Tuple[str, List[Any]]] = [
        ("SELECT * FROM etfs WHERE isin = ? AND language = ?", [isin, language]),
        ("SELECT holding_name, weight_pct FROM etf_holdings WHERE isin = ? AND language = ? ORDER BY rank",
         [isin, language]),
        ("SELECT country_name, weight_pct FROM etf_countries WHERE isin = ? AND language = ? ORDER BY rank",
         [isin, language]),
        ("SELECT sector_name, weight_pct FROM etf_sectors WHERE isin = ? AND language = ? ORDER BY rank",
         [isin, language]),
    ]

    try:
        _, results = _pipeline(requests)
    except _TursoStoreError as e:
        print(f"ERROR: {e}")
        return -1
    except Exception as e:
        print(f"ERROR: Unexpected error while reading ETF data: {e}")
        return -1

    etf_rows = _rows_to_dicts(results[0]["cols"], results[0]["rows"])
    if not etf_rows:
        return None
    row = etf_rows[0]

    holdings = [{"name": r["holding_name"], "weight_pct": r["weight_pct"]}
                for r in _rows_to_dicts(results[1]["cols"], results[1]["rows"])]
    countries = [{"name": r["country_name"], "weight_pct": r["weight_pct"]}
                 for r in _rows_to_dicts(results[2]["cols"], results[2]["rows"])]
    sectors = [{"name": r["sector_name"], "weight_pct": r["weight_pct"]}
               for r in _rows_to_dicts(results[3]["cols"], results[3]["rows"])]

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
        "scraped_at": row["scraped_at"],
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
               "FROM scrape_history WHERE isin = ? AND language = ? ORDER BY scraped_at DESC")
        args: List[Any] = [isin, language.lower()]
    else:
        sql = ("SELECT id, isin, language, scraped_at, num_holdings, top10_weight_pct "
               "FROM scrape_history WHERE isin = ? ORDER BY scraped_at DESC")
        args = [isin]

    try:
        _, results = _pipeline([(sql, args)])
    except _TursoStoreError as e:
        print(f"ERROR: {e}")
        return -1
    except Exception as e:
        print(f"ERROR: Unexpected error while reading scrape history: {e}")
        return -1

    rows = _rows_to_dicts(results[0]["cols"], results[0]["rows"])
    return rows or None


# =============================================================================
# Self-test / demo (no network when credentials are missing)
# =============================================================================
if __name__ == "__main__":
    print(f".env file loaded: {load_dotenv() == 0}")
    print(f"Turso configured: {is_configured()}")
    if not is_configured():
        print("Set TURSO_URL and TURSO_TOKEN environment variables to use this module.")
        print("Example: see store_example.py for the end-to-end workflow.")
    else:
        if init_schema() == 0:
            print("Schema initialized OK (all tables exist)")
