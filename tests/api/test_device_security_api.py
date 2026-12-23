# device key auth and rate limit api test
# - non-admin cannot create devices (403)
# - admin creates and lists devices without exposing raw key after creation
# - missing, invalid, or revoked device key returns 401
# - exceeding burst limit returns 429 with retry-after
# - revoking an already revoked device returns 409

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.api.v1 import check_ins as check_ins_router
from app.domain import Role
from tests.api.phase2_helpers import (
    StubEmbedder,
    bearer_headers,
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


def test_v04_device_lifecycle_auth_and_rate_limiting(tmp_path, monkeypatch) -> None:
    app = build_app(
        tmp_path,
        monkeypatch,
        REQUIRE_DEVICE_KEY="true",
        RATE_LIMIT_ENABLED="true",
        RATE_LIMIT_REQUESTS="2",
        RATE_LIMIT_WINDOW_SECONDS="60",
    )
    admin_id = seed_user(email="sec-admin@example.com", role="admin", full_name="Sec Admin")
    user_id = seed_user(email="kiosk-user@example.com", role="user", full_name="Kiosk User")
    seed_profile(user_id, [1.0, 0.0])
    monkeypatch.setattr(check_ins_router, "get_embedder", lambda: StubEmbedder([1.0, 0.0]))

    admin_headers = bearer_headers(admin_id, Role.ADMIN)
    user_headers = bearer_headers(user_id, Role.USER)

    with TestClient(app) as client:
        forbidden = client.post(
            "/api/v1/devices",
            json={"name": "Lobby Kiosk"},
            headers=user_headers,
        )
        assert forbidden.status_code == 403

        created = client.post(
            "/api/v1/devices",
            json={"name": "Lobby Kiosk"},
            headers=admin_headers,
        )
        assert created.status_code == 201
        device_body = created.json()
        device_id = device_body["id"]
        raw_key = device_body["api_key"]
        assert raw_key.startswith("fck_")

        listed = client.get("/api/v1/devices", headers=admin_headers)
        assert listed.status_code == 200
        assert len(listed.json()) == 1
        assert "api_key" not in listed.json()[0]

        missing_key = client.post(
            "/api/v1/checkins",
            files={"image": ("face.png", valid_png_bytes(), "image/png")},
        )
        assert missing_key.status_code == 401
        assert missing_key.json()["error"] == "DeviceUnauthorized"

        bad_key = client.post(
            "/api/v1/checkins",
            headers={"X-Device-Key": "fck_invalid"},
            files={"image": ("face.png", valid_png_bytes(), "image/png")},
        )
        assert bad_key.status_code == 401

        for _ in range(2):
            ok_resp = client.post(
                "/api/v1/checkins",
                headers={"X-Device-Key": raw_key},
                files={"image": ("face.png", valid_png_bytes(), "image/png")},
            )
            assert ok_resp.status_code == 201

        limited = client.post(
            "/api/v1/checkins",
            headers={"X-Device-Key": raw_key},
            files={"image": ("face.png", valid_png_bytes(), "image/png")},
        )
        assert limited.status_code == 429
        assert int(limited.headers["retry-after"]) >= 1
        assert limited.json()["error"] == "RateLimitExceeded"

        revoked = client.post(f"/api/v1/devices/{device_id}/revoke", headers=admin_headers)
        assert revoked.status_code == 200
        assert revoked.json()["is_active"] is False

        revoked_again = client.post(f"/api/v1/devices/{device_id}/revoke", headers=admin_headers)
        assert revoked_again.status_code == 409
        assert revoked_again.json()["error"] == "DeviceAlreadyRevoked"

        deps.get_rate_limiter().reset()
        after_revoke = client.post(
            "/api/v1/checkins",
            headers={"X-Device-Key": raw_key},
            files={"image": ("face.png", valid_png_bytes(), "image/png")},
        )
        assert after_revoke.status_code == 401
