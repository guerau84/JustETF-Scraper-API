"""Network-free tests for src/postgres_store.py (fake pool/cursor).

Every test that exercises the store replaces the real connection pool with an
in-memory fake, so no PostgreSQL server is required. An optional integration
test runs only when POSTGRES_TEST_DATABASE_URL is set.
"""
import os
import uuid
from datetime import datetime, timezone

import psycopg
import pytest

import postgres_store


# =============================================================================
# Fake psycopg pool / connection / cursor
# =============================================================================

class FakeCursor:
    def __init__(self, pool):
        self.pool = pool
        self._rows = []

    def execute(self, sql, params=None):
        self.pool.statements.append((sql, params))
        normalized = " ".join(sql.split())
        if normalized.startswith("SELECT * FROM etfs"):
            self._rows = list(self.pool.etf_rows)
        elif "FROM etf_holdings" in normalized:
            self._rows = list(self.pool.holding_rows)
        elif "FROM etf_countries" in normalized:
            self._rows = list(self.pool.country_rows)
        elif "FROM etf_sectors" in normalized:
            self._rows = list(self.pool.sector_rows)
        elif "FROM scrape_history" in normalized:
            self._rows = list(self.pool.history_rows)
        else:
            self._rows = []

    def executemany(self, sql, rows):
        rows = list(rows)
        self.pool.executemany_calls.append((sql, rows))
        self.pool.statements.append((sql, rows))

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeConnection:
    def __init__(self, pool):
        self.pool = pool

    def cursor(self):
        return FakeCursor(self.pool)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.pool.commits += 1
        return False


class FakePool:
    def __init__(self):
        self.connections = 0
        self.commits = 0
        self.statements = []
        self.executemany_calls = []
        self.etf_rows = []
        self.holding_rows = []
        self.country_rows = []
        self.sector_rows = []
        self.history_rows = []

    def connection(self):
        self.connections += 1
        return FakeConnection(self)


@pytest.fixture
def fake_pool(monkeypatch):
    pool = FakePool()
    monkeypatch.setattr(postgres_store, "is_configured", lambda: True)
    monkeypatch.setattr(postgres_store, "_get_pool", lambda: pool)
    return pool


def _etf_row(**overrides):
    row = {
        "isin": "IE00B4L5Y983",
        "language": "en",
        "name": "Test ETF",
        "ticker": "TST",
        "num_holdings": 1249,
        "top10_weight_pct": 27.78,
        "index_name": "MSCI World",
        "investment_focus": "Equity, World",
        "fund_size": "EUR 100 m",
        "ter": "0.20% p.a.",
        "replication": "Optimized sampling",
        "legal_structure": "UCITS",
        "strategy_risk": "Low",
        "sustainable": "Yes",
        "fund_currency": "USD",
        "currency_hedged": "No",
        "volatility_1y": "10.00%",
        "launch_date": "2009-01-01",
        "distribution_policy": "Accumulating",
        "fund_domicile": "Ireland",
        "fund_provider": "iShares",
        "scraped_at": datetime(2026, 11, 7, 10, 0, 0, tzinfo=timezone.utc),
    }
    row.update(overrides)
    return row


# =============================================================================
# Configuration
# =============================================================================

def test_is_configured_with_database_url(monkeypatch):
    monkeypatch.delenv("PGHOST", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@h:5432/db")
    assert postgres_store.is_configured() is True


def test_is_configured_with_pghost(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("PGHOST", "db.example.com")
    assert postgres_store.is_configured() is True


def test_is_not_configured_without_credentials(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("PGHOST", raising=False)
    assert postgres_store.is_configured() is False


def test_conninfo_defaults_to_sslmode_require(monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL", "postgres://avnadmin:pw@db.example.com:1234/defaultdb")
    monkeypatch.delenv("PGSSLMODE", raising=False)
    monkeypatch.delenv("PGSSLROOTCERT", raising=False)

    params = postgres_store.conninfo_to_dict(postgres_store._conninfo())

    assert params["sslmode"] == "require"
    assert params["host"] == "db.example.com"
    assert params["dbname"] == "defaultdb"


def test_conninfo_keeps_explicit_sslmode(monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgres://avnadmin:pw@db.example.com:1234/defaultdb?sslmode=verify-full")
    monkeypatch.delenv("PGSSLMODE", raising=False)
    monkeypatch.delenv("PGSSLROOTCERT", raising=False)

    params = postgres_store.conninfo_to_dict(postgres_store._conninfo())

    assert params["sslmode"] == "verify-full"


def test_conninfo_from_libpq_variables(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("PGHOST", "db.example.com")
    monkeypatch.setenv("PGPORT", "1234")
    monkeypatch.setenv("PGUSER", "avnadmin")
    monkeypatch.setenv("PGPASSWORD", "secret")
    monkeypatch.setenv("PGDATABASE", "defaultdb")
    monkeypatch.setenv("PGSSLMODE", "verify-full")
    monkeypatch.setenv("PGSSLROOTCERT", "ca.pem")

    params = postgres_store.conninfo_to_dict(postgres_store._conninfo())

    assert params == {
        "host": "db.example.com",
        "port": "1234",
        "user": "avnadmin",
        "password": "secret",
        "dbname": "defaultdb",
        "sslmode": "verify-full",
        "sslrootcert": "ca.pem",
    }


# =============================================================================
# init_schema
# =============================================================================

def test_init_schema_creates_tables_and_indexes(fake_pool):
    assert postgres_store.init_schema() == 0

    sql = [statement for statement, _ in fake_pool.statements]
    assert sum("CREATE TABLE IF NOT EXISTS" in s for s in sql) == 5
    assert sum("CREATE INDEX IF NOT EXISTS" in s for s in sql) == 2
    assert sum("TIMESTAMPTZ" in s for s in sql) >= 5
    assert fake_pool.commits == 1


def test_init_schema_skips_when_not_configured(monkeypatch, capsys):
    monkeypatch.setattr(postgres_store, "is_configured", lambda: False)

    assert postgres_store.init_schema() == 0
    assert "persistence skipped" in capsys.readouterr().out


# =============================================================================
# store_etf
# =============================================================================

def test_store_etf_writes_upsert_related_rows_and_history(fake_pool, sample_data):
    assert postgres_store.store_etf(sample_data) == 0
    assert fake_pool.commits == 1

    upserts = [(s, p) for s, p in fake_pool.statements
               if "INSERT INTO etfs" in s]
    assert len(upserts) == 1
    sql, params = upserts[0]
    assert "ON CONFLICT (isin, language) DO UPDATE SET" in sql
    assert "name = EXCLUDED.name" in sql
    assert "%s" in sql and "?" not in sql
    assert params[0] == "IE00B4L5Y983"
    assert params[1] == "en"
    # scraped_at is converted to a timezone-aware datetime for TIMESTAMPTZ.
    scraped_at = params[-1]
    assert isinstance(scraped_at, datetime)
    assert scraped_at.tzinfo is not None
    assert scraped_at.isoformat().startswith("2026-11-07T10:00:00")

    deletes = [s for s, _ in fake_pool.statements if s.startswith("DELETE FROM")]
    assert len(deletes) == 3

    assert len(fake_pool.executemany_calls) == 3
    holding_sql, holding_rows = fake_pool.executemany_calls[0]
    assert "INSERT INTO etf_holdings" in holding_sql
    assert holding_rows == [
        ("IE00B4L5Y983", "en", 1, "NVIDIA Corp.", 5.79, scraped_at),
        ("IE00B4L5Y983", "en", 2, "Apple Inc.", 4.5, scraped_at),
    ]

    history_inserts = [(s, p) for s, p in fake_pool.statements
                       if "INSERT INTO scrape_history" in s]
    assert len(history_inserts) == 1
    _, history_params = history_inserts[0]
    assert len(history_params[0]) == 32  # uuid4 hex
    assert history_params[1:] == (
        "IE00B4L5Y983", "en", scraped_at, 1249, 27.78)


def test_store_etf_without_related_rows(fake_pool, sample_data):
    sample_data["holdings"] = []
    sample_data["countries"] = []
    sample_data["sectors"] = []

    assert postgres_store.store_etf(sample_data) == 0
    assert fake_pool.executemany_calls == []
    assert any("INSERT INTO scrape_history" in s
               for s, _ in fake_pool.statements)


def test_store_etf_rejects_invalid_data(fake_pool):
    assert postgres_store.store_etf({"isin": "", "language": "en"}) == -1
    assert fake_pool.connections == 0


def test_store_etf_returns_minus_one_on_database_error(monkeypatch, sample_data):
    monkeypatch.setattr(postgres_store, "is_configured", lambda: True)

    def boom():
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(postgres_store, "_get_pool", boom)

    assert postgres_store.store_etf(sample_data) == -1


# =============================================================================
# get_etf
# =============================================================================

def test_get_etf_returns_api_shape(fake_pool):
    fake_pool.etf_rows = [_etf_row()]
    fake_pool.holding_rows = [
        {"holding_name": "NVIDIA Corp.", "weight_pct": 5.79},
        {"holding_name": "Apple Inc.", "weight_pct": 4.5},
    ]
    fake_pool.country_rows = [{"country_name": "United States", "weight_pct": 70.8}]
    fake_pool.sector_rows = [{"sector_name": "Technology", "weight_pct": 37.7}]

    result = postgres_store.get_etf("ie00b4l5y983", "EN")

    assert result["isin"] == "IE00B4L5Y983"
    assert result["language"] == "en"
    assert result["url"] == (
        "https://www.justetf.com/en/etf-profile.html?isin=IE00B4L5Y983#overview")
    assert result["top_10_weight_pct"] == 27.78
    assert result["holdings"] == [
        {"name": "NVIDIA Corp.", "weight_pct": 5.79},
        {"name": "Apple Inc.", "weight_pct": 4.5},
    ]
    assert result["countries"] == [{"name": "United States", "weight_pct": 70.8}]
    assert result["sectors"] == [{"name": "Technology", "weight_pct": 37.7}]
    assert result["general"]["index"] == "MSCI World"
    assert result["general"]["fund_provider"] == "iShares"
    # TIMESTAMPTZ -> ISO-8601 `...Z` (the JSON contract does not change).
    assert result["scraped_at"] == "2026-11-07T10:00:00Z"

    first_sql, first_params = fake_pool.statements[0]
    assert "FROM etfs WHERE isin = %s AND language = %s" in first_sql
    assert first_params == ("IE00B4L5Y983", "en")


def test_get_etf_returns_none_when_missing(fake_pool):
    fake_pool.etf_rows = []

    assert postgres_store.get_etf("IE00B4L5Y983", "en") is None


def test_get_etf_skips_when_not_configured(monkeypatch, capsys):
    monkeypatch.setattr(postgres_store, "is_configured", lambda: False)

    assert postgres_store.get_etf("IE00B4L5Y983", "en") == 0
    assert "persistence skipped" in capsys.readouterr().out


# =============================================================================
# history
# =============================================================================

def test_history_converts_timestamps_and_filters_language(fake_pool):
    fake_pool.history_rows = [{
        "id": "abc",
        "isin": "IE00B4L5Y983",
        "language": "en",
        "scraped_at": datetime(2026, 11, 7, 10, 0, 0, tzinfo=timezone.utc),
        "num_holdings": 1249,
        "top10_weight_pct": 27.78,
    }]

    rows = postgres_store.history("ie00b4l5y983", "en")

    assert rows[0]["scraped_at"] == "2026-11-07T10:00:00Z"
    assert rows[0]["num_holdings"] == 1249
    sql, params = fake_pool.statements[0]
    assert "WHERE isin = %s AND language = %s" in sql
    assert "ORDER BY scraped_at DESC" in sql
    assert params == ("IE00B4L5Y983", "en")


def test_history_without_language(fake_pool):
    fake_pool.history_rows = []

    assert postgres_store.history("IE00B4L5Y983") is None
    sql, params = fake_pool.statements[0]
    assert "WHERE isin = %s ORDER BY scraped_at DESC" in sql
    assert params == ("IE00B4L5Y983",)


# =============================================================================
# Pool lifecycle
# =============================================================================

def test_close_pool_is_idempotent(monkeypatch):
    closed = []

    class ClosablePool:
        def close(self):
            closed.append(True)

    monkeypatch.setattr(postgres_store, "_pool", ClosablePool())

    assert postgres_store.close_pool() == 0
    assert closed == [True]
    assert postgres_store._pool is None
    # Nothing left to close: still a success.
    assert postgres_store.close_pool() == 0


# =============================================================================
# Optional integration test (real PostgreSQL, opt-in)
# =============================================================================

_INTEGRATION_DSN = os.environ.get("POSTGRES_TEST_DATABASE_URL")


@pytest.mark.skipif(
    not _INTEGRATION_DSN,
    reason="POSTGRES_TEST_DATABASE_URL not set; skipping real PostgreSQL test")
def test_integration_store_and_read(monkeypatch, sample_data):
    unique_isin = "IE" + uuid.uuid4().hex[:10].upper()
    monkeypatch.setenv("DATABASE_URL", _INTEGRATION_DSN)
    monkeypatch.setattr(postgres_store, "_pool", None)

    data = dict(sample_data, isin=unique_isin)
    try:
        assert postgres_store.init_schema() == 0
        assert postgres_store.store_etf(data) == 0

        stored = postgres_store.get_etf(unique_isin, "en")
        assert isinstance(stored, dict)
        assert stored["isin"] == unique_isin
        assert stored["scraped_at"] == data["scraped_at"]
        assert stored["holdings"] == data["holdings"]

        rows = postgres_store.history(unique_isin, "en")
        assert isinstance(rows, list) and rows
        assert rows[0]["scraped_at"] == data["scraped_at"]
    finally:
        pool = postgres_store._get_pool()
        with pool.connection() as conn:
            with conn.cursor() as cur:
                for table in ("etf_holdings", "etf_countries",
                              "etf_sectors", "scrape_history", "etfs"):
                    cur.execute(
                        f"DELETE FROM {table} WHERE isin = %s", (unique_isin,))
        postgres_store.close_pool()
