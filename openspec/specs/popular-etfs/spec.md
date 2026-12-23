# popular-etfs Specification

## Purpose

Expose as structured data the list of popular ETFs that JustETF publishes on its homepage ("frequently searched by users"), so that API consumers can discover products without knowing an ISIN beforehand.

## Requirements

### Requirement: Popular ETF list endpoint
The system SHALL expose `GET /etfs/popular` returning a JSON object with `language`, `source_url`, `scraped_at` (ISO-8601 UTC), `count`, and `etfs`. Each item SHALL contain `rank` (1-based, in the published order), `isin`, `name`, `url`, `fund_size_m_eur`, `ter_pct`, and `return_1y_pct`.

#### Scenario: Successful popular list
- **WHEN** a client requests `GET /etfs/popular`
- **THEN** the response is 200 with one item per row of the JustETF popular-ETF table, in the table's published order, and `count` equals the number of items

#### Scenario: No hard-coded row count
- **WHEN** JustETF publishes a different number of popular ETFs than the five observed in the reference homepage
- **THEN** the response contains exactly the published rows, without filtering, padding, or failing

### Requirement: Source fidelity (ETFs only)
The system SHALL extract only the ETF table of the "popular" section of the homepage. It MUST NOT include the sibling popular-stocks table, and MUST NOT filter rows by product name (rows JustETF lists there, including ETC/ETP products, are returned as published).

#### Scenario: Stocks are excluded
- **WHEN** the homepage also lists popular stocks next to the popular ETFs
- **THEN** no stock (links to stock profiles) appears in the response

#### Scenario: Non-UCITS rows are kept as published
- **WHEN** a row of the popular-ETF table is an ETC or ETP rather than a UCITS ETF
- **THEN** that row is still returned with its published figures, unfiltered

### Requirement: Language resolution and validation
The system SHALL support only `en` and `it` for this endpoint, resolved exactly like the rest of the API: explicit `?language=` wins, otherwise the first supported `Accept-Language` entry, otherwise `en`. An explicitly requested unsupported language (including `es` in v1) SHALL be rejected with HTTP 400 before any upstream request.

#### Scenario: Explicit supported language
- **WHEN** a client requests `GET /etfs/popular?language=it`
- **THEN** the response's `language` is `it` and the Italian homepage is scraped

#### Scenario: Explicit unsupported language
- **WHEN** a client requests `GET /etfs/popular?language=es`
- **THEN** the response is 400 and no upstream request is made

#### Scenario: Accept-Language fallback
- **WHEN** no `language` parameter is given and `Accept-Language` prefers Italian over English
- **THEN** the response's `language` is `it`

### Requirement: Locale-aware numeric normalisation
The system SHALL normalise the published strings to JSON numbers: `fund_size_m_eur` as the amount in millions of euros, `ter_pct` and `return_1y_pct` as floats without the `%` sign (signed when negative). Thousand separators and decimal separators MUST be interpreted according to the response language, and missing/placeholder values MUST become `null`.

#### Scenario: English formatting
- **WHEN** the English homepage shows `131,982`, `0.20%` and `17.06%`
- **THEN** the item contains `131982`, `0.2` and `17.06`

#### Scenario: Italian formatting
- **WHEN** the Italian homepage shows `131.982`, `0,20%` and `-10,83%`
- **THEN** the item contains `131982`, `0.2` and `-10.83`

#### Scenario: Missing value
- **WHEN** a published cell is empty or a placeholder such as `-`
- **THEN** the corresponding field is `null`, not a string

### Requirement: Caching behaviour and headers
The system SHALL serve the list through the same cache contract as `GET /etf/{isin}`: in-memory cache with the configured TTL (`ETF_API_CACHE_TTL`), `?fresh=true` bypassing it, `?max_age=` overriding the TTL per request, and headers `X-Data-Source` (`scrape`/`cache`), `X-Cached-At` on cache hits only, and `Cache-Control: public, max-age=<remaining>`.

#### Scenario: Second request within TTL
- **WHEN** the endpoint is requested twice within the TTL for the same language
- **THEN** the second response has `X-Data-Source: cache`, carries `X-Cached-At`, and no second upstream request is made

#### Scenario: Fresh bypass
- **WHEN** a client requests `GET /etfs/popular?fresh=true`
- **THEN** the homepage is re-scraped and the response has `X-Data-Source: scrape` and `Cache-Control: public, max-age=0`

### Requirement: Upstream error mapping
The system SHALL map failures like the rest of the API: upstream timeout to 504, other upstream failures (including the popular section not being found on an otherwise reachable homepage) to 502, and saturation of the concurrent-scrape limit to 503 with `Retry-After`. Error bodies SHALL be `{"detail": ...}` without internal details.

#### Scenario: Upstream timeout
- **WHEN** scraping the homepage times out
- **THEN** the response is 504

#### Scenario: Popular section missing
- **WHEN** the homepage loads but contains no popular-ETF table
- **THEN** the response is 502, not an empty successful list

### Requirement: Programmatic scraper access
The scraper module SHALL offer the popular list programmatically with the same conventions as `get_data`/`getDataDict`: a typed function that raises the existing `ETFError` subclasses, and a legacy wrapper returning `-1` on any error instead of raising.

#### Scenario: Typed access rejects unsupported language
- **WHEN** the typed function is called with `es` in v1
- **THEN** it raises `UnsupportedLanguageError` without any network access

#### Scenario: Legacy wrapper error contract
- **WHEN** the legacy wrapper is called and scraping fails
- **THEN** it returns `-1` rather than raising
