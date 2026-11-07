#!/usr/bin/env python3
"""
api_service - business logic for the JustETF HTTP API.

This module deliberately does not import FastAPI: it can be used (and tested)
without the web framework. It implements the cache-first strategy:

1. Turso persistent snapshot (fresh within the TTL)  -> instant response
2. In-memory scraper cache (fresh within the TTL)    -> no network
3. Live JustETF scrape                               -> store best-effort

Additional concurrency controls:
- a per-(isin, language) lock to prevent cache stampedes
- a global semaphore limiting concurrent upstream scrapes

Failures are raised as typed exceptions; `api.py` maps them to HTTP status
codes. Turso is always best-effort: a database outage never breaks `/etf`.
"""
import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

# Import turso_store first: it loads `.env` at import time, so the scraper
# picks up ETF_API_* settings from the same file.
import turso_store  # noqa: E402  (import order is intentional)
import JustETFScraper_modern as scraper  # noqa: E402

logger = logging.getLogger("justetf.api")

API_VERSION = "1.0.0"
MAX_MAX_AGE_SECONDS = 86400


# =============================================================================
# Configuration
# =============================================================================

def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return int(default)


CACHE_TTL_SECONDS = max(0, _env_int("ETF_API_CACHE_TTL", 300))
SCRAPE_CONCURRENCY = max(1, _env_int("ETF_API_SCRAPE_CONCURRENCY", 3))
SCRAPE_QUEUE_TIMEOUT_SECONDS = max(
    1.0, float(getattr(scraper, "UPSTREAM_TIMEOUT_SECONDS", 15.0)))


# =============================================================================
# Service-level errors (translated to HTTP by api.py)
# =============================================================================

class ServerBusyError(Exception):
    """Too many concurrent upstream scrapes; ask the client to retry."""


class TursoUnavailableError(Exception):
    """Turso is not configured or the database could not be reached."""


# =============================================================================
# Concurrency primitives
# =============================================================================

_scrape_semaphore = threading.BoundedSemaphore(SCRAPE_CONCURRENCY)

_key_locks: Dict[Tuple[str, str], threading.Lock] = {}
_key_locks_guard = threading.Lock()


def _get_key_lock(isin: str, language: str) -> threading.Lock:
    key = (isin.upper(), language.lower())
    with _key_locks_guard:
        lock = _key_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _key_locks[key] = lock
        return lock


# =============================================================================
# TTL / timestamp helpers
# =============================================================================

def effective_ttl(max_age: Optional[int] = None) -> int:
    """Return the TTL in seconds, honouring a per-request `max_age` override."""
    if max_age is None:
        return CACHE_TTL_SECONDS
    try:
        value = int(max_age)
    except (TypeError, ValueError):
        return CACHE_TTL_SECONDS
    return max(0, min(value, MAX_MAX_AGE_SECONDS))


def _parse_timestamp(value: Any) -> Optional[datetime]:
    """Parse the ISO-8601 timestamps stored by data_models (e.g. ...Z)."""
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _age_seconds(value: Any) -> Optional[float]:
    parsed = _parse_timestamp(value)
    if parsed is None:
        return None
    return max(0.0, (datetime.now(timezone.utc) - parsed).total_seconds())


def _iso_from_epoch(timestamp: float) -> str:
    return datetime.fromtimestamp(float(timestamp), timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


# =============================================================================
# Turso helpers (best-effort)
# =============================================================================

def turso_configured() -> bool:
    return turso_store.is_configured()


def init_schema() -> int:
    """Create the Turso tables on startup. Never raises."""
    if not turso_store.is_configured():
        return 0
    try:
        result = turso_store.init_schema()
        if result == -1:
            logger.warning("Turso schema initialization failed")
        return result
    except Exception:
        logger.warning("Turso schema initialization raised", exc_info=True)
        return -1


def _turso_get(isin: str, language: str) -> Optional[Dict]:
    """Read a snapshot; return None on miss/failure (best-effort)."""
    if not turso_store.is_configured():
        return None
    try:
        snapshot = turso_store.get_etf(isin, language)
    except Exception:
        logger.warning("Turso get_etf failed for %s/%s", isin, language,
                       exc_info=True)
        return None
    if isinstance(snapshot, dict):
        return snapshot
    if snapshot == -1:
        logger.warning("Turso get_etf returned an error for %s/%s", isin, language)
    return None


def _turso_store(data: Dict) -> None:
    """Persist a snapshot; failures are logged but never propagated."""
    if not turso_store.is_configured():
        return
    try:
        if turso_store.store_etf(data) == -1:
            logger.warning("Turso store_etf failed for %s/%s",
                           data.get("isin"), data.get("language"))
    except Exception:
        logger.warning("Turso store_etf raised for %s/%s",
                       data.get("isin"), data.get("language"), exc_info=True)


# =============================================================================
# Public service API
# =============================================================================

def _result(data: Dict, source: str, cached_at: Optional[str],
            remaining_ttl: int) -> Dict[str, Any]:
    return {
        "data": data,
        "source": source,
        "cached_at": cached_at,
        "remaining_ttl": max(0, int(remaining_ttl)),
    }


def get_etf(isin: str, language: str, fresh: bool = False,
            max_age: Optional[int] = None) -> Dict[str, Any]:
    """
    Return an ETF snapshot using the cache-first strategy.

    Raises the scraper's typed ETFError subclasses and ServerBusyError.
    """
    isin = (isin or "").upper()
    language = (language or "").lower()
    scraper.validate(isin, language)

    ttl = effective_ttl(max_age)

    # 1. Persistent cache (skipped when the client explicitly asks for fresh data)
    if not fresh:
        snapshot = _turso_get(isin, language)
        if snapshot is not None:
            age = _age_seconds(snapshot.get("scraped_at"))
            if age is not None and age <= ttl:
                return _result(
                    snapshot, "cache", snapshot.get("scraped_at"),
                    max(0, int(ttl - age)))

    # 2. In-memory cache / live scrape, serialized per (isin, language) to
    #    prevent a cache stampede when several requests arrive together.
    lock = _get_key_lock(isin, language)
    with lock:
        acquired = _scrape_semaphore.acquire(
            timeout=SCRAPE_QUEUE_TIMEOUT_SECONDS)
        if not acquired:
            raise ServerBusyError("Server busy, please retry later")
        try:
            data, fetched_at, from_cache = scraper.get_data_with_meta(
                isin, language, max_age=0 if fresh else ttl)
        finally:
            _scrape_semaphore.release()

        # Only a real scrape is persisted; cache hits are already stored.
        if not from_cache:
            _turso_store(data)

        age = max(0.0, time.time() - float(fetched_at))
        if fresh:
            remaining = 0
        elif from_cache:
            remaining = max(0, int(ttl - age))
        else:
            # A live scrape was just stored, so the full TTL is available.
            remaining = ttl
        return _result(
            data, "cache" if from_cache else "scrape",
            _iso_from_epoch(fetched_at), remaining)


def get_history(isin: str, language: Optional[str] = None) -> List[Dict]:
    """
    Return the stored scrape history for an ISIN.

    Raises TursoUnavailableError when Turso is not configured or unreachable.
    """
    isin = (isin or "").upper()
    language = (language or "").lower() if language else None
    # Validate the ISIN (and language, when given) before touching the DB.
    scraper.validate(isin, language or "en")

    if not turso_store.is_configured():
        raise TursoUnavailableError("Turso is not configured")

    try:
        rows = turso_store.history(isin, language)
    except Exception as exc:
        logger.warning("Turso history failed for %s", isin, exc_info=True)
        raise TursoUnavailableError("Turso is unavailable") from exc

    if rows == -1 or rows == 0:
        raise TursoUnavailableError("Turso is unavailable")
    return rows or []


def health() -> Dict[str, Any]:
    """Health/configuration summary for GET /health."""
    return {
        "status": "ok",
        "turso_configured": turso_store.is_configured(),
        "cache_ttl": CACHE_TTL_SECONDS,
        "version": API_VERSION,
    }
