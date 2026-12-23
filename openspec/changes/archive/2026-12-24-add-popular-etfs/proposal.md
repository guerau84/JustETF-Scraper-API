# Proposal

## Why

JustETF's homepage publishes a table of the ETFs "frequently searched by users" (fund size, TER and 1-year return of the most consulted products), but the scraper and the API only know how to extract an ETF profile by ISIN. Exposing that list as structured data allows API consumers to discover popular products without knowing any ISIN in advance.

## What Changes

- New public endpoint `GET /etfs/popular` that returns the table of popular ETFs from the JustETF homepage as structured, normalised JSON (ISIN extracted from each row's link, popularity order preserved).
- New homepage scraping capability: fetch of the homepage by language, a specific parser for the popular section, and locale-dependent numeric normalisation.
- Parameters `language` (only `en`/`it` in v1, with the same resolution as the rest of the API), `fresh` and `max_age`, with an in-memory cache governed by the existing TTL and the same `X-Data-Source`/`X-Cached-At` headers.
- The twin table of popular stocks in the same section is explicitly out of scope: only the ETFs are extracted.
- No PostgreSQL persistence in v1 and no changes to existing endpoints (non-breaking).

## Capabilities

### New Capabilities
- `popular-etfs`: extraction, normalisation and API exposure of the list of popular ETFs published on the JustETF homepage.

### Modified Capabilities

<!-- None: there are no previous specs (`openspec list --specs` returns none) and no existing requirement changes. -->

## Impact

- **Code**: `src/JustETFScraper_modern.py` (reusable fetch, homepage parser, typed public function + legacy wrapper), `src/data_models.py` (normalisation of the list), `src/api_service.py` (service with cache/concurrency), `src/api.py` (new route).
- **API**: new endpoint `GET /etfs/popular`; `/etf/popular` is avoided due to the collision with `/etf/{isin}`. The rest of the routes remain intact.
- **Tests/docs**: new tests without network for the parser, normalisation and endpoint; a section in `README.md`.
- **Main risk**: the section has no `data-testid` or `id`; its identification depends on the localised heading text and the `etf-profile.html?isin=` link pattern. Prior verification against the real `en`/`it` homepages is required.
