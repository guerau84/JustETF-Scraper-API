# Tasks

## 1. Prior verification and fixtures

- [ ] 1.1 Download the real home pages `https://www.justetf.com/en/` and `/it/` and confirm: existence of the popular section, exact text of the `h2` and of the headers in each language, published numeric format (thousands/decimal separators) and whether the ranking differs between locales; verify that the conclusions are reflected in `design.md` (localised texts map) before writing the parser
- [ ] 1.2 Create a trimmed HTML fixture of the section (in the style of `SAMPLE_HTML` in `tests/conftest.py`) with both tables — ETF and stocks — in `en` and `it` variants, based on the real home pages; verify that the fixture contains the `etf-profile.html?isin=` links only in the ETF table and no `data-testid`

## 2. Scraper: fetch, parser and normalisation

- [ ] 2.1 Extract `_fetch_url(url)` in `src/JustETFScraper_modern.py` and make `_fetch_html(isin, language)` a wrapper with the same signature/messages; add `_fetch_homepage(language)` for `/{language}/`; verify that the existing `_fetch_html` tests (404→`ETFNotFoundError`, 403→`UpstreamError`, timeout→`UpstreamTimeoutError`) still pass unchanged
- [ ] 2.2 Implement the dedicated home page parser with hybrid identification (localised h2 + first table with `etf-profile.html?isin=` links) and ISIN extraction from the href; verify with tests on the fixture: it returns only the ETF rows in published order, excludes the stocks table, includes ETC/ETP rows unfiltered and returns an empty list if the section does not exist
- [ ] 2.3 Add the list normalisation in `src/data_models.py` (`normalise_popular` or equivalent) with a locale-aware amount helper; verify with tests: `en` (`131,982`/`0.20%`) and `it` (`131.982`/`0,20%`/`-10,83%`) produce the correct floats, gaps/`-` produce `null` and `rank` respects document order
- [ ] 2.4 Add the typed programmatic access (`get_popular_data` + cache-metadata variant, key `popular_{language}`) and the legacy wrapper `getPopularETFs` with the `-1` contract; verify with tests without network: `es` → `UnsupportedLanguageError` without fetch, missing section → `UpstreamError`, a second access within the TTL does not refetch and `max_age=0` does

## 3. Service and HTTP endpoint

- [ ] 3.1 Add `get_popular_etfs()` in `src/api_service.py` reusing the per-key lock, scrape semaphore and `_result` (no PostgreSQL layer in v1); verify with tests that `fresh`/`max_age` propagate to the scraper layer and that a concurrency failure is translated into `ServerBusyError`
- [ ] 3.2 Add the `GET /etfs/popular` route in `src/api.py` (shared language resolution, `X-Data-Source`/`X-Cached-At`/`Cache-Control` headers as in `/etf/{isin}`) and the entry in the `endpoints` list of `GET /`; verify with API tests (existing client, mocked network): 200 shape with `count`/`rank`/`scraped_at`, `language=it`, fallback via `Accept-Language`, `language=es` → 400 without fetch, timeout → 504, upstream/missing section → 502, second request within TTL → `X-Data-Source: cache`
- [ ] 3.3 Document the endpoint in `README.md` (endpoints table, `curl` example and note that `es` is not supported in v1); verify that the example matches field by field the response from the tests in step 3.2

## 4. Final verification

- [ ] 4.1 Run the full suite (`pytest tests`) and verify that it passes entirely, including the pre-existing tests without modifying their expectations
- [ ] 4.2 Run `openspec validate add-popular-etfs --strict` and verify that there are no errors or warnings (requirement descriptions < 500 characters, scenarios with WHEN/THEN)
- [ ] 4.3 Live smoke test (if network is available): start the API and check that `curl "http://localhost:8000/etfs/popular?language=en"` returns 200 with the real published rows; verify the body against the `en` home page opened in the browser
