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


# Trimmed copies of the "Popular ETFs and stocks" section of the JustETF home
# page (https://www.justetf.com/{en,it}/, checked 2026-12-23). Each fixture has
# the ETF table followed by the stocks table, no data-testid anywhere, and
# `etf-profile.html?isin=` links only in the ETF table.
POPULAR_HTML_EN = """<html><body>
<div class="jumbotron">
  <div class="container-xxl">
    <div class="main-title">
      <h2>Popular ETFs and stocks</h2>
      <p class="lead">Frequently searched by users</p>
    </div>
    <div class="row row-gap-7">
      <div class="col-lg-6">
        <div class="table-responsive mb-s">
          <table class="table table-hover">
            <thead class="headers-balanced-xl">
              <tr>
                <th><span>Fund name</span></th>
                <th class="text-end"><span>Fund size (in m &euro;)</span></th>
                <th class="text-end"><span>TER p.a.</span></th>
                <th class="text-end"><span>1Y in %</span></th>
              </tr>
            </thead>
            <tr onclick="event.target.nodeName !== 'A' &amp;&amp; this.querySelector('a').click();">
              <td><a href="/en/etf-profile.html?isin=IE00B4L5Y983" class="text-decoration-underline">iShares Core MSCI World UCITS ETF USD (Acc)</a></td>
              <td class="text-end"> 131,982 </td>
              <td class="text-end">0.20% </td>
              <td class="text-end"><span class="color_num">17.06%</span></td>
            </tr>
            <tr onclick="event.target.nodeName !== 'A' &amp;&amp; this.querySelector('a').click();">
              <td><a href="/en/etf-profile.html?isin=IE00B5BMR087" class="text-decoration-underline">iShares Core S&amp;P 500 UCITS ETF USD (Acc)</a></td>
              <td class="text-end"> 144,207 </td>
              <td class="text-end">0.07% </td>
              <td class="text-end"><span class="color_num">17.59%</span></td>
            </tr>
            <tr onclick="event.target.nodeName !== 'A' &amp;&amp; this.querySelector('a').click();">
              <td><a href="/en/etf-profile.html?isin=IE00BK5BQT80" class="text-decoration-underline">Vanguard FTSE All-World UCITS ETF (USD) Accumulating</a></td>
              <td class="text-end"> 61,557 </td>
              <td class="text-end">0.14% </td>
              <td class="text-end"><span class="color_num">17.10%</span></td>
            </tr>
            <tr onclick="event.target.nodeName !== 'A' &amp;&amp; this.querySelector('a').click();">
              <td><a href="/en/etf-profile.html?isin=IE00B579F325" class="text-decoration-underline">Invesco Physical Gold ETC</a></td>
              <td class="text-end"> 23,898 </td>
              <td class="text-end">0.12% </td>
              <td class="text-end"><span class="color_num">-10.83%</span></td>
            </tr>
            <tr onclick="event.target.nodeName !== 'A' &amp;&amp; this.querySelector('a').click();">
              <td><a href="/en/etf-profile.html?isin=DE000A27Z304" class="text-decoration-underline">Bitwise Physical Bitcoin ETP</a></td>
              <td class="text-end"> 455 </td>
              <td class="text-end">2.00% </td>
              <td class="text-end"><span class="color_num">-45.74%</span></td>
            </tr>
          </table>
        </div>
        <p class="mb-0"><a href="/en/search.html?search=ETFS" class="arrow-link secondary">ETF Screener</a></p>
      </div>
      <div class="col-lg-6">
        <div class="table-responsive mb-s">
          <table class="table table-hover">
            <thead class="headers-balanced-xl">
              <tr>
                <th><span>Stock</span></th>
                <th class="text-end"><span>Market cap (in m &euro;)</span></th>
                <th><span>Sector</span></th>
                <th class="text-end"><span>1Y in %</span></th>
              </tr>
            </thead>
            <tr onclick="event.target.nodeName !== 'A' &amp;&amp; this.querySelector('a').click();">
              <td><a href="/en/stock-profiles/US67066G1040" class="text-decoration-underline">NVIDIA Corp.</a></td>
              <td class="text-end"> 3,169,820 </td>
              <td>Technology</td>
              <td class="text-end"><span class="color_num">-18.73%</span></td>
            </tr>
            <tr onclick="event.target.nodeName !== 'A' &amp;&amp; this.querySelector('a').click();">
              <td><a href="/en/stock-profiles/US0378331005" class="text-decoration-underline">Apple</a></td>
              <td class="text-end"> 4,641,098 </td>
              <td>Technology</td>
              <td class="text-end"><span class="color_num">+38.90%</span></td>
            </tr>
            <tr onclick="event.target.nodeName !== 'A' &amp;&amp; this.querySelector('a').click();">
              <td><a href="/en/stock-profiles/US5949181045" class="text-decoration-underline">Microsoft Corp</a></td>
              <td class="text-end"> 3,181,288 </td>
              <td>Technology</td>
              <td class="text-end"><span class="color_num">+3.99%</span></td>
            </tr>
          </table>
        </div>
        <p class="mb-0"><a href="/en/search.html?search=STOCKS" class="arrow-link secondary">Stock search</a></p>
      </div>
    </div>
  </div>
</div>
</body></html>"""


POPULAR_HTML_IT = """<html><body>
<div class="jumbotron">
  <div class="container-xxl">
    <div class="main-title">
      <h2>ETF e azioni pi&ugrave; popolari</h2>
      <p class="lead">Ricercati pi&ugrave; spesso dagli utenti</p>
    </div>
    <div class="row row-gap-7">
      <div class="col-lg-6">
        <div class="table-responsive mb-s">
          <table class="table table-hover">
            <thead class="headers-balanced-xl">
              <tr>
                <th><span>Nome del Fondo</span></th>
                <th class="text-end"><span>Dim. del fondo (in mln &euro;)</span></th>
                <th class="text-end"><span>TER p.a.</span></th>
                <th class="text-end"><span>1A in %</span></th>
              </tr>
            </thead>
            <tr onclick="event.target.nodeName !== 'A' &amp;&amp; this.querySelector('a').click();">
              <td><a href="/it/etf-profile.html?isin=IE00B4L5Y983" class="text-decoration-underline">iShares Core MSCI World UCITS ETF USD (Acc)</a></td>
              <td class="text-end"> 131.982 </td>
              <td class="text-end">0,20% </td>
              <td class="text-end"><span class="color_num">17,06%</span></td>
            </tr>
            <tr onclick="event.target.nodeName !== 'A' &amp;&amp; this.querySelector('a').click();">
              <td><a href="/it/etf-profile.html?isin=IE00B5BMR087" class="text-decoration-underline">iShares Core S&amp;P 500 UCITS ETF USD (Acc)</a></td>
              <td class="text-end"> 144.207 </td>
              <td class="text-end">0,07% </td>
              <td class="text-end"><span class="color_num">17,59%</span></td>
            </tr>
            <tr onclick="event.target.nodeName !== 'A' &amp;&amp; this.querySelector('a').click();">
              <td><a href="/it/etf-profile.html?isin=IE00BK5BQT80" class="text-decoration-underline">Vanguard FTSE All-World UCITS ETF (USD) Accumulating</a></td>
              <td class="text-end"> 61.557 </td>
              <td class="text-end">0,14% </td>
              <td class="text-end"><span class="color_num">17,10%</span></td>
            </tr>
            <tr onclick="event.target.nodeName !== 'A' &amp;&amp; this.querySelector('a').click();">
              <td><a href="/it/etf-profile.html?isin=IE00B579F325" class="text-decoration-underline">Invesco Physical Gold ETC</a></td>
              <td class="text-end"> 23.898 </td>
              <td class="text-end">0,12% </td>
              <td class="text-end"><span class="color_num">-10,83%</span></td>
            </tr>
            <tr onclick="event.target.nodeName !== 'A' &amp;&amp; this.querySelector('a').click();">
              <td><a href="/it/etf-profile.html?isin=DE000A27Z304" class="text-decoration-underline">Bitwise Physical Bitcoin ETP</a></td>
              <td class="text-end"> 455 </td>
              <td class="text-end">2,00% </td>
              <td class="text-end"><span class="color_num">-45,74%</span></td>
            </tr>
          </table>
        </div>
        <p class="mb-0"><a href="/it/search.html?search=ETFS" class="arrow-link secondary">Ricerca ETF</a></p>
      </div>
      <div class="col-lg-6">
        <div class="table-responsive mb-s">
          <table class="table table-hover">
            <thead class="headers-balanced-xl">
              <tr>
                <th><span>Azione</span></th>
                <th class="text-end"><span>Capitalizzazione (in mln &euro;)</span></th>
                <th><span>Settore</span></th>
                <th class="text-end"><span>1A in %</span></th>
              </tr>
            </thead>
            <tr onclick="event.target.nodeName !== 'A' &amp;&amp; this.querySelector('a').click();">
              <td><a href="/it/stock-profiles/US67066G1040" class="text-decoration-underline">NVIDIA Corp.</a></td>
              <td class="text-end"> 3.169.820 </td>
              <td>Tecnologia</td>
              <td class="text-end"><span class="color_num">-18,73%</span></td>
            </tr>
            <tr onclick="event.target.nodeName !== 'A' &amp;&amp; this.querySelector('a').click();">
              <td><a href="/it/stock-profiles/US0378331005" class="text-decoration-underline">Apple</a></td>
              <td class="text-end"> 4.641.098 </td>
              <td>Tecnologia</td>
              <td class="text-end"><span class="color_num">+38,90%</span></td>
            </tr>
            <tr onclick="event.target.nodeName !== 'A' &amp;&amp; this.querySelector('a').click();">
              <td><a href="/it/stock-profiles/US5949181045" class="text-decoration-underline">Microsoft Corp</a></td>
              <td class="text-end"> 3.181.288 </td>
              <td>Tecnologia</td>
              <td class="text-end"><span class="color_num">+3,99%</span></td>
            </tr>
          </table>
        </div>
        <p class="mb-0"><a href="/it/search.html?search=STOCKS" class="arrow-link secondary">Ricerca di azioni</a></p>
      </div>
    </div>
  </div>
</div>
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


@pytest.fixture
def popular_html_en():
    return POPULAR_HTML_EN


@pytest.fixture
def popular_html_it():
    return POPULAR_HTML_IT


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
