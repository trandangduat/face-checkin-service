"""Tests for observability middleware, health probes, and DB outage drill script."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import time
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError

from app.api.health import create_health_router
from app.api.observability import (
    MAX_REQUEST_ID_LENGTH,
    ObservabilityMiddleware,
    configure_access_logger,
    get_current_request_id,
    record_stage_metric,
    sanitize_request_id,
)
from scripts.drill_db_outage import ProbeResult, run_drill
from scripts.drill_db_outage import main as drill_main


def _build_observability_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(ObservabilityMiddleware)

    @app.post("/checkin-sim")
    async def checkin_sim(request: Request) -> dict[str, object]:
        _ = await request.body()
        record_stage_metric(
            embed_ms=42.125,
            match_ms=1.75,
            db_ms=4.5,
            cache_hit=True,
            device_id=7,
            bulkhead_rejected=False,
        )
        return {"request_id": get_current_request_id()}

    @app.get("/bulkhead-sim")
    async def bulkhead_sim() -> dict[str, object]:
        record_stage_metric(bulkhead_rejected=True)
        return {"ok": False}

    @app.get("/plain")
    async def plain() -> dict[str, str]:
        return {"request_id": get_current_request_id() or ""}

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("boom")

    return app


def test_telemetry_helpers_are_safe_outside_middleware() -> None:
    assert get_current_request_id() is None
    record_stage_metric(
        embed_ms=10.0,
        match_ms=1.0,
        db_ms=2.0,
        cache_hit=False,
        device_id=3,
        bulkhead_rejected=True,
    )
    assert get_current_request_id() is None


def test_sanitize_request_id_handles_valid_malformed_and_long_values() -> None:
    assert sanitize_request_id("req-abc_123.xyz") == "req-abc_123.xyz"
    long_id = "a" * 200
    assert sanitize_request_id(long_id) == "a" * MAX_REQUEST_ID_LENGTH

    sanitized = sanitize_request_id("req-1\r\nX-Injected: bad\x00")
    assert "\r" not in sanitized
    assert "\n" not in sanitized
    assert "\x00" not in sanitized

    generated = sanitize_request_id("   \r\n\t  ")
    assert len(generated) == 32
    assert all(ch in "0123456789abcdef" for ch in generated)


def test_observability_middleware_generates_request_id_and_logs_json(caplog) -> None:
    app = _build_observability_app()
    caplog.set_level(logging.INFO, logger="app.access")

    async def exercise():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            return await client.get("/plain")

    response = asyncio.run(exercise())
    assert response.status_code == 200

    header_id = response.headers["x-request-id"]
    assert len(header_id) == 32
    assert response.json()["request_id"] == header_id

    access_records = [r for r in caplog.records if r.name == "app.access"]
    assert len(access_records) == 1
    payload = json.loads(access_records[0].getMessage())
    assert payload["request_id"] == header_id
    assert payload["method"] == "GET"
    assert payload["path"] == "/plain"
    assert payload["status"] == 200
    assert isinstance(payload["total_ms"], float)
    assert payload["total_ms"] >= 0
    for absent_key in (
        "embed_ms",
        "match_ms",
        "db_ms",
        "cache_hit",
        "device_id",
        "bulkhead_rejected",
    ):
        assert absent_key not in payload


def test_observability_middleware_preserves_client_id_logs_stages_and_redacts_secrets(
    caplog,
) -> None:
    app = _build_observability_app()
    caplog.set_level(logging.INFO, logger="app.access")

    secret_jwt = "eyJhbGciOiJIUzI1NiJ9.super-secret-jwt-payload.signature"
    secret_device_key = "kiosk-device-key-super-secret-999"
    secret_body = b"RAW-IMAGE-BYTES-AND-EMBEDDING-SECRET-42"

    async def exercise():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            return await client.post(
                "/checkin-sim?token=secret-query-token",
                headers={
                    "X-Request-Id": "client-trace-42",
                    "Authorization": f"Bearer {secret_jwt}",
                    "X-Device-Key": secret_device_key,
                },
                content=secret_body,
            )

    response = asyncio.run(exercise())
    assert response.status_code == 200
    assert response.headers["x-request-id"] == "client-trace-42"
    assert response.json()["request_id"] == "client-trace-42"

    access_records = [r for r in caplog.records if r.name == "app.access"]
    assert len(access_records) == 1
    raw_message = access_records[0].getMessage()
    payload = json.loads(raw_message)

    assert payload["request_id"] == "client-trace-42"
    assert payload["method"] == "POST"
    assert payload["path"] == "/checkin-sim"
    assert payload["status"] == 200
    assert payload["embed_ms"] == 42.125
    assert payload["match_ms"] == 1.75
    assert payload["db_ms"] == 4.5
    assert payload["cache_hit"] is True
    assert payload["device_id"] == 7
    assert payload["bulkhead_rejected"] is False

    for secret in (secret_jwt, secret_device_key, secret_body.decode(), "secret-query-token"):
        assert secret not in raw_message


def test_observability_middleware_logs_bulkhead_rejection(caplog) -> None:
    app = _build_observability_app()
    caplog.set_level(logging.INFO, logger="app.access")

    async def exercise():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            return await client.get("/bulkhead-sim")

    response = asyncio.run(exercise())
    assert response.status_code == 200
    access_records = [r for r in caplog.records if r.name == "app.access"]
    assert len(access_records) == 1
    payload = json.loads(access_records[0].getMessage())
    assert payload["bulkhead_rejected"] is True


def test_observability_middleware_resets_context_after_exception(caplog) -> None:
    app = _build_observability_app()
    caplog.set_level(logging.INFO, logger="app.access")

    async def exercise():
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp_err = await client.get("/boom", headers={"X-Request-Id": "err-req-1"})
            resp_ok = await client.get("/plain", headers={"X-Request-Id": "ok-req-2"})
            return resp_err, resp_ok

    resp_err, resp_ok = asyncio.run(exercise())
    assert resp_err.status_code == 500
    assert resp_ok.status_code == 200
    assert get_current_request_id() is None

    access_records = [r for r in caplog.records if r.name == "app.access"]
    assert len(access_records) == 2
    err_payload = json.loads(access_records[0].getMessage())
    ok_payload = json.loads(access_records[1].getMessage())
    assert err_payload["request_id"] == "err-req-1"
    assert err_payload["status"] == 500
    assert ok_payload["request_id"] == "ok-req-2"
    assert ok_payload["status"] == 200


def test_observability_middleware_emits_json_under_default_uvicorn_logging() -> None:
    """Verify access logs emit even when root logger is at WARNING with no handlers."""
    sim_logger = logging.getLogger("app.access.uvicorn_sim_test")
    sim_logger.handlers.clear()
    sim_logger.setLevel(logging.NOTSET)
    sim_logger.propagate = True

    configure_access_logger(sim_logger)
    configure_access_logger(sim_logger)  # idempotent: must not duplicate handlers
    assert len(sim_logger.handlers) == 1
    assert sim_logger.level == logging.INFO

    buffer = io.StringIO()
    handler = sim_logger.handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    handler.setStream(buffer)

    root = logging.getLogger()
    orig_root_level = root.level
    orig_root_handlers = list(root.handlers)
    try:
        root.setLevel(logging.WARNING)
        root.handlers = []

        app = FastAPI()
        app.add_middleware(ObservabilityMiddleware, logger=sim_logger)

        @app.get("/uvicorn-check")
        async def uvicorn_check() -> dict[str, bool]:
            record_stage_metric(db_ms=2.5, device_id=9)
            return {"ok": True}

        async def exercise():
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                return await client.get("/uvicorn-check", headers={"X-Request-Id": "uv-trace-1"})

        response = asyncio.run(exercise())
        assert response.status_code == 200
    finally:
        root.setLevel(orig_root_level)
        root.handlers = orig_root_handlers
        sim_logger.handlers.clear()

    lines = [line for line in buffer.getvalue().splitlines() if line.strip()]
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["request_id"] == "uv-trace-1"
    assert payload["method"] == "GET"
    assert payload["path"] == "/uvicorn-check"
    assert payload["status"] == 200
    assert payload["db_ms"] == 2.5
    assert payload["device_id"] == 9
    assert isinstance(payload["total_ms"], float)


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
                    "connection failed: postgresql+psycopg://app:super_secret_pw@db.internal:5432/facecheckin"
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
    # Neither /health/live nor /health should invoke the DB engine.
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


def test_drill_db_outage_happy_path_writes_csv_and_json(tmp_path: Path) -> None:
    clock = {"now": 0.0}
    actions: list[str] = []
    db_up = {"value": True}
    transition_polls = {"count": 0}

    def clock_fn() -> float:
        return clock["now"]

    def sleep_fn(dt: float) -> None:
        clock["now"] += dt

    def compose_action_fn(action: str) -> None:
        actions.append(action)
        db_up["value"] = action == "start"
        transition_polls["count"] = 0

    def probe_fn(url: str, _timeout: float) -> ProbeResult:
        if url.endswith("/health/live"):
            return ProbeResult(status_code=200, latency_ms=1.2)
        transition_polls["count"] += 1
        if not db_up["value"]:
            code = 503 if transition_polls["count"] >= 2 else 200
            return ProbeResult(status_code=code, latency_ms=2.5)
        if actions and actions[-1] == "start" and transition_polls["count"] < 2:
            return ProbeResult(status_code=503, latency_ms=2.5)
        return ProbeResult(status_code=200, latency_ms=1.8)

    output_dir = tmp_path / "drill_out"
    summary, timeline = run_drill(
        poll_interval_seconds=0.25,
        outage_seconds=1.0,
        output_dir=output_dir,
        probe_fn=probe_fn,
        compose_action_fn=compose_action_fn,
        restart_count_fn=lambda: 0,
        sleep_fn=sleep_fn,
        clock_fn=clock_fn,
    )

    assert actions == ["stop", "start"]
    assert summary.passed is True
    assert summary.failure_reason is None
    assert summary.detection_seconds == pytest.approx(0.25)
    assert summary.recovery_seconds == pytest.approx(0.25)
    assert summary.live_failed_samples == 0
    assert summary.ready_503_samples >= 2
    assert summary.restart_count_delta == 0

    phases = [row.phase for row in timeline]
    assert phases[0] == "baseline"
    assert "detecting_outage" in phases
    assert "outage_hold" in phases
    assert phases[-1] == "recovering"

    csv_path = output_dir / "timeline.csv"
    json_path = output_dir / "summary.json"
    assert csv_path.is_file()
    assert json_path.is_file()

    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == len(timeline)
    assert rows[0]["phase"] == "baseline"

    loaded_summary = json.loads(json_path.read_text(encoding="utf-8"))
    assert loaded_summary["passed"] is True
    assert loaded_summary["detection_seconds"] == pytest.approx(0.25)


def test_drill_db_outage_detects_liveness_failure_and_container_restart() -> None:
    clock = {"now": 0.0}
    restarts = {"count": 0}
    db_up = {"value": True}

    def compose_action_fn(action: str) -> None:
        db_up["value"] = action == "start"
        if action == "stop":
            restarts["count"] = 1

    def probe_fn(url: str, _timeout: float) -> ProbeResult:
        if url.endswith("/health/live"):
            return ProbeResult(status_code=500 if not db_up["value"] else 200, latency_ms=1.0)
        return ProbeResult(status_code=200 if db_up["value"] else 503, latency_ms=1.0)

    def sleep_fn(dt: float) -> None:
        clock["now"] += dt

    summary, _ = run_drill(
        poll_interval_seconds=0.25,
        outage_seconds=0.5,
        probe_fn=probe_fn,
        compose_action_fn=compose_action_fn,
        restart_count_fn=lambda: restarts["count"],
        sleep_fn=sleep_fn,
        clock_fn=lambda: clock["now"],
    )

    assert summary.passed is False
    assert summary.live_failed_samples > 0
    assert summary.restart_count_delta == 1
    assert summary.failure_reason is not None
    assert "/health/live failed" in summary.failure_reason
    assert "restarted" in summary.failure_reason


def test_drill_db_outage_times_out_when_ready_never_returns_503() -> None:
    clock = {"now": 0.0}
    actions: list[str] = []

    def sleep_fn(dt: float) -> None:
        clock["now"] += dt

    summary, _ = run_drill(
        poll_interval_seconds=0.25,
        outage_seconds=0.5,
        detect_timeout_seconds=0.5,
        probe_fn=lambda _url, _timeout: ProbeResult(status_code=200, latency_ms=1.0),
        compose_action_fn=lambda action: actions.append(action),
        restart_count_fn=lambda: 0,
        sleep_fn=sleep_fn,
        clock_fn=lambda: clock["now"],
    )

    # Even on detection timeout, postgres must still be restarted in finally.
    assert actions == ["stop", "start"]
    assert summary.passed is False
    assert summary.detection_seconds is None
    assert summary.failure_reason is not None
    assert "Timed out" in summary.failure_reason


def test_drill_db_outage_dry_run_cli(tmp_path: Path) -> None:
    output_dir = tmp_path / "dry_run"
    exit_code = drill_main(["--dry-run", "--output", str(output_dir)])
    assert exit_code == 0
    summary = json.loads((output_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["passed"] is True
    assert summary["dry_run"] is True
    assert summary["detection_seconds"] is not None
    assert summary["recovery_seconds"] is not None
    assert (output_dir / "timeline.csv").is_file()
