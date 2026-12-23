# Design

## Context

Motivation and scope: see `proposal.md`. Requirements: see `specs/popular-etfs/spec.md`.

Relevant current state (verified in the code):

- `src/JustETFScraper_modern.py` only knows how to scrape profiles: `_fetch_html(isin, language)` builds `/{language}/etf-profile.html?isin=...`, and `JustETFParser` (a stateful `HTMLParser`) extracts everything by `data-testid` — attributes that the popular section of the home page **does not have** (no `data-testid` or `id`; only Bootstrap classes).
- Supported languages: `SUPPORTED_LANGUAGES = ["en", "it"]`. The analysed sample is the `/es/` home page, which is not supported today; v1 is limited to `en`/`it` (user decision).
- `src/data_models.py` normalises profiles with `_pct_to_float` (decimal comma → dot) and `_count_to_int` (removes `,` and `.`); there is no normalisation for amounts in millions by locale.
- `src/api_service.py` implements cache-first in two layers (PostgreSQL snapshot + in-memory scraper cache), a lock per `(isin, language)` and a global semaphore for concurrent scrapes. `src/api.py` resolves the language with `_resolve_language` and maps typed errors to HTTP.

## Goals / Non-Goals

**Goals:**

- Extract the popular ETF table from the home page (`/{language}/`) with a dedicated parser, without reusing or contaminating `JustETFParser`.
- Serve it with the same cache contract, headers, errors and rate limiting as `GET /etf/{isin}`.
- Normalise numbers according to locale (`en`: thousands `,` and decimal `.`; `it`: thousands `.` and decimal `,`).

**Non-Goals:**

- Add `es` as a supported language (it touches the profile string hashmaps; separate change).
- Extract the twin table of popular stocks.
- Persist the list in PostgreSQL or store ranking history in v1.
- Filter products by type (ETC/ETP included exactly as published by JustETF).

## Decisions

### 1. Route `/etfs/popular`, not `/etf/popular`

`/etf/popular` would collide with `/etf/{isin}` (FastAPI would capture "popular" as an ISIN and would only work by route registration order, which is fragile and confusing). `/etfs/popular` is unambiguous and plural, consistent with a collection.

### 2. New dedicated parser, with hybrid table identification

New class `PopularETFsParser(HTMLParser)` (working name), independent of `JustETFParser`: reusing the latter would pollute the profile dict (its `<title>` and `data-testid` logic does not apply to the home page).

The section is located by combining two anchors:

- **Semantic anchor**: the section's localised `h2`, verified against the real home pages on 2026-12-23: `{"en": "Popular ETFs and stocks", "it": "ETF e azioni più popolari"}` (the heading covers the stocks table too, hence the structural anchor below is still required).
- **Structural anchor**: the first `table.table-hover` table after that heading whose rows link to `etf-profile.html?isin=...`. The href pattern is language-independent and excludes the stocks table by construction (`stock-profiles/...`).

Alternatives discarded: relying only on the `h2` text (fragile in the face of redesigns and requiring knowledge of the exact text in each language) or only on the href (other areas of the home page could link to profiles in the future). Capture ends at the target table's `</table>`; `thead` rows are skipped, the nested `span.color_num` in the last cell is tolerated, and the row `onclick` is irrelevant to the parser.

### 3. ISIN and URL from the href, never from the text

Each row has `<a href=".../etf-profile.html?isin=IE00...">Name</a>`. The ISIN is extracted from the query string (parsing with `urllib.parse`) and the output URL is rebuilt with the existing `getURL(isin, language)`, to keep the same format (`#overview`) as the rest of the API even though the home page href is relative.

### 4. Fetch of the home page reusing the `_fetch_html` machinery

An internal `_fetch_url(url)` is extracted with the same headers/timeout and the same error translation (`UpstreamTimeoutError`/`UpstreamError`); `_fetch_html` becomes a wrapper that preserves its signature and message (the current tests mock `_fetch_html` and `urlopen`: they must not change). `_fetch_homepage(language)` requests `https://www.justetf.com/{language}/`. A 404 from the home page or the absence of the target table is translated to `UpstreamError` (502), not to `ETFNotFoundError` (a semantically false 404: an ETF is not missing, the section is missing).

### 5. Cache in memory only, reusing lock and semaphore

The list is cached in `_parsed_cache` with key `popular_{language}` (no possible collision with `ISIN_lang` keys), governed by the same TTL (`ETF_API_CACHE_TTL`, with `max_age` override and `fresh` bypass via `max_age=0`, just as for profiles). In `api_service`, a `get_popular_etfs()` mirror of `get_etf()` is added but **without the PostgreSQL layer**: it reuses `_get_key_lock` with key `("POPULAR", language)` and the global `_scrape_semaphore`, and returns the same `_result(data, source, cached_at, remaining_ttl)` so that `api.py` emits identical headers. Persisting to the DB would require a new table + snapshot versioning and adds nothing in v1 (the list refreshes itself with the TTL).

### 6. New normalisation in `data_models`, locale-aware

New `normalise_popular(raw_rows, language, scraped_at)` alongside `normalise()`, with helpers:

- The existing `_pct_to_float` works for `ter_pct` and `return_1y_pct` in both locales (en: `0.20%`; it: `0,20%`, `-10,83%` → signed float, without `%`).
- New amount helper for `fund_size_m_eur` that interprets separators according to `language` (en: remove `,`, decimal `.`; it: remove `.`, decimal `,`) instead of the "remove both" trick of `_count_to_int`, which is correct only for integers without decimals. The returned value is millions of euros exactly as published by the table (`131.982` → `131982`).
- Missing/placeholder values (`-`, `n/a`) → `None`, just as for profiles. `rank` is assigned by document order (1-based); it is never reordered by fund size.

### 7. Programmatic access with a dual contract, like the rest of the module

Typed `get_popular_data(language, max_age=None)` (returns `(data, timestamp, from_cache)` via a `_with_meta` variant, mirror of `get_data_with_meta`) and the legacy wrapper `getPopularETFs(language)` returning `-1` on any `ETFError`, just like `getDataDict`. Validation reuses a language-only validator extracted from `_validate_or_raise` (without ISIN): `es` in v1 → `UnsupportedLanguageError` before any network (400 in the API).

## Risks / Trade-offs

- **No `data-testid` on the home page** → a JustETF redesign breaks the parser silently. Mitigation: dual anchor (h2 + hrefs), requiring ≥1 row to consider it a success (0 rows → 502, never an empty 200 list), and tests with a trimmed fixture.
- **Localised `h2`/header texts may change** → verified on 2026-12-23 against the real `/en/` and `/it/` home pages: both locales publish the section with the same five products in the same order (`en` uses `,` thousands / `.` decimals, `it` the reverse). A redesign that renames the heading is covered by the dual anchor and the fixture tests.
- **The home page is large** (~800 lines with charts/scripts) → parsing all of it on each cache miss costs more than a profile, but the 300 s TTL and the semaphore absorb it; without a persistent cache, each restart rescrapes once per language.
- **The number of rows may change** (currently 5) → nothing in the parser, spec or tests should assume 5 as a constant except in the concrete fixture.

## Migration Plan

- No data migration or incompatible changes: new endpoint, existing routes intact; rollback = revert the commit (the route disappears and nothing depended on it).
- Deployment: the same `uvicorn api:app` process as always; add `/etfs/popular` to the `endpoints` list of `GET /` and document it in `README.md`.

## Open Questions

- None blocking. Verify in the spike whether `source_url` should be the home page of the requested language (`/{language}/`) even if the ranking turns out identical across locales: it is assumed that it should, for consistency with `getURL`.
