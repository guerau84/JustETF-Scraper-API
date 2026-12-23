#!/usr/bin/env python3
"""
JustETF Scraper API - Modern version with data-testid parsing
Compatible interface with the original JustETFScraper module
"""
import os
import gzip
import re
import socket
import threading
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from html.parser import HTMLParser
from typing import Dict, List, Optional, Any, Tuple, Union

from data_models import normalise, normalise_popular


# Constants
USELESS_DATA = 184
SUPPORTED_LANGUAGES = ["en", "it"]
DEFAULT_CACHE_TTL_SECONDS = 300.0
DEFAULT_UPSTREAM_TIMEOUT_SECONDS = 15.0
MAX_CACHE_AGE_SECONDS = 86400.0


def _env_float(name: str, default: float) -> float:
    """Read a float from the environment, falling back to `default`."""
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


# In-memory cache TTL and upstream timeout are configurable (see .env.example).
CACHE_TTL_SECONDS = max(0.0, _env_float("ETF_API_CACHE_TTL", DEFAULT_CACHE_TTL_SECONDS))
UPSTREAM_TIMEOUT_SECONDS = max(1.0, _env_float(
    "ETF_API_UPSTREAM_TIMEOUT", DEFAULT_UPSTREAM_TIMEOUT_SECONDS))


# =============================================================================
# Typed errors
# =============================================================================
# The HTTP API needs to map failures to correct status codes. The classic
# functions (`scrape`, `getDataDict`) keep their old "-1 on any error"
# contract by catching these exceptions internally.

class ETFError(Exception):
    """Base class for all typed scraper errors."""


class UnsupportedLanguageError(ETFError):
    """The requested language is not supported."""


class InvalidISINError(ETFError):
    """The ISIN does not have a valid format."""


class ETFNotFoundError(ETFError):
    """JustETF does not know the ISIN (404 or search/error page)."""


class UpstreamTimeoutError(ETFError):
    """The request against JustETF timed out."""


class UpstreamError(ETFError):
    """Any other upstream failure (HTTP 403/5xx, network error, ...)."""

    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code

# Language-specific strings (kept for compatibility)
SPLIT_HASH_MAP = {
    "en": ["Top 10 Holdings", "Basics </h2>", "Countries", "Sectors", "Show more", "out of ", "Basics"],
    "it": ["Prime 10 partecipazioni", "Indicatore sintetico di spesa (TER)", "Paesi", "Settori", "Mostra di più", "su ", "Nozioni di base"]
}

OUTPUT_HASH_MAP = {
    "en": ["FINAL DATA:", "Number of holdings:", ", the percentage of the top 10 holdings within the ETF:",
           "The holdings to which the ETF is most exposed are:", "The countries to which the ETF is most exposed are:",
           "The sectors to which the ETF is most exposed are:", "Holding", "with the percentage of", "See more:"],
    "it": ["DATI FINALI:", "Numero di partecipazioni:", ", la percentuale delle prime 10 partecipazioni dell'ETF è:",
           "Le partecipazioni alle quali l'ETF è maggiormente esposto sono:",
           "Gli stati ai quali l'ETF è maggiormente esposto sono:", "I settori ai quali l'ETF è maggiormente esposto sono:",
           "Partecipazione", "con la percentuale di", "Esplora:"]
}

INPUT_HASH_MAP = {"en": "Insert the ETF's ISIN", "it": "Inserisci l'ISIN dell'ETF"}

GENERAL_DATA_HASH_MAP = {
    "en": ["Index", "Investment focus", "Fund size", "Total expense ratio", "Replication", "Legal structure",
           "Strategy risk", "Sustainability", "Fund currency", "Currency risk", "Volatility 1 year (in EUR)",
           "Inception/ Listing Date", "Distribution policy", "Distribution frequency", "Fund domicile", "Fund Provider", "General data:"],
    "it": ["Indice", "Focus di investimento", "Dimensione del fondo", "Indicatore sintetico di spesa (TER)", "Replicazione",
           "Struttura legale", "Rischio di strategia", "Sostenibilità", "Valuta dell'ETF", "Rischio di cambio", "Volatilità ad 1 anno (in EUR)",
           "Data di lancio/ quotazione", "Politica di distribuzione", "Frequenza di distribuzione", "Domicilio del fondo", "Emittente", "Dati generali:"]
}

DATA_NOT_FOUND_HASH_MAP = {
    "en": ["Data not found", "It is impossible to retrieve the holdings data."],
    "it": ["Dati non disponibili", "Impossibile reperire i dati riferiti alle partecipazioni dell'ETF"]
}

# Global cache for parsed data: {cache_key: (epoch_timestamp, raw_data)}
# Entries expire according to CACHE_TTL_SECONDS (or a per-call max_age).
_parsed_cache: Dict[str, Tuple[float, Dict]] = {}
_cache_lock = threading.Lock()


def _cache_key(isin: str, language: str) -> str:
    return f"{isin.upper()}_{language.lower()}"


def _normalise_max_age(max_age: Optional[float]) -> float:
    """Return a safe TTL in seconds (defaults to CACHE_TTL_SECONDS)."""
    if max_age is None:
        return CACHE_TTL_SECONDS
    try:
        value = float(max_age)
    except (TypeError, ValueError):
        return CACHE_TTL_SECONDS
    return max(0.0, min(value, MAX_CACHE_AGE_SECONDS))


def _cache_lookup(key: str, max_age: Optional[float] = None) -> Optional[Tuple[Dict, float]]:
    """
    Return (raw_data, timestamp) when the entry is still fresh, else None.

    A max_age of 0 always misses, which is how `fresh=true` bypasses the
    in-memory cache. Legacy entries stored as a plain dict are accepted.
    """
    ttl = _normalise_max_age(max_age)
    now = time.time()
    with _cache_lock:
        entry = _parsed_cache.get(key)
    if entry is None:
        return None
    if isinstance(entry, tuple) and len(entry) == 2:
        timestamp, data = entry
    else:  # defensive: tolerate the old {key: data} layout
        timestamp, data = now, entry
    if ttl <= 0 or (now - float(timestamp)) >= ttl:
        return None
    return data, float(timestamp)


def _cache_store(key: str, data: Dict) -> float:
    """Store raw parsed data and return the timestamp used for the entry."""
    timestamp = time.time()
    with _cache_lock:
        _parsed_cache[key] = (timestamp, data)
    return timestamp


def clear_cache(isin: Optional[str] = None, language: Optional[str] = None) -> int:
    """
    Clear the in-memory parsed-data cache.

    With no arguments the whole cache is cleared. With `isin` (and optionally
    `language`) only the matching entries are removed. Returns 0.
    """
    with _cache_lock:
        if isin is None:
            _parsed_cache.clear()
        elif language is not None:
            _parsed_cache.pop(_cache_key(isin, language), None)
        else:
            prefix = f"{isin.upper()}_"
            for key in [k for k in _parsed_cache if k.startswith(prefix)]:
                _parsed_cache.pop(key, None)
    return 0


def _epoch_to_iso(timestamp: float) -> str:
    """Convert a POSIX timestamp to the ISO-8601 UTC format used by data_models."""
    return datetime.fromtimestamp(float(timestamp), timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


class JustETFParser(HTMLParser):
    """HTML Parser that extracts data from JustETF using data-testid attributes"""
    
    def __init__(self):
        super().__init__()
        self.data = {
            'name': None,
            'ticker': None,
            'isin': None,
            'top_holdings_pct': None,
            'num_holdings': None,
            'holdings': [],
            'countries': [],
            'sectors': [],
            'general': {}
        }
        self._current_tag = None
        self._current_attrs = {}
        self._in_title = False
        self._in_holding_name = False
        self._in_country_name = False
        self._in_sector_name = False
        self._in_fund_size_cell = False
        self._fund_size_capture_next = False  # True after label, capture next td content
        self._current_holding_name = None
        self._current_country_name = None
        self._current_sector_name = None
        self._holding_name_buffer = []
        self._fund_size_buffer = []
        
    def handle_starttag(self, tag, attrs):
        self._current_tag = tag
        self._current_attrs = dict(attrs)
        testid = self._current_attrs.get('data-testid', '')
        
        if tag == 'title':
            self._in_title = True
        elif testid == 'tl_etf-holdings_top-holdings_link_name':
            self._in_holding_name = True
            self._holding_name_buffer = []
        elif testid == 'tl_etf-holdings_countries_value_name':
            self._in_country_name = True
        elif testid == 'tl_etf-holdings_sectors_value_name':
            self._in_sector_name = True
        elif testid == 'etf-basics_label_fund-size':
            # After this label, the NEXT td will contain the fund size
            self._fund_size_capture_next = True
        elif self._fund_size_capture_next and tag == 'td':
            # This is the value cell for fund size
            self._in_fund_size_cell = True
            self._fund_size_capture_next = False
            self._fund_size_buffer = []
            
    def handle_data(self, data):
        data = data.strip()
        if not data:
            return
            
        testid = self._current_attrs.get('data-testid', '')
        
        if self._in_title and self._current_tag == 'title':
            parts = [p.strip() for p in data.split('|')]
            if len(parts) >= 3:
                self.data['name'] = parts[0]
                self.data['ticker'] = parts[1]
                self.data['isin'] = parts[2]
            elif len(parts) == 2:
                self.data['name'] = parts[0]
                self.data['ticker'] = parts[1]
            self._in_title = False
            
        # Holdings - capture all text within the link (including nested spans)
        elif self._in_holding_name:
            self._holding_name_buffer.append(data)
            
        elif testid == 'tl_etf-holdings_top-holdings_value_percentage' and self._current_holding_name:
            self.data['holdings'].append((self._current_holding_name, data))
            self._current_holding_name = None
            
        # Countries
        elif testid == 'tl_etf-holdings_countries_value_percentage' and self._current_country_name:
            self.data['countries'].append((self._current_country_name, data))
            self._current_country_name = None
        elif self._in_country_name and testid == 'tl_etf-holdings_countries_value_name':
            self._current_country_name = data
            
        # Sectors
        elif testid == 'tl_etf-holdings_sectors_value_percentage' and self._current_sector_name:
            self.data['sectors'].append((self._current_sector_name, data))
            self._current_sector_name = None
        elif self._in_sector_name and testid == 'tl_etf-holdings_sectors_value_name':
            self._current_sector_name = data
            
        # Top holdings weight
        elif testid == 'tl_etf-holdings_top-holdings_weight':
            self.data['top_holdings_pct'] = data
            
        # Number of holdings
        elif testid == 'tl_etf-holdings_top-holdings_count':
            # Format: "out of 1,249" (en) / "su 1.249" (it) - get the last number
            # allow both ',' and '.' as thousand separators
            matches = re.findall(r'[\d.,]+', data)
            if matches:
                self.data['num_holdings'] = matches[-1].replace(',', '').replace('.', '')
                
        # Fund size - capture text in the value cell
        elif self._in_fund_size_cell:
            self._fund_size_buffer.append(data)
            
        # General data values
        elif testid and testid.startswith('tl_etf-basics_value_'):
            key = testid.replace('tl_etf-basics_value_', '').replace('-', ' ').title()
            # Skip the fund-size_indicator as we capture fund size differently
            if not key.endswith('Indicator'):
                self.data['general'][key] = data
            
        # Risk section - volatility values
        elif self._current_tag == 'td' and 'yearVolatility' in self._current_attrs.get('id', ''):
            self.data['general']['Volatility 1 Year'] = data
        elif self._current_tag == 'td' and 'threeYearVolatility' in self._current_attrs.get('id', ''):
            self.data['general']['Volatility 3 Years'] = data
        elif self._current_tag == 'td' and 'fiveYearVolatility' in self._current_attrs.get('id', ''):
            self.data['general']['Volatility 5 Years'] = data
            
    def handle_endtag(self, tag):
        # When we exit the holding name link, finalize the name
        if self._in_holding_name and tag == 'a':
            self._in_holding_name = False
            if self._holding_name_buffer:
                # Join all text fragments (e.g., from nested spans)
                self._current_holding_name = ' '.join(self._holding_name_buffer).strip()
            self._holding_name_buffer = []
        elif self._in_country_name and tag == 'td':
            self._in_country_name = False
        elif self._in_sector_name and tag == 'td':
            self._in_sector_name = False
        elif self._in_fund_size_cell and tag == 'td':
            self._in_fund_size_cell = False
            if self._fund_size_buffer:
                # The fund size is the first non-label text
                for text in self._fund_size_buffer:
                    if text and not text.lower().startswith('fund size'):
                        self.data['general']['Fund Size'] = text
                        break
            self._fund_size_buffer = []
            
        self._current_tag = None
        self._current_attrs = {}


# =============================================================================
# Popular ETFs published on the home page
# =============================================================================

# Localised h2 of the "popular ETFs and stocks" section (verified 2026-12-23
# against https://www.justetf.com/{en,it}/).
POPULAR_SECTION_TITLES = {
    "en": "Popular ETFs and stocks",
    "it": "ETF e azioni più popolari",
}

_ETF_PROFILE_MARKER = "etf-profile.html?isin="


def _normalise_text(text: str) -> str:
    """Collapse whitespace so markup line breaks do not affect comparisons."""
    return " ".join(str(text).split())


def _isin_from_href(href: str) -> Optional[str]:
    """Extract the ISIN from an etf-profile link, or None for other links."""
    if not href or _ETF_PROFILE_MARKER not in href:
        return None
    values = parse_qs(urlparse(href).query).get("isin") or []
    isin = values[0].strip().upper() if values else ""
    return isin or None


class PopularETFsParser(HTMLParser):
    """
    Extract the popular-ETF table from the JustETF home page.

    The section has no id/data-testid, so it is identified by combining two
    anchors: the localised h2 (POPULAR_SECTION_TITLES) and the first table
    after it whose rows link to ``etf-profile.html?isin=...``. The sibling
    stocks table links to ``stock-profiles/`` and is discarded by construction.
    Rows are returned in document order as dicts with the raw cell strings:
    ``isin``, ``name``, ``fund_size_m_eur``, ``ter_pct``, ``return_1y_pct``.
    """

    def __init__(self, language: str = "en"):
        super().__init__()
        self.language = (language or "en").lower()
        self.rows: List[Dict[str, str]] = []
        self._in_h2 = False
        self._h2_text: List[str] = []
        self._section_seen = False
        self._done = False
        self._in_table = False
        self._in_thead = False
        self._table_rows: List[Dict[str, str]] = []
        self._in_row = False
        self._row_cells: List[str] = []
        self._row_hrefs: List[str] = []
        self._in_cell = False
        self._cell_text: List[str] = []

    def _expected_title(self) -> str:
        return POPULAR_SECTION_TITLES.get(
            self.language, POPULAR_SECTION_TITLES["en"])

    def handle_starttag(self, tag, attrs):
        if self._done:
            return
        attrs = dict(attrs)
        if tag == "h2" and not self._section_seen:
            self._in_h2 = True
            self._h2_text = []
            return
        if not self._section_seen:
            return
        if tag == "table":
            self._in_table = True
            self._table_rows = []
        elif self._in_table and tag == "thead":
            self._in_thead = True
        elif self._in_table and tag == "tr":
            self._in_row = True
            self._row_cells = []
            self._row_hrefs = []
        elif self._in_row and tag == "td":
            self._in_cell = True
            self._cell_text = []
        elif self._in_row and tag == "a":
            href = attrs.get("href", "")
            if href:
                self._row_hrefs.append(href)

    def handle_data(self, data):
        if self._done:
            return
        if self._in_h2:
            self._h2_text.append(data)
        elif self._in_cell:
            self._cell_text.append(data)

    def handle_endtag(self, tag):
        if self._done:
            return
        if tag == "h2" and self._in_h2:
            self._in_h2 = False
            if _normalise_text("".join(self._h2_text)) == \
                    _normalise_text(self._expected_title()):
                self._section_seen = True
            return
        if not self._section_seen:
            return
        if tag == "td" and self._in_cell:
            self._in_cell = False
            self._row_cells.append(_normalise_text("".join(self._cell_text)))
            self._cell_text = []
        elif tag == "tr" and self._in_row:
            self._in_row = False
            if not self._in_thead:
                self._close_row()
        elif tag == "thead" and self._in_thead:
            self._in_thead = False
        elif tag == "table" and self._in_table:
            self._in_table = False
            self._close_table()

    def _close_row(self) -> None:
        isin = None
        for href in self._row_hrefs:
            isin = _isin_from_href(href)
            if isin:
                break
        if not isin:
            return
        cells = self._row_cells
        self._table_rows.append({
            "isin": isin,
            "name": cells[0] if len(cells) > 0 else "",
            "fund_size_m_eur": cells[1] if len(cells) > 1 else "",
            "ter_pct": cells[2] if len(cells) > 2 else "",
            "return_1y_pct": cells[3] if len(cells) > 3 else "",
        })

    def _close_table(self) -> None:
        # Accept only a table with at least one ETF row; otherwise keep
        # looking at the next table after the heading.
        if self._table_rows:
            self.rows = self._table_rows
            self._done = True


def _parse_popular_html(html: str, language: str) -> List[Dict[str, str]]:
    """Parse the popular-ETF table; empty list when the section is absent."""
    parser = PopularETFsParser(language=language)
    parser.feed(html)
    return parser.rows


def _fetch_url(url: str) -> str:
    """Fetch a JustETF page, raising typed errors on failure."""
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.9,it;q=0.8',
        'Accept-Encoding': 'gzip, deflate, br',
        'Connection': 'keep-alive',
        'Upgrade-Insecure-Requests': '1',
        'Sec-Fetch-Dest': 'document',
        'Sec-Fetch-Mode': 'navigate',
        'Sec-Fetch-Site': 'none',
        'Sec-Fetch-User': '?1',
        'Cache-Control': 'max-age=0',
    }
    
    req = Request(url, headers=headers)
    try:
        with urlopen(req, timeout=UPSTREAM_TIMEOUT_SECONDS) as response:
            content = response.read()
            if content[:2] == b'\x1f\x8b':
                content = gzip.decompress(content)
            return content.decode('utf-8')
    except HTTPError as e:
        raise UpstreamError(
            f"JustETF returned HTTP {e.code} for {url}", status_code=e.code) from e
    except (TimeoutError, socket.timeout) as e:
        raise UpstreamTimeoutError(
            f"JustETF request timed out after {UPSTREAM_TIMEOUT_SECONDS:.0f}s") from e
    except URLError as e:
        reason = getattr(e, 'reason', e)
        if isinstance(reason, (TimeoutError, socket.timeout)) or \
                'timed out' in str(reason).lower():
            raise UpstreamTimeoutError(
                f"JustETF request timed out after {UPSTREAM_TIMEOUT_SECONDS:.0f}s") from e
        raise UpstreamError(f"Could not reach JustETF: {reason}") from e
    except OSError as e:
        raise UpstreamError(f"Could not reach JustETF: {e}") from e


def _fetch_html(isin: str, language: str) -> str:
    """Fetch ETF HTML from JustETF, raising typed errors on failure."""
    url = f"https://www.justetf.com/{language}/etf-profile.html?isin={isin.upper()}#overview"
    try:
        return _fetch_url(url)
    except UpstreamError as e:
        # Keep the historical contract for profiles: an unknown ISIN is a 404.
        if e.status_code == 404:
            raise ETFNotFoundError(f"ETF not found on JustETF: {isin}") from e
        raise


def _fetch_homepage(language: str) -> str:
    """Fetch the JustETF home page for a language, raising typed errors."""
    return _fetch_url(f"https://www.justetf.com/{language}/")


def _parse_html(html: str) -> Dict:
    """Parse HTML and return structured data"""
    parser = JustETFParser()
    parser.feed(html)
    return parser.data


def _validate_language(language: str) -> None:
    if language not in SUPPORTED_LANGUAGES:
        raise UnsupportedLanguageError("The selected language is not implemented yet")


def validate_language(language: str) -> None:
    """Public language-only validation (raises UnsupportedLanguageError)."""
    _validate_language((language or "").lower())


def _validate_or_raise(isin: str, language: str) -> None:
    """Validate language and ISIN format, raising a typed error on failure."""
    _validate_language(language)
    if not ((len(isin) == 12) and (not isin[0].isnumeric()) and (not isin[1].isnumeric())):
        raise InvalidISINError("Bad ISIN format, please check the ISIN code")


def validate(isin: str, language: str) -> None:
    """Public validation helper (raises ETFError subclasses)."""
    _validate_or_raise((isin or "").upper(), (language or "").lower())


def _ensure_valid_data(data: Dict, isin: str) -> None:
    """Reject search/error pages that JustETF returns for unknown ISINs."""
    name = data.get('name')
    if not name or 'ETF Screener' in str(name):
        raise ETFNotFoundError(f"ETF not found on JustETF: {isin}")


def _get_raw_data_with_meta(isin: str, language: str,
                            max_age: Optional[float] = None) -> Tuple[Dict, float, bool]:
    """
    Typed core: return (raw parsed data, fetch timestamp, from_cache).

    Raises UnsupportedLanguageError, InvalidISINError, ETFNotFoundError,
    UpstreamTimeoutError or UpstreamError. This is the single place where the
    in-memory TTL cache is consulted.
    """
    isin = (isin or "").upper()
    language = (language or "").lower()
    _validate_or_raise(isin, language)

    cache_key = _cache_key(isin, language)
    cached = _cache_lookup(cache_key, max_age=max_age)
    if cached is not None:
        data, timestamp = cached
        _ensure_valid_data(data, isin)
        return data, timestamp, True

    html = _fetch_html(isin, language)
    data = _parse_html(html)
    _ensure_valid_data(data, isin)
    timestamp = _cache_store(cache_key, data)
    return data, timestamp, False


def _get_parsed_data(isin: str, language: str,
                     max_age: Optional[float] = None) -> Dict:
    """Backward-compatible helper: raw parsed data (raises typed errors)."""
    data, _, _ = _get_raw_data_with_meta(isin, language, max_age=max_age)
    return data


def get_data_with_meta(myISIN: str, myLanguage: str,
                       max_age: Optional[float] = None) -> Tuple[Dict, float, bool]:
    """
    Typed structured-data access with cache metadata.

    Returns (normalised dict, fetch timestamp, from_cache). Raises the same
    typed errors as `get_data()`. Used by the HTTP API for X-Data-Source /
    X-Cached-At headers.
    """
    isin = (myISIN or "").upper()
    language = (myLanguage or "").lower()
    raw, timestamp, from_cache = _get_raw_data_with_meta(
        isin, language, max_age=max_age)
    data = normalise(raw, isin=isin, language=language,
                     scraped_at=_epoch_to_iso(timestamp))
    return data, timestamp, from_cache


def get_data(myISIN: str, myLanguage: str,
             max_age: Optional[float] = None) -> Dict:
    """
    Scrape an ETF and return clean, structured data (dict / JSON-serializable).

    Unlike `getDataDict()`, this is the typed core: it raises
    UnsupportedLanguageError, InvalidISINError, ETFNotFoundError,
    UpstreamTimeoutError or UpstreamError instead of returning -1.
    """
    data, _, _ = get_data_with_meta(myISIN, myLanguage, max_age=max_age)
    return data


def _popular_cache_key(language: str) -> str:
    """Cache key of the popular list; cannot collide with ISIN_lang keys."""
    return f"popular_{language.lower()}"


def _get_popular_raw_with_meta(
        language: str,
        max_age: Optional[float] = None) -> Tuple[List[Dict], float, bool]:
    """
    Typed core for the popular-ETF list: (raw rows, timestamp, from_cache).

    Raises UnsupportedLanguageError before any network access,
    UpstreamTimeoutError or UpstreamError (also when the popular section is
    missing from an otherwise reachable home page).
    """
    language = (language or "").lower()
    _validate_language(language)

    cache_key = _popular_cache_key(language)
    cached = _cache_lookup(cache_key, max_age=max_age)
    if cached is not None:
        rows, timestamp = cached
        return rows, timestamp, True

    html = _fetch_homepage(language)
    rows = _parse_popular_html(html, language)
    if not rows:
        raise UpstreamError(
            "Popular ETF section not found on the JustETF home page")
    timestamp = _cache_store(cache_key, rows)
    return rows, timestamp, False


def get_popular_data_with_meta(
        language: str,
        max_age: Optional[float] = None) -> Tuple[Dict, float, bool]:
    """
    Typed popular-ETF access with cache metadata.

    Returns (normalised dict, fetch timestamp, from_cache). Mirror of
    `get_data_with_meta` for the home page list.
    """
    language = (language or "").lower()
    rows, timestamp, from_cache = _get_popular_raw_with_meta(
        language, max_age=max_age)
    data = normalise_popular(
        rows, language=language, scraped_at=_epoch_to_iso(timestamp))
    return data, timestamp, from_cache


def get_popular_data(language: str, max_age: Optional[float] = None) -> Dict:
    """
    Return the popular-ETF list as structured data (dict / JSON-serializable).

    Typed core for the home page list: raises UnsupportedLanguageError,
    UpstreamTimeoutError or UpstreamError instead of returning -1.
    """
    data, _, _ = get_popular_data_with_meta(language, max_age=max_age)
    return data


def getPopularETFs(language: str,
                   max_age: Optional[float] = None) -> Union[Dict, int]:
    """
    Legacy wrapper for the popular-ETF list: returns -1 instead of raising.

    Same error contract as getDataDict().
    """
    try:
        return get_popular_data(language, max_age=max_age)
    except ETFError as e:
        print(f"\nERROR: {e}")
        return -1
    except Exception as e:
        print("\nERROR: Unexpected error occurred while scraping the popular ETFs")
        print(f"DEBUG: The error the program runned in is \"{e}\"")
        return -1


def _validate_input(isin: str, language: str) -> bool:
    """Validate language and ISIN format. Prints an error message on failure."""
    try:
        _validate_or_raise(isin.upper(), language.lower())
        return True
    except ETFError as e:
        print(f"\nERROR: {e}")
        return False


def _map_general_data(general: Dict, language: str) -> List[str]:
    """Map parsed general data to expected output order"""
    # Mapping from parsed keys to expected keys
    key_mapping = {
        'en': {
            'Index Name': 'Index',
            'Investment Focus': 'Investment focus',
            'Fund Size': 'Fund size',
            'Ter': 'Total expense ratio',
            'Replication Method': 'Replication',
            'Replication': 'Replication',
            'Legal Structure': 'Legal structure',
            'Strategy Risk': 'Strategy risk',
            'Sustainable': 'Sustainability',
            'Fund Currency': 'Fund currency',
            'Currency Hedge': 'Currency risk',
            'Launch Date': 'Inception/ Listing Date',
            'Distribution Policy': 'Distribution policy',
            'Distribution Frequency': 'Distribution frequency',
            'Domicile Country': 'Fund domicile',
            'Fund Provider': 'Fund Provider',
        },
        'it': {
            'Index Name': 'Indice',
            'Investment Focus': 'Focus di investimento',
            'Fund Size': 'Dimensione del fondo',
            'Ter': 'Indicatore sintetico di spesa (TER)',
            'Replication Method': 'Replicazione',
            'Replication': 'Replicazione',
            'Legal Structure': 'Struttura legale',
            'Strategy Risk': 'Rischio di strategia',
            'Sustainable': 'Sostenibilità',
            'Fund Currency': 'Valuta dell\'ETF',
            'Currency Hedge': 'Rischio di cambio',
            'Launch Date': 'Data di lancio/ quotazione',
            'Distribution Policy': 'Politica di distribuzione',
            'Distribution Frequency': 'Frequenza di distribuzione',
            'Domicile Country': 'Domicilio del fondo',
            'Fund Provider': 'Emittente',
        }
    }
    
    mapping = key_mapping.get(language, key_mapping['en'])
    expected_keys = GENERAL_DATA_HASH_MAP[language][:-1]  # Exclude "General data:"
    
    result = []
    for expected_key in expected_keys:
        # Find the parsed key that maps to this expected key
        found = False
        for parsed_key, mapped_key in mapping.items():
            if mapped_key == expected_key and parsed_key in general:
                result.append(general[parsed_key])
                found = True
                break
        if not found:
            result.append("-")
    return result


# =============================================================================
# Public API Functions (compatible with original JustETFScraper)
# =============================================================================

def getSupportedLanguages() -> List[str]:
    """Return list of supported languages"""
    return SUPPORTED_LANGUAGES


def getOutputStringHashMap() -> Dict:
    """Return output string hashmap for formatting"""
    return OUTPUT_HASH_MAP


def getGeneralDataOutputHashMap() -> Dict:
    """Return general data output hashmap"""
    return GENERAL_DATA_HASH_MAP


def getInputHashMap() -> Dict:
    """Return input hashmap"""
    return INPUT_HASH_MAP


def getURL(ISIN: str, language: str) -> str:
    """Return the URL for the ETF on JustETF"""
    return f"https://www.justetf.com/{language}/etf-profile.html?isin={ISIN.upper()}#overview"


def getFile(ISIN: str, language: str) -> List[str]:
    """
    Download HTML and return as list of lines (for compatibility).
    This is the main entry point that fetches and caches data.
    """
    try:
        isin_upper = ISIN.upper()
        language_lower = language.lower()
        
        if language_lower not in SUPPORTED_LANGUAGES:
            print("\nERROR: The selected language is not implemented yet")
            return [-1]
            
        if not ((len(isin_upper) == 12) and (not isin_upper[0].isnumeric()) and (not isin_upper[1].isnumeric())):
            print("\nERROR: Bad ISIN format, please check the ISIN code")
            return [-1]
        
        html = _fetch_html(isin_upper, language_lower)
        
        # Save to resources for compatibility
        os.makedirs("../resources", exist_ok=True)
        with open("../resources/etf.html", 'w', encoding="utf8") as f:
            f.write(html)
        
        # Cache the parsed data
        _cache_store(_cache_key(isin_upper, language_lower), _parse_html(html))
        
        return html.split("\n")
    except ETFError as e:
        print(f"\nERROR: {e}")
        return ["-"]
    except Exception as e:
        print(f"The program runned into an unexpected error: {e}")
        return ["-"]


def cleanHtml() -> int:
    """Clean the HTML cache file"""
    try:
        if os.path.exists("../resources/etf.html"):
            with open("../resources/etf.html", 'w', encoding="utf8") as f:
                f.write("")
        return 0
    except Exception as e:
        print(f"The program runned into an unexpected error: {e}")
        return -1


def _ensure_cached(isin: str, language: str):
    """Ensure data is cached for the given ISIN/language"""
    cache_key = _cache_key(isin, language)
    if _cache_lookup(cache_key) is None:
        html = _fetch_html(isin, language)
        _cache_store(cache_key, _parse_html(html))


def getName(nameString: Union[List[str], str], singleFunctionCall: bool) -> str:
    """Get ETF name from HTML"""
    try:
        if singleFunctionCall:
            if isinstance(nameString, list):
                html = "\n".join(nameString)
            else:
                html = nameString
            parser = JustETFParser()
            parser.feed(html)
            return parser.data['name'] or "-"
        else:
            # In scrape() mode - but we don't have ISIN here, so parse from string
            parser = JustETFParser()
            parser.feed(nameString if isinstance(nameString, str) else "\n".join(nameString))
            return parser.data['name'] or "-"
    except Exception as e:
        print(f"The program runned into an unexpected error: {e}")
        return "-"


def getTicker(tickerString: Union[List[str], str], singleFunctionCall: bool) -> str:
    """Get ETF ticker from HTML"""
    try:
        if singleFunctionCall:
            if isinstance(tickerString, list):
                html = "\n".join(tickerString)
            else:
                html = tickerString
            parser = JustETFParser()
            parser.feed(html)
            return parser.data['ticker'] or "-"
        else:
            parser = JustETFParser()
            parser.feed(tickerString if isinstance(tickerString, str) else "\n".join(tickerString))
            return parser.data['ticker'] or "-"
    except Exception as e:
        print(f"The program runned into an unexpected error: {e}")
        return "-"


def getPercTenHoldings(tenHoldingsString: Union[List[str], str], language: str, singleFunctionCall: bool) -> List[str]:
    """Get number of holdings and top 10 percentage"""
    try:
        if singleFunctionCall:
            if isinstance(tenHoldingsString, list):
                html = "\n".join(tenHoldingsString)
            else:
                html = tenHoldingsString
            parser = JustETFParser()
            parser.feed(html)
            data = parser.data
        else:
            # This shouldn't be called in scrape mode without ISIN
            data = {'num_holdings': '-', 'top_holdings_pct': '-'}
            
        n_holdings = data.get('num_holdings', '-')
        perc = data.get('top_holdings_pct', '-')
        return [n_holdings, perc]
    except Exception as e:
        print(f"The program runned into an unexpected error: {e}")
        return ["-"]


def getHoldingsData(sHolding: Union[List[str], str], language: str, singleFunctionCall: bool) -> List[str]:
    """Get top 10 holdings as flat list [name1, pct1, name2, pct2, ...]"""
    try:
        if singleFunctionCall:
            if isinstance(sHolding, list):
                html = "\n".join(sHolding)
            else:
                html = sHolding
            parser = JustETFParser()
            parser.feed(html)
            data = parser.data
        else:
            data = {'holdings': []}
            
        holdings = data.get('holdings', [])
        result = []
        for name, pct in holdings[:10]:
            result.extend([name, pct])
        while len(result) < 20:
            result.append("")
        return result[:20]
    except Exception as e:
        print(f"The program runned into an unexpected error: {e}")
        return ["-"]


def getCountriesData(sCountries: Union[List[str], str], language: str, singleFunctionCall: bool) -> List[str]:
    """Get countries as flat list [name1, pct1, name2, pct2, ...]"""
    try:
        if singleFunctionCall:
            if isinstance(sCountries, list):
                html = "\n".join(sCountries)
            else:
                html = sCountries
            parser = JustETFParser()
            parser.feed(html)
            data = parser.data
        else:
            data = {'countries': []}
            
        countries = data.get('countries', [])
        result = []
        for name, pct in countries[:5]:
            result.extend([name, pct])
        while len(result) < 10:
            result.append("")
        return result[:10]
    except Exception as e:
        print(f"The program runned into an unexpected error: {e}")
        return ["-"]


def getSectorsData(sSectors: Union[List[str], str], language: str, singleFunctionCall: bool) -> List[str]:
    """Get sectors as flat list [name1, pct1, name2, pct2, ...]"""
    try:
        if singleFunctionCall:
            if isinstance(sSectors, list):
                html = "\n".join(sSectors)
            else:
                html = sSectors
            parser = JustETFParser()
            parser.feed(html)
            data = parser.data
        else:
            data = {'sectors': []}
            
        sectors = data.get('sectors', [])
        result = []
        for name, pct in sectors[:5]:
            result.extend([name, pct])
        while len(result) < 10:
            result.append("")
        return result[:10]
    except Exception as e:
        print(f"The program runned into an unexpected error: {e}")
        return ["-"]


def getGeneralInformations(sInformations: Union[List[str], str], language: str, singleFunctionCall: bool) -> List[str]:
    """Get general information as list in fixed order"""
    try:
        if singleFunctionCall:
            if isinstance(sInformations, list):
                html = "\n".join(sInformations)
            else:
                html = sInformations
            parser = JustETFParser()
            parser.feed(html)
            data = parser.data
        else:
            data = {'general': {}}
            
        general = data.get('general', {})
        return _map_general_data(general, language)
    except Exception as e:
        print(f"The program runned into an unexpected error: {e}")
        return ["-"]


def getDataDict(myISIN: str, myLanguage: str,
                max_age: Optional[float] = None) -> Union[Dict, int]:
    """
    Scrape an ETF and return clean, structured data (dict / JSON-serializable)
    instead of the formatted string produced by scrape().

    Error contract matches scrape(): returns -1 for unsupported language,
    bad ISIN format or non-existent ISIN. Internally this is a thin wrapper
    around the typed `get_data()`, which raises ETFError subclasses.

    Output shape (see data_models.normalise):
    {
      "isin", "language", "name", "ticker", "url",
      "num_holdings": int | None,
      "top_10_weight_pct": float | None,
      "holdings":  [{"name", "weight_pct"}, ...] (max 10),
      "countries": [{"name", "weight_pct"}, ...] (max 5),
      "sectors":   [{"name", "weight_pct"}, ...] (max 5),
      "general":   {snake_case keys -> string values},
      "scraped_at": ISO-8601 UTC timestamp
    }
    """
    try:
        return get_data(myISIN, myLanguage, max_age=max_age)
    except ETFError as e:
        print(f"\nERROR: {e}")
        return -1
    except Exception as e:
        print("\nERROR: Unexpected error occurred, please verify the ISIN and retry")
        print(f"DEBUG: The error the program runned in is \"{e}\"")
        return -1


def scrape(myISIN: str, myLanguage: str) -> Union[str, int]:
    """
    Main scrape function - returns formatted string with all data
    Compatible with original API

    The formatting below intentionally works on the raw parser output (not
    the normalised dict) so locale-specific values such as "5,79%" are
    preserved exactly as before.
    """
    print("\n---------------------------------------------------------------------------")
    
    try:
        isin = myISIN.upper()
        language = myLanguage.lower()
        
        # Typed core: validates input, uses the TTL cache and raises ETFError
        # subclasses on failure.
        data, _, _ = _get_raw_data_with_meta(isin, language)
        
        name = data.get('name', '-')
        ticker = data.get('ticker', '-')
        top_holdings_pct = data.get('top_holdings_pct', '-')
        num_holdings = data.get('num_holdings', '-')
        holdings = data.get('holdings', [])
        countries = data.get('countries', [])
        sectors = data.get('sectors', [])
        general = data.get('general', {})
        url = getURL(isin, language)
        
        # Format output using language hashmaps
        output = []
        output.append(f"ETF: {name}, Ticker: \"{ticker}\", ISIN: {isin}")
        output.append(f"{OUTPUT_HASH_MAP[language][1]} {num_holdings}{OUTPUT_HASH_MAP[language][2]} {top_holdings_pct}\n")
        
        if holdings:
            output.append(OUTPUT_HASH_MAP[language][3])
            for h_name, h_pct in holdings[:10]:
                output.append(f"{OUTPUT_HASH_MAP[language][6]}: {h_name} {OUTPUT_HASH_MAP[language][7]} {h_pct}")
        else:
            output.append(DATA_NOT_FOUND_HASH_MAP[language][1])
            
        # Countries
        countries_str = ""
        for i, (c_name, c_pct) in enumerate(countries[:5]):
            if i > 0:
                countries_str += ", "
            countries_str += f"\"{c_name}\": {c_pct}"
        output.append(f"\n{OUTPUT_HASH_MAP[language][4]} {countries_str}")
        
        # Sectors
        sectors_str = ""
        for i, (s_name, s_pct) in enumerate(sectors[:5]):
            if i > 0:
                sectors_str += ", "
            sectors_str += f"\"{s_name}\": {s_pct}"
        output.append(f"{OUTPUT_HASH_MAP[language][5]} {sectors_str}\n")
        
        # General data
        output.append(GENERAL_DATA_HASH_MAP[language][-1])
        gen_data = _map_general_data(general, language)
        gen_keys = GENERAL_DATA_HASH_MAP[language][:-1]
        for i, key in enumerate(gen_keys):
            output.append(f"{key}: {gen_data[i]}")
            
        output.append(f"{OUTPUT_HASH_MAP[language][6]} {url}")
        
        result = "\n".join(output)
        
        # Debug print
        print("\n---------------------------------------------------------------------------\nDEBUG:")
        print(f"{OUTPUT_HASH_MAP[language][0]} \n")
        print(result)
        
        cleanHtml()
        return result
        
    except ETFError as e:
        print(f"\nERROR: {e}")
        print("---------------------------------------------------------------------------\n")
        cleanHtml()
        return -1
    except Exception as e:
        print(f"\nERROR: Unexpected error occurred, please verify the ISIN and retry")
        print(f"DEBUG: The error the program runned in is \"{e}\"\n")
        print("---------------------------------------------------------------------------\n")
        cleanHtml()
        return -1


# =============================================================================
# Main for testing
# =============================================================================
if __name__ == "__main__":
    import time
    
    print("Testing JustETF Scraper API (Modern Version)")
    print("=" * 60)
    
    # Test cases
    test_cases = [
        ("IE00B4L5Y983", "it"),
        ("IE00B4L5Y983", "en"),
        ("IE00B4ND3602", "it"),
        ("IE00B4ND3602", "en"),
        ("IE00B4L5Y983", "de"),  # Should fail - unsupported language
        ("I000B4L5Y983", "en"),  # Should fail - bad ISIN format
        ("IE69B4L5Y983", "en"),  # Should fail - non-existent ISIN
    ]
    
    for isin, lang in test_cases:
        t1 = time.time()
        result = scrape(isin, lang)
        t2 = time.time()
        print(f"\nTime: {t2-t1:.3f}s")
        print("-" * 60)
    
    # Test individual functions
    print("\n\nTesting individual functions:")
    print("=" * 60)
    
    isin = "IE00B4L5Y983"
    language = "it"
    
    t1 = time.time()
    htmlFile = getFile(isin, language)
    t2 = time.time()
    name = getName(htmlFile, True)
    t3 = time.time()
    ticker = getTicker(htmlFile, True)
    t4 = time.time()
    generalData = getGeneralInformations(htmlFile, language, True)
    t5 = time.time()
    tenHold = getPercTenHoldings(htmlFile, language, True)
    t6 = time.time()
    holdingsData = getHoldingsData(htmlFile, language, True)
    t7 = time.time()
    sectorsData = getSectorsData(htmlFile, language, True)
    t8 = time.time()
    countriesData = getCountriesData(htmlFile, language, True)
    t9 = time.time()
    totaleScarp = scrape(isin, language)
    t10 = time.time()
    
    print(f"\nTime to get the file: {t2-t1:.4f}s")
    print(f"Time to get name: {t3-t2:.4f}s")
    print(f"Time to get ticker: {t4-t3:.4f}s")
    print(f"Time to get the general data: {t5-t4:.4f}s")
    print(f"Time to get the ten holdings data: {t6-t5:.4f}s")
    print(f"Time to get holdings data: {t7-t6:.4f}s")
    print(f"Time to get sectors data: {t8-t7:.4f}s")
    print(f"Time to get the countries data: {t9-t8:.4f}s")
    print(f"Time to get the total scrape: {t10-t9:.4f}s")
    
    cleanHtml()