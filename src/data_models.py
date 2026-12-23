#!/usr/bin/env python3
"""
data_models - normalization layer for JustETF scraped data

Converts the raw parser output (dict of strings / tuples) into clean,
JSON-serializable Python objects:

- percentages ("5.79%", "5,79%") -> float (Italian decimal comma handled)
- number of holdings             -> int (thousand separators removed)
- general data keys              -> snake_case
- missing values                 -> None (not "-")

No third-party dependencies, no network access.
"""
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


# Canonical snake_case names for the parsed "general" data keys.
# Keys produced by JustETFParser are Title Case (e.g. "Index Name"),
# canonical keys below follow the structured data contract.
GENERAL_KEY_MAP = {
    "Index Name": "index",
    "Investment Focus": "investment_focus",
    "Fund Size": "fund_size",
    "Ter": "ter",
    "Replication Method": "replication",  # preferred over "Replication"
    "Replication": "replication",         # fallback when Method is absent
    "Legal Structure": "legal_structure",
    "Strategy Risk": "strategy_risk",
    "Sustainable": "sustainable",
    "Fund Currency": "fund_currency",
    "Currency Hedge": "currency_hedged",
    "Volatility 1 Year": "volatility_1y",
    "Volatility 3 Years": "volatility_3y",
    "Volatility 5 Years": "volatility_5y",
    "Launch Date": "launch_date",
    "Distribution Policy": "distribution_policy",
    "Distribution Frequency": "distribution_frequency",
    "Domicile Country": "fund_domicile",
    "Fund Provider": "fund_provider",
}

# When two raw parser keys map to the same canonical key, this one wins
_PREFERRED_RAW_KEYS = {
    "replication": "Replication Method",
}

# Values that mean "no data" in the site markup
_MISSING = {"", "-", "n/a", "na", "n.d."}


def _utcnow_iso() -> str:
    """Current UTC time as ISO-8601 string, e.g. '2026-11-07T10:00:00Z'."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_missing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value.strip().lower() in _MISSING)


def _pct_to_float(value: Any) -> Optional[float]:
    """
    Convert a percentage string to float.

    "5.79%"  -> 5.79      (English)
    "5,79%"  -> 5.79      (Italian, decimal comma)
    "-", ""  -> None      (missing data)
    """
    if _is_missing(value):
        return None
    cleaned = str(value).replace(",", ".").replace("%", "").strip()
    try:
        return float(cleaned)
    except ValueError:
        return None


def _count_to_int(value: Any) -> Optional[int]:
    """
    Convert a holdings count to int, removing locale thousand separators
    ("1,249" / "1.249" / "1249" -> 1249). Missing values -> None.
    """
    if _is_missing(value):
        return None
    cleaned = str(value).replace(",", "").replace(".", "").strip()
    try:
        return int(cleaned)
    except ValueError:
        return None


def _locale_amount_to_float(value: Any,
                            language: Optional[str]) -> Optional[float]:
    """
    Convert a published amount to a number, interpreting separators by locale.

    en: thousands "," and decimal "."  -> "131,982" -> 131982
    it: thousands "." and decimal ","  -> "131.982" -> 131982
    Missing/placeholder values ("-", "", "n/a") -> None. Integral amounts are
    returned as int so the JSON matches the published table.
    """
    if _is_missing(value):
        return None
    text = re.sub(r"[^0-9,.\-+]", "", str(value))
    if not text:
        return None
    if (language or "en").lower() == "it":
        text = text.replace(".", "").replace(",", ".")
    else:
        text = text.replace(",", "")
    try:
        number = float(text)
    except ValueError:
        return None
    return int(number) if number.is_integer() else number


def _snake_case(name: str) -> str:
    """'Index Name' -> 'index_name', 'Ter' -> 'ter'."""
    return re.sub(r"\s+", "_", str(name).strip().lower())


def _clean_string(value: Any) -> Optional[str]:
    """Strip whitespace; return None for missing/placeholder values."""
    if _is_missing(value):
        return None
    cleaned = str(value).strip()
    return cleaned or None


def normalise(raw: Dict, isin: Optional[str] = None,
              language: Optional[str] = None,
              scraped_at: Optional[str] = None) -> Dict:
    """
    Normalize raw parser output (see JustETFScraper_modern.JustETFParser.data)
    into the structured, JSON-serializable dict:

    {
      "isin", "language", "name", "ticker", "url",
      "num_holdings": int | None,
      "top_10_weight_pct": float | None,
      "holdings":  [{"name": str, "weight_pct": float}, ...] (max 10),
      "countries": [{"name": str, "weight_pct": float}, ...] (max 5),
      "sectors":   [{"name": str, "weight_pct": float}, ...] (max 5),
      "general":   {snake_case keys -> string values},
      "scraped_at": ISO-8601 UTC timestamp
    }

    `isin` and `language` override the values parsed from the page title
    (which can be missing or unreliable); `scraped_at` overrides the
    auto-generated UTC timestamp (mainly for tests).
    """
    isin = isin or raw.get("isin")
    name = _clean_string(raw.get("name"))
    ticker = _clean_string(raw.get("ticker"))

    holdings: List[Dict] = []
    for h_name, h_pct in raw.get("holdings", [])[:10]:
        holdings.append({
            "name": _clean_string(h_name),
            "weight_pct": _pct_to_float(h_pct),
        })

    countries: List[Dict] = []
    for c_name, c_pct in raw.get("countries", [])[:5]:
        countries.append({
            "name": _clean_string(c_name),
            "weight_pct": _pct_to_float(c_pct),
        })

    sectors: List[Dict] = []
    for s_name, s_pct in raw.get("sectors", [])[:5]:
        sectors.append({
            "name": _clean_string(s_name),
            "weight_pct": _pct_to_float(s_pct),
        })

    # --- General data ------------------------------------------------
    raw_general = raw.get("general", {})
    general: Dict[str, Any] = {canonical: None for canonical in GENERAL_KEY_MAP.values()}
    for raw_key, raw_value in raw_general.items():
        canonical = GENERAL_KEY_MAP.get(raw_key, _snake_case(raw_key))
        # Don't overwrite already-set values (dedupes variant raw keys)
        if general.get(canonical) is None:
            general[canonical] = _clean_string(raw_value)
    # When two raw keys map to the same canonical key, the preferred one wins
    # (e.g. "Replication Method" = "Optimized sampling" over "Replication")
    for canonical, preferred_raw in _PREFERRED_RAW_KEYS.items():
        if preferred_raw in raw_general:
            general[canonical] = _clean_string(raw_general[preferred_raw])

    result = {
        "isin": isin,
        "language": language,
        "name": name,
        "ticker": ticker,
        "url": get_url(isin, language) if isin and language else None,
        "num_holdings": _count_to_int(raw.get("num_holdings")),
        "top_10_weight_pct": _pct_to_float(raw.get("top_holdings_pct")),
        "holdings": holdings,
        "countries": countries,
        "sectors": sectors,
        "general": general,
        "scraped_at": scraped_at or _utcnow_iso(),
    }
    return result


def get_url(isin: Optional[str], language: Optional[str]) -> Optional[str]:
    """Rebuild the JustETF profile URL (avoids importing the scraper here)."""
    if not isin or not language:
        return None
    return f"https://www.justetf.com/{language.lower()}/etf-profile.html?isin={isin.upper()}#overview"


def normalise_popular(raw_rows: List[Dict],
                      language: Optional[str] = None,
                      scraped_at: Optional[str] = None) -> Dict:
    """
    Normalize the popular-ETF rows parsed from the JustETF home page
    (see JustETFScraper_modern.PopularETFsParser) into the payload served by
    GET /etfs/popular:

    {
      "language": "en" | "it",
      "source_url": home page used as source,
      "scraped_at": ISO-8601 UTC timestamp,
      "count": int,
      "etfs": [
        {"rank": 1, "isin", "name", "url",
         "fund_size_m_eur": number | None,
         "ter_pct": float | None,
         "return_1y_pct": float | None},
        ...
      ]
    }

    `rank` follows the published document order (1-based); it is never
    reordered by fund size. Numeric strings are interpreted according to
    `language`; missing values become None.
    """
    language = (language or "en").lower()
    etfs: List[Dict[str, Any]] = []
    for rank, row in enumerate(raw_rows or [], start=1):
        isin = _clean_string(row.get("isin"))
        isin = isin.upper() if isin else None
        etfs.append({
            "rank": rank,
            "isin": isin,
            "name": _clean_string(row.get("name")),
            "url": get_url(isin, language) if isin else None,
            "fund_size_m_eur": _locale_amount_to_float(
                row.get("fund_size_m_eur"), language),
            "ter_pct": _pct_to_float(row.get("ter_pct")),
            "return_1y_pct": _pct_to_float(row.get("return_1y_pct")),
        })
    return {
        "language": language,
        "source_url": f"https://www.justetf.com/{language}/",
        "scraped_at": scraped_at or _utcnow_iso(),
        "count": len(etfs),
        "etfs": etfs,
    }



# =============================================================================
# Offline self-test using the local fixture HTML files (no network)
# =============================================================================
if __name__ == "__main__":
    import sys
    import os

    # Allow importing the scraper when run from anywhere
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from JustETFScraper_modern import _parse_html  # noqa: E402

    resources = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "resources")

    fixtures = [
        ("etf_IE00B4L5Y983_en.html", "IE00B4L5Y983", "en"),
        ("etf_IE00B4L5Y983_it.html", "IE00B4L5Y983", "it"),
        ("etf_IE00B4ND3602_en.html", "IE00B4ND3602", "en"),
    ]

    failures = 0

    def check(condition: bool, description: str) -> None:
        global failures
        status = "PASS" if condition else "FAIL"
        print(f"  [{status}] {description}")
        if not condition:
            failures += 1

    for filename, isin, language in fixtures:
        path = os.path.join(resources, filename)
        if not os.path.exists(path):
            print(f"\nFixture not found: {path} (skipped)")
            print("  Regenerate fixtures offline-capable self-tests with e.g.:")
            print("    from JustETFScraper_modern import getFile")
            print("    html = getFile('IE00B4L5Y983', 'en')")
            continue

        print(f"\n{filename}")
        print("-" * 60)
        with open(path, encoding="utf8") as f:
            raw = _parse_html(f.read())
        data = normalise(raw, isin=isin, language=language, scraped_at="2026-11-07T10:00:00Z")

        # JSON-serializable check
        try:
            import json
            json.dumps(data)
            check(True, "output is JSON-serializable")
        except (TypeError, ValueError):
            check(False, "output is JSON-serializable")

        check(data["isin"] == isin, f"isin == {isin}")
        check(data["language"] == language, f"language == {language}")
        check(isinstance(data["name"], str) and len(data["name"]) > 0, "name is a non-empty string")
        check(isinstance(data["url"], str) and language in data["url"] and isin in data["url"], "url contains isin/language")
        check(isinstance(data["general"], dict), "general is a dict")

        if isin == "IE00B4L5Y983":
            check(data["num_holdings"] == 1249, "num_holdings == 1249 (int)")
            check(isinstance(data["num_holdings"], int), "num_holdings is int")
            check(data["top_10_weight_pct"] == 27.78, "top_10_weight_pct == 27.78 (decimal comma ok)")
            check(isinstance(data["top_10_weight_pct"], float), "top_10_weight_pct is float")
            check(len(data["holdings"]) == 10, "10 holdings")
            check(data["holdings"][0]["weight_pct"] == 5.79, "first holding weight == 5.79")
            check(all(isinstance(h["weight_pct"], float) for h in data["holdings"]), "all holding weights are float")
            check(len(data["countries"]) == 5 and len(data["sectors"]) == 5, "5 countries / 5 sectors")
            check(data["countries"][0]["weight_pct"] == 70.81, "US weight == 70.81")
            check(data["general"]["index"] == "MSCI World", "general.index == 'MSCI World'")
            check(data["general"]["replication"] == raw["general"].get("Replication Method"),
                  "general.replication prefers 'Replication Method'")
            check(data["general"]["ter"] == "0.20% p.a." or data["general"]["ter"] == "0,20% annuo",
                  "general.ter is a string (kept as string)")
            check(data["general"]["fund_domicile"] is not None and len(data["general"]["fund_domicile"]) > 0,
                  "general.fund_domicile is a non-empty string (localized)")
        else:
            # Gold ETC: no holdings
            check(data["num_holdings"] is None, "num_holdings is None (no holdings)")
            check(data["top_10_weight_pct"] is None, "top_10_weight_pct is None")
            check(data["holdings"] == [] and data["countries"] == [] and data["sectors"] == [],
                  "empty holdings/countries/sectors lists")

    print("\n" + "=" * 60)
    if failures:
        print(f"SELF-TEST FAILED: {failures} check(s) failed")
        sys.exit(1)
    if failures == 0 and not any(os.path.exists(os.path.join(resources, f[0])) for f in fixtures):
        print("SELF-TEST SKIPPED: no fixture HTML files found in resources/")
        sys.exit(0)
    print("SELF-TEST OK: all checks passed")
