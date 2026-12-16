"""Health, liveness, and readiness probe endpoints."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import Engine, text

from app.api.observability import record_stage_metric

logger = logging.getLogger("app.health")


def _probe_database(engine_provider: Callable[[], Engine]) -> None:
    engine = engine_provider()
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))


def _read_embedder_loaded(embedder_loaded_provider: Callable[[], bool] | None) -> bool:
    if embedder_loaded_provider is None:
        return False
    try:
        return bool(embedder_loaded_provider())
    except Exception as exc:  # pragma: no cover - defensive guard
        logger.warning("Embedder readiness check failed: %s", type(exc).__name__)
        return False


def create_health_router(
    engine_provider: Callable[[], Engine],
    *,
    ready_timeout_seconds: float = 2.0,
    embedder_loaded_provider: Callable[[], bool] | None = None,
) -> APIRouter:
    """Create the system health router with backward-compatible, live, and ready probes."""
    if ready_timeout_seconds <= 0:
        raise ValueError("ready_timeout_seconds must be positive")

    router = APIRouter(tags=["system"])

    @router.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @router.get("/health/live")
    async def health_live() -> dict[str, str]:
        return {"status": "alive"}

    @router.get("/health/ready")
    async def health_ready() -> JSONResponse:
        embedder_loaded = _read_embedder_loaded(embedder_loaded_provider)
        started = time.perf_counter()
        db_ok = False
        try:
            await asyncio.wait_for(
                asyncio.to_thread(_probe_database, engine_provider),
                timeout=ready_timeout_seconds,
            )
            db_ok = True
        except TimeoutError:
            logger.warning(
                "Database readiness probe timed out after %.2fs",
                ready_timeout_seconds,
            )
        except Exception as exc:
            logger.warning("Database readiness probe failed: %s", type(exc).__name__)
        finally:
            record_stage_metric(db_ms=(time.perf_counter() - started) * 1000.0)

        if db_ok:
            return JSONResponse(
                status_code=200,
                content={
                    "status": "ready",
                    "checks": {
                        "database": "ok",
                        "embedder_loaded": embedder_loaded,
                    },
                },
            )
        return JSONResponse(
            status_code=503,
            content={
                "status": "not_ready",
                "checks": {
                    "database": "error",
                    "embedder_loaded": embedder_loaded,
                },
            },
        )

    return router
