# **Python-Just-ETF-Scraper**
This program is a web scraper for the JustETF website, developed in Python. <br>
It downloads the HTML page of a selected ETF using its ISIN and then parses it to extract key data. <br>
The program is entirely open-source and can be used to implement APIs, however, it is not highly time-efficient, and the execution time may vary due to several factors, the time required to collect all the data ranges from 1 to 5 seconds.
The program was originally written with the intention of transforming it into a Telegram bot in the future. <br>
There are two versions of the software: one in Italian and one in English. Only these two languages are currently supported. However, the program is designed in a way that allows easy adaptation to other languages, to do so, simply modify the parsing strings accordingly.

## Recommendations 
- Ensure that Python v3.12.7 or higher is installed for optimal performance.
- When implementing, use individual data-handling functions instead of the "scraper" function to improve execution time.

## Currently supported features
- Downloading the HTML file with the correct data from JustETF
- Parsing the HTML and extracting all relevant data for a given ETF’s ISIN
- Support for both English and Italian pages, with customized output for each language
- Structured data access via `getDataDict()` (dict / JSON-serializable)
- Optional persistence of each scrape on an external **Turso DB** (libSQL)

## Issues
- Unfortunately, it's not possible to determine if an ISIN exists or not. If the ISIN does not exist, the program will encounter a general error.
- It is not possible, at the moment, to search for a product without knowing the ISIN (it’s impossible to search using only the ticker).

## How to use the plug-in
- Create a new folder in the path you like
- Open the terminal and navigate to the path with the command `cd`
- Use the command `git clone https://github.com/Quadra-Ryo/Python-JustETF-Scraper-API`
- Write as a first string on your code `from JustETFScraper_modern import *` to import the functions
- Use the functions as you like

## Structured data: `getDataDict(isin, language)`
While `scrape()` keeps returning the formatted string (backward compatible),
`getDataDict(isin, language)` returns clean, structured data:

```python
from JustETFScraper_modern import getDataDict
import json

data = getDataDict("IE00B4L5Y983", "en")
print(json.dumps(data, indent=2, ensure_ascii=False))
```

```json
{
  "isin": "IE00B4L5Y983",
  "language": "en",
  "name": "iShares Core MSCI World UCITS ETF USD (Acc)",
  "ticker": "IWDA",
  "url": "https://www.justetf.com/en/etf-profile.html?isin=IE00B4L5Y983#overview",
  "num_holdings": 1249,
  "top_10_weight_pct": 27.78,
  "holdings":  [{"name": "NVIDIA Corp.", "weight_pct": 5.79}, ...],
  "countries": [{"name": "United States", "weight_pct": 70.81}, ...],
  "sectors":   [{"name": "Technology", "weight_pct": 37.77}, ...],
  "general": {"index": "MSCI World", "ter": "0.20% p.a.", ...},
  "scraped_at": "2026-11-07T10:00:00Z"
}
```

Normalization rules:
- Percentages (`"5.79%"`, Italian `"5,79%"`) → `float`; `num_holdings` → `int`
- `general` keys use `snake_case`; missing values are `None` (not `"-"`)
- Returns `-1` for unsupported language, bad ISIN format or non-existent ISIN
  (same error contract as `scrape()`)

## Persistence on Turso DB (libSQL)
Scraped data can be stored on a [Turso](https://turso.tech) database (edge-hosted libSQL / SQLite). Storing uses the Turso HTTP API with Python's standard library only — the project stays dependency-free.

### Setup
1. Create a free database and a token:
   ```bash
   turso db create justetf-scraper
   turso db tokens create justetf-scraper
   ```
2. Set the credentials - either copy `.env.example` to `.env` at the project root and fill it in (recommended; `turso_store` picks it up automatically on import), or export the variables directly. Real environment variables always win over `.env` values, and `.env` is git-ignored, so credentials are never committed:
   ```bash
   cp .env.example .env
   # then edit .env:
   #   TURSO_URL=https://<db-name>-<org>.turso.io
   #   TURSO_TOKEN=<token>
   ```
   ```bash
   # or without a .env file:
   set TURSO_URL=https://<db-name>-<org>.turso.io     # Windows cmd
   set TURSO_TOKEN=<token>
   # (PowerShell: $env:TURSO_URL=... / bash: export TURSO_URL=...)
   ```

### Usage
```python
import turso_store

turso_store.init_schema()            # creates the tables (idempotent)
turso_store.store_etf(data)          # upsert one scrape (data = getDataDict output)
turso_store.get_etf("IE00B4L5Y983", "en")  # read the latest snapshot back
turso_store.history("IE00B4L5Y983")         # all stored scrapes (trend analysis)
```

Every scrape performs one upsert into `etfs` (primary key `(isin, language)`),
delete-then-insert of the holdings/countries/sectors rows, and appends one row
to `scrape_history`. End-to-end demo: `python store_example.py [ISIN] [language]`.
When the credentials are missing the store functions skip gracefully with a
warning instead of crashing.

### Tables
| Table | Content | Key |
|-------|---------|-----|
| `etfs` | one snapshot per ISIN+language | `(isin, language)` |
| `etf_holdings` | top 10 holdings, ranked | `(isin, language, rank)` |
| `etf_countries` | top 5 countries, ranked | `(isin, language, rank)` |
| `etf_sectors` | top 5 sectors, ranked | `(isin, language, rank)` |
| `scrape_history` | one row per scrape | `id` (uuid4 hex) |


## Execution time of all cases before the program returns
(Ryzen 7 5800H, 16GB DDR4 3200MHz, 30Mbps download speed):
- Case: Full page, language selected "it" = 1.317s
- Case: Full page, language selected "en" = 1.281s
- Case: Missing data, language selected "it" = 1.280s
- Case: Missing data, language selected "en" = 1.665s
- Case: Error type "Language not implemented" = 0.000s
- Case: Error type "ISIN bad format" = 0.001s
- Case: Error type "ISIN not existing" = 1.408s
- Case: getFile(isin, language) function called = 1.102s
- Case: getName(file, True) function called = 0.001s
- Case: getPercTenHoldings(file, language, True) function called = 0.001s
- Case: getGeneralInformations(file, language, True) function called = 0.001s
- Case: getTicker(tickerString, singleFunctionCall) function called = 0.001s
- Case: getTicker(tickerString, singleFunctionCall) function called = 0.001s
- Case: getHoldingsData(htmlFile, language, True) function called = 0.003s
- Case: getSectorsData(htmlFile, language, True) function called = 0.002s
- Case: getCountriesData(htmlFile, language, True) function called = 0.002s
