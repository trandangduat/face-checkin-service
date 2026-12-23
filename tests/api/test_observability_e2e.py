# observability and health probes e2e test
# - /health/live keeps client x-request-id
# - /health/ready returns db ok and embedder_loaded=false before first checkin
# - checkin logs cache_hit=false on first call, cache_hit=true on second call

from __future__ import annotations

import json
import logging

import pytest
from fastapi.testclient import TestClient

from app.api.v1 import check_ins as check_ins_router
from tests.api.phase2_helpers import (
    StubEmbedder,
    build_app,
    reset_caches,
    seed_profile,
    seed_user,
    valid_png_bytes,
)


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    reset_caches()


def test_v06_health_probes_and_request_id_header(tmp_path, monkeypatch, caplog) -> None:
    app = build_app(tmp_path, monkeypatch)
    user_id = seed_user(email="cache-metric@example.com", full_name="Cache Metric User")
    seed_profile(user_id, [1.0, 0.0])
    monkeypatch.setattr(check_ins_router, "get_embedder", lambda: StubEmbedder([1.0, 0.0]))

    with caplog.at_level(logging.INFO, logger="app.access"), TestClient(app) as client:
        live = client.get("/health/live", headers={"X-Request-Id": "req-round2-001"})
        assert live.status_code == 200
        assert live.json() == {"status": "alive"}
        assert live.headers["x-request-id"] == "req-round2-001"

        ready = client.get("/health/ready")
        assert ready.status_code == 200
        assert ready.json() == {
            "status": "ready",
            "checks": {"database": "ok", "embedder_loaded": False},
        }
        assert len(ready.headers["x-request-id"]) == 32

        assert (
            client.post(
                "/api/v1/checkins",
                files={"image": ("face.png", valid_png_bytes(), "image/png")},
            ).status_code
            == 201
        )
        assert (
            client.post(
                "/api/v1/checkins",
                files={"image": ("face.png", valid_png_bytes(), "image/png")},
            ).status_code
            == 201
        )

    checkin_logs = [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == "app.access"
        and json.loads(record.getMessage())["path"] == "/api/v1/checkins"
    ]
    assert [entry["cache_hit"] for entry in checkin_logs] == [False, True]
