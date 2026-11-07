#!/usr/bin/env python3
"""
store_example - end-to-end demo: scrape -> getDataDict -> store on PostgreSQL -> read back

Usage:
    python store_example.py [ISIN] [language]

    e.g. python store_example.py IE00B4L5Y983 en

Persistence needs the DATABASE_URL variable (an Aiven PostgreSQL Service URI is
enough). Export it in the shell or copy `.env.example` to `.env` at the project
root and fill it in - it is loaded automatically on import and it is
git-ignored:
    cp .env.example .env   (then edit DATABASE_URL)

If no credentials are provided, the script still runs the scrape part and shows
the structured data, then skips persistence with a warning.
"""
import json
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import JustETFScraper_modern as scraper   # noqa: E402
import postgres_store                     # noqa: E402


def main() -> int:
    isin = sys.argv[1] if len(sys.argv) > 1 else "IE00B4L5Y983"
    language = sys.argv[2] if len(sys.argv) > 2 else "en"

    # 1. Scrape with the classic API (fixed string output - unchanged)
    print("1. scrape() - formatted string output (backward compatible)")
    print("-" * 60)
    result = scraper.scrape(isin, language)
    if result == -1:
        print("Scrape failed, aborting.")
        return 1

    # 2. Scrape again as structured data (from cache, so this is instant)
    print("\n2. getDataDict() - structured data")
    print("-" * 60)
    data = scraper.getDataDict(isin, language)
    if data == -1:
        print("Structured scrape failed, aborting.")
        return 1
    print(json.dumps(data, indent=2, ensure_ascii=False))

    # 3. Persist on PostgreSQL
    if not postgres_store.is_configured():
        print("\n3. PostgreSQL persistence SKIPPED (DATABASE_URL not set)")
        return 0
    print("\n3. store_etf() - persisting on PostgreSQL")
    print("-" * 60)
    if postgres_store.init_schema() == -1:
        return 1
    if postgres_store.store_etf(data) == -1:
        return 1
    print(f"Stored {data['isin']} ({data['language']})")

    # 4. Query it back and verify
    print("\n4. get_etf() + history() - querying back")
    print("-" * 60)
    stored = postgres_store.get_etf(isin, language)
    if isinstance(stored, int):
        return 1
    print(json.dumps(stored, indent=2, ensure_ascii=False))

    matches = (
        stored["isin"] == data["isin"]
        and stored["name"] == data["name"]
        and stored["num_holdings"] == data["num_holdings"]
        and stored["top_10_weight_pct"] == data["top_10_weight_pct"]
        and len(stored["holdings"]) == len(data["holdings"])
    )
    print(f"\nStored data matches: {matches}")

    hist = postgres_store.history(isin)
    if isinstance(hist, list):
        print(f"History entries for {isin}: {len(hist)}")
        for row in hist[:3]:
            print(f"  {row['scraped_at']} ({row['language']}): "
                  f"holdings={row['num_holdings']}, top10={row['top10_weight_pct']}")

    postgres_store.close_pool()
    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
