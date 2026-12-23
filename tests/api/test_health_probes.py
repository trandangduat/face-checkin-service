# health probe tests
# - healthy db returns 200 on /health, /health/live, /health/ready
# - failing db keeps /health and /health/live at 200, ready returns 503 safely
# - slow db times out and /health/ready returns 503

from __future__ import annotations

import asyncio
import time

from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError

from app.api.health import create_health_router


def test_health_router_healthy_database() -> None:
    engine = create_engine("sqlite:///:memory:")
    app = FastAPI()
    app.include_router(
        create_health_router(
            lambda: engine,
            embedder_loaded_provider=lambda: True,
        )
    )

    async def exercise():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            return (
                await client.get("/health"),
                await client.get("/health/live"),
                await client.get("/health/ready"),
            )

    try:
        health, live, ready = asyncio.run(exercise())
    finally:
        engine.dispose()

    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    assert live.status_code == 200
    assert live.json() == {"status": "alive"}

    assert ready.status_code == 200
    assert ready.json() == {
        "status": "ready",
        "checks": {"database": "ok", "embedder_loaded": True},
    }


def test_health_router_live_stays_200_and_ready_returns_503_without_leaking_credentials() -> None:
    calls = {"engine": 0}

    class FailingEngine:
        def connect(self):
            raise OperationalError(
                "SELECT 1",
                {},
                Exception(
                    "connection failed: "
                    "postgresql+psycopg://app:super_secret_pw@db.internal:5432/facecheckin"
                ),
            )

    def engine_provider():
        calls["engine"] += 1
        return FailingEngine()

    app = FastAPI()
    app.include_router(
        create_health_router(
            engine_provider,
            embedder_loaded_provider=lambda: False,
        )
    )

    async def exercise():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            live = await client.get("/health/live")
            health = await client.get("/health")
            ready = await client.get("/health/ready")
            return live, health, ready

    live, health, ready = asyncio.run(exercise())

    assert live.status_code == 200
    assert live.json() == {"status": "alive"}
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    # /health/live and /health must not touch the DB engine
    assert calls["engine"] == 1

    assert ready.status_code == 503
    assert ready.json() == {
        "status": "not_ready",
        "checks": {"database": "error", "embedder_loaded": False},
    }
    body_text = ready.text
    for sensitive in ("super_secret_pw", "postgresql", "db.internal", "Traceback"):
        assert sensitive not in body_text


def test_health_router_ready_times_out_cleanly() -> None:
    class SlowEngine:
        def connect(self):
            time.sleep(0.3)
            raise AssertionError("Should have timed out before returning")

    app = FastAPI()
    app.include_router(
        create_health_router(
            lambda: SlowEngine(),
            ready_timeout_seconds=0.05,
        )
    )

    async def exercise():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            started = time.perf_counter()
            response = await client.get("/health/ready")
            return response, time.perf_counter() - started

    ready, elapsed = asyncio.run(exercise())

    assert ready.status_code == 503
    assert ready.json() == {
        "status": "not_ready",
        "checks": {"database": "error", "embedder_loaded": False},
    }
    assert elapsed < 0.20
