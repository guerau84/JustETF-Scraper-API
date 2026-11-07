import copy
import os
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

# Never let the test suite touch a real PostgreSQL database, even if a
# developer has a `.env` file with credentials in the project root.
os.environ["DATABASE_URL"] = ""
for _pg_var in ("PGHOST", "PGPORT", "PGUSER", "PGPASSWORD", "PGDATABASE",
                "PGSSLMODE", "PGSSLROOTCERT"):
    os.environ[_pg_var] = ""
os.environ.setdefault("ETF_API_RATE_LIMIT", "1000")


SAMPLE_HTML = """<html><head>
<title>Test ETF | TST | IE00B4L5Y983</title>
</head><body>
<table>
  <tr>
    <td><a data-testid="tl_etf-holdings_top-holdings_link_name"><span>NVIDIA Corp.</span></a></td>
    <td data-testid="tl_etf-holdings_top-holdings_value_percentage">5,79%</td>
  </tr>
  <tr>
    <td><a data-testid="tl_etf-holdings_top-holdings_link_name">Apple Inc.</a></td>
    <td data-testid="tl_etf-holdings_top-holdings_value_percentage">4,50%</td>
  </tr>
  <tr><td data-testid="tl_etf-holdings_top-holdings_weight">27,78%</td></tr>
  <tr><td data-testid="tl_etf-holdings_top-holdings_count">su 1.249</td></tr>
  <tr>
    <td data-testid="tl_etf-holdings_countries_value_name">Italia</td>
    <td data-testid="tl_etf-holdings_countries_value_percentage">10,00%</td>
  </tr>
  <tr>
    <td data-testid="tl_etf-holdings_sectors_value_name">Tecnologia</td>
    <td data-testid="tl_etf-holdings_sectors_value_percentage">20,00%</td>
  </tr>
  <tr><td data-testid="tl_etf-basics_value_index-name">Indice MSCI</td></tr>
  <tr>
    <td data-testid="etf-basics_label_fund-size">Dimensione del fondo</td>
    <td>EUR 100 m</td>
  </tr>
</table>
</body></html>"""


SAMPLE_DATA = {
    "isin": "IE00B4L5Y983",
    "language": "en",
    "name": "Test ETF",
    "ticker": "TST",
    "url": "https://www.justetf.com/en/etf-profile.html?isin=IE00B4L5Y983#overview",
    "num_holdings": 1249,
    "top_10_weight_pct": 27.78,
    "holdings": [
        {"name": "NVIDIA Corp.", "weight_pct": 5.79},
        {"name": "Apple Inc.", "weight_pct": 4.5},
    ],
    "countries": [{"name": "United States", "weight_pct": 10.0}],
    "sectors": [{"name": "Technology", "weight_pct": 20.0}],
    "general": {
        "index": "MSCI World",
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
        "volatility_3y": None,
        "volatility_5y": None,
        "launch_date": "2009-01-01",
        "distribution_policy": "Accumulating",
        "distribution_frequency": None,
        "fund_domicile": "Ireland",
        "fund_provider": "iShares",
    },
    "scraped_at": "2026-11-07T10:00:00Z",
}


@pytest.fixture
def sample_data():
    return copy.deepcopy(SAMPLE_DATA)


@pytest.fixture
def sample_html():
    return SAMPLE_HTML


@pytest.fixture(autouse=True)
def reset_state():
    """Isolate every test: empty caches, no database by default.

    The empty DATABASE_URL / PG* variables set at import time make
    `db_store.is_configured()` return False, so no test can reach a real
    database even if the developer has a `.env` file in the project root.
    """
    import JustETFScraper_modern as scraper

    scraper.clear_cache()
    yield
    scraper.clear_cache()


@pytest.fixture
def client():
    import api
    from fastapi.testclient import TestClient

    with TestClient(api.create_app()) as test_client:
        yield test_client
