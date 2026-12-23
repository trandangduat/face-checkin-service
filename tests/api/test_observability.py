# observability middleware and json access log tests
# - helpers are safe outside middleware
# - sanitize or generate x-request-id
# - plain route logs 5 basic fields only
# - checkin route logs stage timings without leaking secrets
# - context resets cleanly after 500 error
# - emits json log under default uvicorn logging

from __future__ import annotations

import asyncio
import io
import json
import logging

from fastapi import FastAPI, Request
from httpx2 import ASGITransport, AsyncClient

from app.api.observability import (
    MAX_REQUEST_ID_LENGTH,
    ObservabilityMiddleware,
    configure_access_logger,
    get_current_request_id,
    record_stage_metric,
    sanitize_request_id,
)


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
    """access logs still emit when root logger is at WARNING with no handlers"""
    sim_logger = logging.getLogger("app.access.uvicorn_sim_test")
    sim_logger.handlers.clear()
    sim_logger.setLevel(logging.NOTSET)
    sim_logger.propagate = True

    configure_access_logger(sim_logger)
    configure_access_logger(sim_logger)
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
