"""Tests for the popular-ETFs home page feature (no network)."""
import time
import urllib.error

import pytest

import api_service
import JustETFScraper_modern as scraper
from data_models import normalise_popular


# =============================================================================
# Fixtures sanity
# =============================================================================

@pytest.mark.parametrize("fixture_name", ["popular_html_en", "popular_html_it"])
def test_popular_fixture_shape(request, fixture_name):
    html = request.getfixturevalue(fixture_name)
    # The real section has no data-testid, so the fixture must not have one.
    assert "data-testid" not in html
    # ETF profile links appear only in the ETF table, which comes before the
    # stocks table (whose links point to stock-profiles/).
    assert "etf-profile.html?isin=" in html
    assert "stock-profiles/" in html
    assert html.index("stock-profiles/") > html.rindex("etf-profile.html?isin=")


# =============================================================================
# Home page parser
# =============================================================================

POPULAR_ISINS = [
    "IE00B4L5Y983", "IE00B5BMR087", "IE00BK5BQT80", "IE00B579F325", "DE000A27Z304",
]


def test_parser_extracts_only_etf_rows_in_order(popular_html_en):
    rows = scraper._parse_popular_html(popular_html_en, "en")

    assert [row["isin"] for row in rows] == POPULAR_ISINS
    assert rows[0] == {
        "isin": "IE00B4L5Y983",
        "name": "iShares Core MSCI World UCITS ETF USD (Acc)",
        "fund_size_m_eur": "131,982",
        "ter_pct": "0.20%",
        "return_1y_pct": "17.06%",
    }
    # The sibling stocks table never leaks into the result.
    names = " ".join(row["name"] for row in rows)
    assert "NVIDIA" not in names and "Apple" not in names


def test_parser_includes_etc_and_etp_rows(popular_html_en):
    rows = scraper._parse_popular_html(popular_html_en, "en")
    names = [row["name"] for row in rows]

    assert "Invesco Physical Gold ETC" in names
    assert "Bitwise Physical Bitcoin ETP" in names


def test_parser_works_for_italian_variant(popular_html_it):
    rows = scraper._parse_popular_html(popular_html_it, "it")

    assert [row["isin"] for row in rows] == POPULAR_ISINS
    assert rows[0]["fund_size_m_eur"] == "131.982"
    assert rows[0]["ter_pct"] == "0,20%"
    assert rows[0]["return_1y_pct"] == "17,06%"
    assert rows[3]["return_1y_pct"] == "-10,83%"


def test_parser_returns_empty_list_without_section(popular_html_en, popular_html_it):
    assert scraper._parse_popular_html("<html><body><p>Nothing</p></body></html>", "en") == []
    # Heading present but no ETF table after it.
    html = "<html><body><h2>Popular ETFs and stocks</h2><table><tr><td>x</td></tr></table></body></html>"
    assert scraper._parse_popular_html(html, "en") == []
    # Localised heading of another language is not accepted.
    assert scraper._parse_popular_html(popular_html_it, "en") == []


# =============================================================================
# Normalisation
# =============================================================================

def test_normalise_popular_english(popular_html_en):
    rows = scraper._parse_popular_html(popular_html_en, "en")
    data = normalise_popular(rows, language="en",
                             scraped_at="2026-12-23T10:00:00Z")

    assert data["language"] == "en"
    assert data["source_url"] == "https://www.justetf.com/en/"
    assert data["scraped_at"] == "2026-12-23T10:00:00Z"
    assert data["count"] == 5
    assert [item["rank"] for item in data["etfs"]] == [1, 2, 3, 4, 5]
    assert data["etfs"][0] == {
        "rank": 1,
        "isin": "IE00B4L5Y983",
        "name": "iShares Core MSCI World UCITS ETF USD (Acc)",
        "url": "https://www.justetf.com/en/etf-profile.html?isin=IE00B4L5Y983#overview",
        "fund_size_m_eur": 131982,
        "ter_pct": 0.2,
        "return_1y_pct": 17.06,
    }


def test_normalise_popular_italian(popular_html_it):
    rows = scraper._parse_popular_html(popular_html_it, "it")
    data = normalise_popular(rows, language="it")

    first = data["etfs"][0]
    assert first["fund_size_m_eur"] == 131982
    assert first["ter_pct"] == 0.2
    assert first["return_1y_pct"] == 17.06
    assert data["source_url"] == "https://www.justetf.com/it/"
    # Negative signed percentage with decimal comma.
    assert data["etfs"][3]["return_1y_pct"] == -10.83


def test_normalise_popular_missing_values_become_null():
    rows = [{
        "isin": "IE00B4L5Y983",
        "name": "Test ETF",
        "fund_size_m_eur": "-",
        "ter_pct": "",
        "return_1y_pct": "n/a",
    }]
    data = normalise_popular(rows, language="en")

    item = data["etfs"][0]
    assert item["fund_size_m_eur"] is None
    assert item["ter_pct"] is None
    assert item["return_1y_pct"] is None


def test_normalise_popular_rank_follows_document_order():
    rows = [
        {"isin": "IE00B4L5Y983", "name": "A", "fund_size_m_eur": "10",
         "ter_pct": "1%", "return_1y_pct": "1%"},
        {"isin": "IE00B5BMR087", "name": "B", "fund_size_m_eur": "999",
         "ter_pct": "2%", "return_1y_pct": "2%"},
    ]
    data = normalise_popular(rows, language="en")

    assert [item["isin"] for item in data["etfs"]] == [
        "IE00B4L5Y983", "IE00B5BMR087"]
    assert [item["rank"] for item in data["etfs"]] == [1, 2]


# =============================================================================
# Fetch / programmatic access
# =============================================================================

def test_fetch_homepage_uses_language_url(monkeypatch):
    seen = []
    monkeypatch.setattr(scraper, "_fetch_url",
                        lambda url: seen.append(url) or "<html></html>")

    scraper._fetch_homepage("it")

    assert seen == ["https://www.justetf.com/it/"]


def test_fetch_homepage_404_is_upstream_error(monkeypatch):
    def raise_http(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(scraper, "urlopen", raise_http)

    # A missing home page is an upstream failure, not a missing ETF.
    with pytest.raises(scraper.UpstreamError):
        scraper._fetch_homepage("en")


def test_get_popular_data_rejects_unsupported_language(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("must not fetch for an unsupported language")

    monkeypatch.setattr(scraper, "_fetch_homepage", boom)

    with pytest.raises(scraper.UnsupportedLanguageError):
        scraper.get_popular_data("es")
    assert scraper.getPopularETFs("es") == -1


def test_get_popular_data_missing_section_raises_upstream(monkeypatch):
    monkeypatch.setattr(scraper, "_fetch_homepage",
                        lambda language: "<html><body>no section</body></html>")

    with pytest.raises(scraper.UpstreamError):
        scraper.get_popular_data("en")
    assert scraper.getPopularETFs("en") == -1


def test_popular_cache_ttl(monkeypatch, popular_html_en):
    calls = []
    monkeypatch.setattr(scraper, "CACHE_TTL_SECONDS", 300)
    monkeypatch.setattr(scraper, "_fetch_homepage",
                        lambda language: calls.append(language) or popular_html_en)

    first = scraper.get_popular_data("en")
    second = scraper.get_popular_data("en")

    assert len(calls) == 1
    assert first["scraped_at"] == second["scraped_at"]

    scraper.get_popular_data("en", max_age=0)
    assert len(calls) == 2


def test_get_popular_etfs_legacy_success(monkeypatch, popular_html_en):
    monkeypatch.setattr(scraper, "_fetch_homepage",
                        lambda language: popular_html_en)

    data = scraper.getPopularETFs("en")

    assert isinstance(data, dict)
    assert data["count"] == 5


# =============================================================================
# Service layer
# =============================================================================

def _fake_popular_scraper(monkeypatch, calls, from_cache=False):
    payload = {"language": "en", "source_url": "https://www.justetf.com/en/",
               "scraped_at": "2026-12-23T10:00:00Z", "count": 0, "etfs": []}

    def fake(language, max_age=None):
        calls.update(language=language, max_age=max_age)
        return payload, time.time(), from_cache

    monkeypatch.setattr(api_service.scraper, "get_popular_data_with_meta", fake)


def test_service_propagates_max_age_and_fresh(monkeypatch):
    calls = {}
    _fake_popular_scraper(monkeypatch, calls)

    api_service.get_popular_etfs("en", max_age=60)
    assert calls["max_age"] == 60

    api_service.get_popular_etfs("en", fresh=True)
    assert calls["max_age"] == 0

    api_service.get_popular_etfs("en")
    assert calls["max_age"] == api_service.CACHE_TTL_SECONDS


def test_service_reports_cache_source(monkeypatch):
    calls = {}
    _fake_popular_scraper(monkeypatch, calls, from_cache=True)

    result = api_service.get_popular_etfs("en")

    assert result["source"] == "cache"
    assert result["cached_at"]
    assert 0 <= result["remaining_ttl"] <= api_service.CACHE_TTL_SECONDS


def test_service_server_busy_maps_to_error(monkeypatch):
    class BusySemaphore:
        def acquire(self, timeout=None):
            return False

        def release(self):
            pass

    monkeypatch.setattr(api_service, "_scrape_semaphore", BusySemaphore())

    with pytest.raises(api_service.ServerBusyError):
        api_service.get_popular_etfs("en")


# =============================================================================
# HTTP endpoint
# =============================================================================

def test_popular_endpoint_shape(client, monkeypatch, popular_html_en):
    monkeypatch.setattr(scraper, "_fetch_homepage",
                        lambda language: popular_html_en)

    response = client.get("/etfs/popular?language=en")

    assert response.status_code == 200
    body = response.json()
    assert body["language"] == "en"
    assert body["source_url"] == "https://www.justetf.com/en/"
    assert body["count"] == 5
    assert len(body["etfs"]) == 5
    assert [item["rank"] for item in body["etfs"]] == [1, 2, 3, 4, 5]
    assert body["etfs"][0]["isin"] == "IE00B4L5Y983"
    assert body["etfs"][0]["fund_size_m_eur"] == 131982
    assert body["scraped_at"].endswith("Z")
    assert response.headers["x-data-source"] == "scrape"
    assert "x-cached-at" not in response.headers
    assert response.headers["cache-control"] == (
        f"public, max-age={api_service.CACHE_TTL_SECONDS}")
    assert response.headers["access-control-expose-headers"] == (
        "X-Data-Source, X-Cached-At")


def test_popular_endpoint_italian(client, monkeypatch, popular_html_it):
    monkeypatch.setattr(scraper, "_fetch_homepage",
                        lambda language: popular_html_it)

    response = client.get("/etfs/popular?language=it")

    assert response.status_code == 200
    body = response.json()
    assert body["language"] == "it"
    assert body["source_url"] == "https://www.justetf.com/it/"
    assert body["etfs"][0]["fund_size_m_eur"] == 131982
    assert body["etfs"][0]["ter_pct"] == 0.2
    assert body["etfs"][3]["return_1y_pct"] == -10.83


def test_popular_endpoint_accept_language_fallback(client, monkeypatch, popular_html_it):
    seen = []
    monkeypatch.setattr(scraper, "_fetch_homepage",
                        lambda language: seen.append(language) or popular_html_it)

    response = client.get(
        "/etfs/popular",
        headers={"Accept-Language": "de-DE,de;q=0.9,it;q=0.8,en;q=0.7"})

    assert response.status_code == 200
    assert response.json()["language"] == "it"
    assert seen == ["it"]


def test_popular_endpoint_unsupported_language_no_fetch(client, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("must not fetch for an unsupported language")

    monkeypatch.setattr(scraper, "_fetch_homepage", boom)

    response = client.get("/etfs/popular?language=es")

    assert response.status_code == 400
    assert "detail" in response.json()


@pytest.mark.parametrize("error,status", [
    (scraper.UpstreamTimeoutError("timeout"), 504),
    (scraper.UpstreamError("upstream"), 502),
])
def test_popular_endpoint_error_mapping(client, monkeypatch, error, status):
    def fake(*args, **kwargs):
        raise error

    monkeypatch.setattr(scraper, "_fetch_homepage", fake)

    response = client.get("/etfs/popular?language=en")

    assert response.status_code == status
    assert "detail" in response.json()


def test_popular_endpoint_missing_section_is_502(client, monkeypatch):
    monkeypatch.setattr(scraper, "_fetch_homepage",
                        lambda language: "<html><body>no section</body></html>")

    response = client.get("/etfs/popular?language=en")

    assert response.status_code == 502
    assert "detail" in response.json()


def test_popular_endpoint_second_request_uses_cache(client, monkeypatch, popular_html_en):
    calls = []
    monkeypatch.setattr(scraper, "_fetch_homepage",
                        lambda language: calls.append(language) or popular_html_en)

    first = client.get("/etfs/popular?language=en")
    second = client.get("/etfs/popular?language=en")

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.headers["x-data-source"] == "scrape"
    assert second.headers["x-data-source"] == "cache"
    assert second.headers["x-cached-at"]
    assert len(calls) == 1


def test_popular_endpoint_fresh_bypasses_cache(client, monkeypatch, popular_html_en):
    calls = []
    monkeypatch.setattr(scraper, "_fetch_homepage",
                        lambda language: calls.append(language) or popular_html_en)

    client.get("/etfs/popular?language=en")
    response = client.get("/etfs/popular?language=en&fresh=true")

    assert response.status_code == 200
    assert response.headers["x-data-source"] == "scrape"
    assert response.headers["cache-control"] == "public, max-age=0"
    assert len(calls) == 2


def test_root_lists_popular_endpoint(client):
    response = client.get("/")

    assert response.status_code == 200
    assert "/etfs/popular" in response.json()["endpoints"]

