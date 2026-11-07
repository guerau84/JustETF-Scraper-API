import time
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

import api_service
import JustETFScraper_modern as scraper


# =============================================================================
# Helpers
# =============================================================================

def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_ago(seconds: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def _reference_scrape(raw, isin, language):
    """The original scrape() formatting, used as a regression oracle."""
    name = raw.get('name', '-')
    ticker = raw.get('ticker', '-')
    top_holdings_pct = raw.get('top_holdings_pct', '-')
    num_holdings = raw.get('num_holdings', '-')
    holdings = raw.get('holdings', [])
    countries = raw.get('countries', [])
    sectors = raw.get('sectors', [])
    general = raw.get('general', {})
    url = scraper.getURL(isin, language)

    output = []
    output.append(f"ETF: {name}, Ticker: \"{ticker}\", ISIN: {isin}")
    output.append(
        f"{scraper.OUTPUT_HASH_MAP[language][1]} {num_holdings}"
        f"{scraper.OUTPUT_HASH_MAP[language][2]} {top_holdings_pct}\n")

    if holdings:
        output.append(scraper.OUTPUT_HASH_MAP[language][3])
        for h_name, h_pct in holdings[:10]:
            output.append(
                f"{scraper.OUTPUT_HASH_MAP[language][6]}: {h_name} "
                f"{scraper.OUTPUT_HASH_MAP[language][7]} {h_pct}")
    else:
        output.append(scraper.DATA_NOT_FOUND_HASH_MAP[language][1])

    countries_str = ""
    for i, (c_name, c_pct) in enumerate(countries[:5]):
        if i > 0:
            countries_str += ", "
        countries_str += f"\"{c_name}\": {c_pct}"
    output.append(f"\n{scraper.OUTPUT_HASH_MAP[language][4]} {countries_str}")

    sectors_str = ""
    for i, (s_name, s_pct) in enumerate(sectors[:5]):
        if i > 0:
            sectors_str += ", "
        sectors_str += f"\"{s_name}\": {s_pct}"
    output.append(f"{scraper.OUTPUT_HASH_MAP[language][5]} {sectors_str}\n")

    output.append(scraper.GENERAL_DATA_HASH_MAP[language][-1])
    gen_data = scraper._map_general_data(general, language)
    gen_keys = scraper.GENERAL_DATA_HASH_MAP[language][:-1]
    for i, key in enumerate(gen_keys):
        output.append(f"{key}: {gen_data[i]}")

    output.append(f"{scraper.OUTPUT_HASH_MAP[language][6]} {url}")
    return "\n".join(output)


def _fake_scraper(monkeypatch, sample_data, calls=None):
    def fake_get_data_with_meta(isin, language, max_age=None):
        if calls is not None:
            calls.update(isin=isin, language=language, max_age=max_age)
        return sample_data, time.time(), False
    monkeypatch.setattr(api_service.scraper, "get_data_with_meta",
                        fake_get_data_with_meta)


# =============================================================================
# Basic endpoints
# =============================================================================

def test_root(client):
    response = client.get("/")
    assert response.status_code == 200
    body = response.json()
    assert body["docs"] == "/docs"
    assert "/etf/{isin}" in body["endpoints"]


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["database_configured"] is False
    assert body["database"] == "postgres"
    assert body["cache_ttl"] == api_service.CACHE_TTL_SECONDS
    assert body["version"] == api_service.API_VERSION


def test_languages(client):
    response = client.get("/languages")
    assert response.status_code == 200
    assert response.json() == {"languages": ["en", "it"], "default": "en"}


# =============================================================================
# /etf/{isin} - happy paths and cache behaviour
# =============================================================================

def test_etf_scrape_success_headers(client, monkeypatch, sample_data):
    calls = {}
    _fake_scraper(monkeypatch, sample_data, calls)

    response = client.get("/etf/ie00b4l5y983?language=it")

    assert response.status_code == 200
    assert response.json()["isin"] == sample_data["isin"]
    assert response.headers["x-data-source"] == "scrape"
    assert "x-cached-at" not in response.headers
    assert response.headers["cache-control"] == (
        f"public, max-age={api_service.CACHE_TTL_SECONDS}")
    assert response.headers["access-control-expose-headers"] == (
        "X-Data-Source, X-Cached-At")
    assert calls == {"isin": "IE00B4L5Y983", "language": "it", "max_age": 300}


def test_fresh_postgres_snapshot_returns_cache(client, monkeypatch, sample_data):
    snapshot = dict(sample_data, scraped_at=_iso_ago(10))
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_etf",
                        lambda isin, language: snapshot)

    def boom(*args, **kwargs):
        raise AssertionError("scraper must not be called on a fresh snapshot")

    monkeypatch.setattr(api_service.scraper, "get_data_with_meta", boom)

    response = client.get("/etf/IE00B4L5Y983?language=en")

    assert response.status_code == 200
    assert response.headers["x-data-source"] == "cache"
    assert response.headers["x-cached-at"] == snapshot["scraped_at"]
    assert response.headers["cache-control"].startswith("public, max-age=")


def test_stale_postgres_snapshot_scrapes_and_stores(client, monkeypatch, sample_data):
    stale = dict(sample_data, scraped_at="2020-01-01T00:00:00Z")
    stored = []
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_etf",
                        lambda isin, language: stale)
    monkeypatch.setattr(api_service.db_store, "store_etf",
                        lambda data: stored.append(data) or 0)
    _fake_scraper(monkeypatch, sample_data)

    response = client.get("/etf/IE00B4L5Y983?language=en")

    assert response.status_code == 200
    assert response.headers["x-data-source"] == "scrape"
    assert stored == [sample_data]


def test_fresh_true_bypasses_database_and_cache(client, monkeypatch, sample_data):
    db_calls = []
    seen = {}
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_etf",
                        lambda isin, language: db_calls.append((isin, language)))
    monkeypatch.setattr(api_service.db_store, "store_etf", lambda data: 0)

    def fake(isin, language, max_age=None):
        seen["max_age"] = max_age
        return sample_data, time.time(), False

    monkeypatch.setattr(api_service.scraper, "get_data_with_meta", fake)

    response = client.get("/etf/IE00B4L5Y983?language=en&fresh=true")

    assert response.status_code == 200
    assert db_calls == []
    assert seen["max_age"] == 0
    assert response.headers["x-data-source"] == "scrape"
    assert response.headers["cache-control"] == "public, max-age=0"


def test_second_request_uses_in_memory_cache(client, monkeypatch, sample_html):
    calls = []
    monkeypatch.setattr(scraper, "_fetch_html",
                        lambda isin, language: calls.append((isin, language)) or sample_html)
    scraper.clear_cache()

    first = client.get("/etf/IE00B4L5Y983?language=it")
    second = client.get("/etf/IE00B4L5Y983?language=it")

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.headers["x-data-source"] == "scrape"
    assert second.headers["x-data-source"] == "cache"
    assert second.headers["x-cached-at"]
    assert len(calls) == 1


def test_max_age_override(client, monkeypatch, sample_data):
    calls = {}
    _fake_scraper(monkeypatch, sample_data, calls)

    response = client.get("/etf/IE00B4L5Y983?language=en&max_age=60")

    assert response.status_code == 200
    assert calls["max_age"] == 60


def test_accept_language_is_used(client, monkeypatch, sample_data):
    calls = {}
    _fake_scraper(monkeypatch, sample_data, calls)

    response = client.get(
        "/etf/IE00B4L5Y983",
        headers={"Accept-Language": "de-DE,de;q=0.9,it;q=0.8,en;q=0.7"})

    assert response.status_code == 200
    assert calls["language"] == "it"


def test_explicit_language_wins_over_header(client, monkeypatch, sample_data):
    calls = {}
    _fake_scraper(monkeypatch, sample_data, calls)

    client.get("/etf/IE00B4L5Y983?language=en",
               headers={"Accept-Language": "it-IT,it;q=0.9"})

    assert calls["language"] == "en"


def test_database_not_configured_still_works(client, monkeypatch, sample_data):
    _fake_scraper(monkeypatch, sample_data)
    response = client.get("/etf/IE00B4L5Y983?language=en")
    assert response.status_code == 200


def test_database_runtime_failure_does_not_break_etf(client, monkeypatch, sample_data):
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_etf",
                        lambda isin, language: -1)
    monkeypatch.setattr(api_service.db_store, "store_etf", lambda data: -1)
    _fake_scraper(monkeypatch, sample_data)

    response = client.get("/etf/IE00B4L5Y983?language=en")

    assert response.status_code == 200
    assert response.headers["x-data-source"] == "scrape"


# =============================================================================
# /etf/{isin} - error mapping
# =============================================================================

@pytest.mark.parametrize("error,status", [
    (scraper.InvalidISINError("bad isin"), 400),
    (scraper.UnsupportedLanguageError("bad language"), 400),
    (scraper.ETFNotFoundError("not found"), 404),
    (scraper.UpstreamTimeoutError("timeout"), 504),
    (scraper.UpstreamError("upstream"), 502),
])
def test_typed_errors_map_to_http_status(client, monkeypatch, error, status):
    def fake(*args, **kwargs):
        raise error

    monkeypatch.setattr(api_service.scraper, "get_data_with_meta", fake)

    response = client.get("/etf/IE00B4L5Y983?language=en")

    assert response.status_code == status
    assert "detail" in response.json()


def test_server_busy_maps_to_503(client, monkeypatch):
    class BusySemaphore:
        def acquire(self, timeout=None):
            return False

        def release(self):
            pass

    monkeypatch.setattr(api_service, "_scrape_semaphore", BusySemaphore())

    response = client.get("/etf/IE00B4L5Y983?language=en")

    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"


def test_unexpected_error_hides_internal_details(monkeypatch):
    import api
    from fastapi.testclient import TestClient

    def fake(*args, **kwargs):
        raise RuntimeError("super secret internals")

    monkeypatch.setattr(api_service.scraper, "get_data_with_meta", fake)

    with TestClient(api.create_app(), raise_server_exceptions=False) as client:
        response = client.get("/etf/IE00B4L5Y983?language=en")

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert "super secret" not in response.text


# =============================================================================
# /etf/{isin}/history
# =============================================================================

def test_history_not_configured_returns_503(client):
    response = client.get("/etf/IE00B4L5Y983/history?language=en")
    assert response.status_code == 503


def test_history_success(client, monkeypatch):
    rows = [{
        "id": "abc",
        "isin": "IE00B4L5Y983",
        "language": "en",
        "scraped_at": "2026-11-07T10:00:00Z",
        "num_holdings": 1249,
        "top10_weight_pct": 27.78,
    }]
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "history",
                        lambda isin, language: rows)

    response = client.get("/etf/IE00B4L5Y983/history?language=en")

    assert response.status_code == 200
    body = response.json()
    assert body["isin"] == "IE00B4L5Y983"
    assert body["language"] == "en"
    assert body["history"] == rows


def test_history_unavailable_returns_503(client, monkeypatch):
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "history",
                        lambda isin, language: -1)

    response = client.get("/etf/IE00B4L5Y983/history?language=en")

    assert response.status_code == 503


def test_history_invalid_isin_returns_400(client):
    response = client.get("/etf/NOTANISIN/history?language=en")
    assert response.status_code == 400


# =============================================================================
# Rate limiting
# =============================================================================

def test_rate_limit_returns_429_with_retry_after(monkeypatch):
    import api
    from fastapi.testclient import TestClient

    monkeypatch.setenv("ETF_API_RATE_LIMIT", "2")
    with TestClient(api.create_app()) as client:
        assert client.get("/languages").status_code == 200
        assert client.get("/languages").status_code == 200
        response = client.get("/languages")

    assert response.status_code == 429
    assert response.json() == {"detail": "Rate limit exceeded"}
    assert int(response.headers["retry-after"]) >= 1


def test_health_is_excluded_from_rate_limit(monkeypatch):
    import api
    from fastapi.testclient import TestClient

    monkeypatch.setenv("ETF_API_RATE_LIMIT", "1")
    with TestClient(api.create_app()) as client:
        for _ in range(3):
            assert client.get("/health").status_code == 200


def test_trust_proxy_uses_forwarded_for(monkeypatch):
    import api
    from fastapi.testclient import TestClient

    monkeypatch.setenv("ETF_API_RATE_LIMIT", "1")
    monkeypatch.setenv("ETF_API_TRUST_PROXY", "true")
    with TestClient(api.create_app()) as client:
        first = client.get("/languages",
                           headers={"X-Forwarded-For": "203.0.113.1"})
        second = client.get("/languages",
                            headers={"X-Forwarded-For": "203.0.113.2"})
        third = client.get("/languages",
                           headers={"X-Forwarded-For": "203.0.113.1"})

    assert first.status_code == 200
    assert second.status_code == 200
    assert third.status_code == 429


# =============================================================================
# Scraper regression / unit tests (no network)
# =============================================================================

def test_getdatadict_error_contract(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("must not fetch for invalid input")

    monkeypatch.setattr(scraper, "_fetch_html", boom)

    assert scraper.getDataDict("IE00B4L5Y983", "de") == -1
    assert scraper.getDataDict("I000B4L5Y983", "en") == -1


def test_getdatadict_success(monkeypatch, sample_html):
    monkeypatch.setattr(scraper, "_fetch_html",
                        lambda isin, language: sample_html)
    scraper.clear_cache()

    data = scraper.getDataDict("IE00B4L5Y983", "it")

    assert isinstance(data, dict)
    assert data["isin"] == "IE00B4L5Y983"
    assert data["language"] == "it"
    assert data["num_holdings"] == 1249
    assert data["top_10_weight_pct"] == 27.78
    assert data["holdings"][0] == {"name": "NVIDIA Corp.", "weight_pct": 5.79}


def test_get_data_raises_typed_errors(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("must not fetch for invalid input")

    monkeypatch.setattr(scraper, "_fetch_html", boom)

    with pytest.raises(scraper.UnsupportedLanguageError):
        scraper.get_data("IE00B4L5Y983", "de")
    with pytest.raises(scraper.InvalidISINError):
        scraper.get_data("I000B4L5Y983", "en")


def test_get_data_maps_not_found_page(monkeypatch):
    monkeypatch.setattr(scraper, "_fetch_html",
                        lambda isin, language: "<html><title>ETF Screener</title></html>")
    scraper.clear_cache()

    with pytest.raises(scraper.ETFNotFoundError):
        scraper.get_data("IE00B4L5Y983", "en")


def test_fetch_html_maps_http_errors(monkeypatch):
    def raise_http(code):
        def _raise(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, code, "error", {}, None)
        return _raise

    monkeypatch.setattr(scraper, "urlopen", raise_http(404))
    with pytest.raises(scraper.ETFNotFoundError):
        scraper._fetch_html("IE00B4L5Y983", "en")

    monkeypatch.setattr(scraper, "urlopen", raise_http(403))
    with pytest.raises(scraper.UpstreamError):
        scraper._fetch_html("IE00B4L5Y983", "en")

    def timeout(req, timeout=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(scraper, "urlopen", timeout)
    with pytest.raises(scraper.UpstreamTimeoutError):
        scraper._fetch_html("IE00B4L5Y983", "en")

    def url_timeout(req, timeout=None):
        raise urllib.error.URLError(TimeoutError("timed out"))

    monkeypatch.setattr(scraper, "urlopen", url_timeout)
    with pytest.raises(scraper.UpstreamTimeoutError):
        scraper._fetch_html("IE00B4L5Y983", "en")


def test_in_memory_cache_ttl(monkeypatch, sample_html):
    calls = []
    monkeypatch.setattr(scraper, "CACHE_TTL_SECONDS", 300)
    monkeypatch.setattr(scraper, "_fetch_html",
                        lambda isin, language: calls.append((isin, language)) or sample_html)
    scraper.clear_cache()

    first = scraper.get_data("IE00B4L5Y983", "it")
    second = scraper.get_data("IE00B4L5Y983", "it")

    assert len(calls) == 1
    assert first["scraped_at"] == second["scraped_at"]

    scraper.get_data("IE00B4L5Y983", "it", max_age=0)
    assert len(calls) == 2


def test_clear_cache_forces_refetch(monkeypatch, sample_html):
    calls = []
    monkeypatch.setattr(scraper, "_fetch_html",
                        lambda isin, language: calls.append((isin, language)) or sample_html)
    scraper.clear_cache()

    scraper.get_data("IE00B4L5Y983", "it")
    scraper.clear_cache()
    scraper.get_data("IE00B4L5Y983", "it")

    assert len(calls) == 2


def test_scrape_output_is_unchanged(monkeypatch, sample_html):
    monkeypatch.setattr(scraper, "_fetch_html",
                        lambda isin, language: sample_html)
    monkeypatch.setattr(scraper, "cleanHtml", lambda: 0)
    scraper.clear_cache()

    raw = scraper._parse_html(sample_html)
    expected = _reference_scrape(raw, "IE00B4L5Y983", "it")
    result = scraper.scrape("IE00B4L5Y983", "it")

    assert isinstance(result, str)
    assert result == expected
    # Locale formatting from the raw parser output must be preserved.
    assert "5,79%" in result
    assert "Numero di partecipazioni: 1249" in result


def test_scrape_error_contract(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("must not fetch for invalid input")

    monkeypatch.setattr(scraper, "_fetch_html", boom)
    assert scraper.scrape("IE00B4L5Y983", "de") == -1
    assert scraper.scrape("I000B4L5Y983", "en") == -1
