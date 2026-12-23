#!/usr/bin/env python3
"""
api - FastAPI HTTP JSON API for the JustETF scraper.

Run with:
    uvicorn api:app --app-dir src --host 0.0.0.0 --port 8000

Swagger UI: /docs   ReDoc: /redoc   OpenAPI: /openapi.json
"""
import logging
import os
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import APIRouter, FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

import api_service
import JustETFScraper_modern as scraper
from rate_limit import RateLimitMiddleware

logger = logging.getLogger("justetf.api")

VERSION = api_service.API_VERSION


# =============================================================================
# Helpers
# =============================================================================

def _cors_origins():
    raw = os.environ.get("ETF_API_CORS_ORIGINS", "*")
    origins = [origin.strip() for origin in raw.split(",") if origin.strip()]
    return origins or ["*"]


def _resolve_language(language: Optional[str],
                      accept_language: Optional[str]) -> str:
    """
    Resolve the response language.

    Explicit `?language=` wins. Otherwise the first supported language in
    Accept-Language (respecting q-values) is used, falling back to "en".
    """
    if language:
        return language.lower()
    if accept_language:
        candidates = []
        for index, part in enumerate(accept_language.split(",")):
            pieces = part.split(";")
            tag = pieces[0].strip().lower()
            quality = 1.0
            for piece in pieces[1:]:
                piece = piece.strip()
                if piece.startswith("q="):
                    try:
                        quality = float(piece[2:])
                    except ValueError:
                        quality = 0.0
            candidates.append((-quality, index, tag))
        for _, _, tag in sorted(candidates):
            primary = tag.split("-")[0]
            if primary in scraper.SUPPORTED_LANGUAGES:
                return primary
    return "en"


def _error(status_code: int, detail: str,
           headers: Optional[dict] = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"detail": detail},
        headers=headers or {},
    )


def _data_response(result: dict) -> JSONResponse:
    """JSON response with the cache metadata headers shared by data routes."""
    response = JSONResponse(result["data"])
    response.headers["X-Data-Source"] = result["source"]
    if result["source"] == "cache" and result.get("cached_at"):
        response.headers["X-Cached-At"] = result["cached_at"]
    response.headers["Cache-Control"] = (
        f"public, max-age={result['remaining_ttl']}")
    response.headers["Access-Control-Expose-Headers"] = (
        "X-Data-Source, X-Cached-At")
    return response


# =============================================================================
# Routes
# =============================================================================

router = APIRouter()


@router.get("/")
def root():
    """Basic service information."""
    return {
        "name": "JustETF Scraper API",
        "version": VERSION,
        "docs": "/docs",
        "openapi": "/openapi.json",
        "endpoints": ["/health", "/languages", "/etf/{isin}", "/etf/{isin}/history",
                      "/etfs/popular"],
    }


@router.get("/health")
def health():
    """Health and configuration summary."""
    return api_service.health()


@router.get("/languages")
def languages():
    """Supported languages and the default one."""
    return {"languages": scraper.getSupportedLanguages(), "default": "en"}


@router.get("/etf/{isin}")
def get_etf(request: Request,
            isin: str,
            language: Optional[str] = None,
            fresh: bool = False,
            max_age: Optional[int] = Query(None, ge=0, le=86400)):
    """
    Return structured ETF data.

    - `language`: en/it; falls back to Accept-Language, then "en"
    - `fresh=true`: bypass the PostgreSQL snapshot and the in-memory cache
    - `max_age`: per-request TTL override in seconds (0-86400)
    """
    resolved_language = _resolve_language(
        language, request.headers.get("accept-language"))
    result = api_service.get_etf(
        isin, resolved_language, fresh=fresh, max_age=max_age)

    return _data_response(result)


@router.get("/etfs/popular")
def get_popular_etfs(request: Request,
                     language: Optional[str] = None,
                     fresh: bool = False,
                     max_age: Optional[int] = Query(None, ge=0, le=86400)):
    """
    Return the popular ETFs published on the JustETF home page.

    - `language`: en/it; falls back to Accept-Language, then "en"
    - `fresh=true`: bypass the in-memory cache
    - `max_age`: per-request TTL override in seconds (0-86400)
    """
    resolved_language = _resolve_language(
        language, request.headers.get("accept-language"))
    result = api_service.get_popular_etfs(
        resolved_language, fresh=fresh, max_age=max_age)

    return _data_response(result)


@router.get("/etf/{isin}/history")
def get_history(request: Request,
                isin: str,
                language: Optional[str] = None):
    """Return the stored scrape history for an ISIN (newest first)."""
    resolved_language = _resolve_language(
        language, request.headers.get("accept-language"))
    rows = api_service.get_history(isin, resolved_language)
    return {
        "isin": isin.upper(),
        "language": resolved_language,
        "history": rows,
    }


# =============================================================================
# Exception handlers
# =============================================================================

def _register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(scraper.InvalidISINError)
    async def invalid_isin_handler(request: Request, exc: Exception):
        return _error(400, str(exc))

    @app.exception_handler(scraper.UnsupportedLanguageError)
    async def unsupported_language_handler(request: Request, exc: Exception):
        return _error(400, str(exc))

    @app.exception_handler(scraper.ETFNotFoundError)
    async def not_found_handler(request: Request, exc: Exception):
        return _error(404, str(exc))

    @app.exception_handler(scraper.UpstreamTimeoutError)
    async def timeout_handler(request: Request, exc: Exception):
        return _error(504, str(exc))

    @app.exception_handler(scraper.UpstreamError)
    async def upstream_handler(request: Request, exc: Exception):
        return _error(502, str(exc))

    @app.exception_handler(api_service.DatabaseUnavailableError)
    async def database_handler(request: Request, exc: Exception):
        return _error(503, str(exc))

    @app.exception_handler(api_service.ServerBusyError)
    async def busy_handler(request: Request, exc: Exception):
        return _error(503, str(exc), headers={"Retry-After": "5"})

    @app.exception_handler(Exception)
    async def unexpected_handler(request: Request, exc: Exception):
        # Never leak tracebacks or internal details to clients.
        logger.exception("Unhandled error on %s", request.url.path, exc_info=exc)
        return _error(500, "Internal server error")


# =============================================================================
# Application factory
# =============================================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    api_service.init_schema()
    try:
        yield
    finally:
        api_service.close_store()


def create_app() -> FastAPI:
    """Build a fresh FastAPI application (useful for tests)."""
    application = FastAPI(
        title="JustETF Scraper API",
        description=(
            "Structured JSON API for JustETF data, backed by a PostgreSQL "
            "cache with TTL and a live scraper fallback."
        ),
        version=VERSION,
        lifespan=lifespan,
    )

    # CORS must be the outermost middleware so even 429 responses get the
    # CORS headers. Starlette makes the last added middleware outermost.
    application.add_middleware(RateLimitMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins(),
        allow_methods=["GET"],
        allow_headers=["*"],
        expose_headers=["X-Data-Source", "X-Cached-At"],
    )

    application.include_router(router)
    _register_exception_handlers(application)
    return application


app = create_app()
