# read/write split and session detach api test
# - get list, get by id, delete checkin never call get_embedder
# - post checkin runs embed() with 0 active db sessions open

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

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


def test_v05_history_routes_never_load_embedder_and_post_detaches_db_during_embed(
    tmp_path, monkeypatch
) -> None:
    app = build_app(tmp_path, monkeypatch)
    admin_id = seed_user(email="admin@example.com", role="admin", full_name="Admin")
    user_id = seed_user(email="member@example.com", role="user", full_name="Member One")
    seed_profile(user_id, [1.0, 0.0])

    active_sessions = {"count": 0}
    sessions_seen_during_embed: list[int] = []
    original_init = Session.__init__
    original_close = Session.close

    def tracked_init(self, *args, **kwargs):
        active_sessions["count"] += 1
        return original_init(self, *args, **kwargs)

    def tracked_close(self, *args, **kwargs):
        active_sessions["count"] -= 1
        return original_close(self, *args, **kwargs)

    monkeypatch.setattr(Session, "__init__", tracked_init)
    monkeypatch.setattr(Session, "close", tracked_close)

    embedder_factory_calls = {"count": 0}
    stub = StubEmbedder(
        [1.0, 0.0],
        on_embed=lambda: sessions_seen_during_embed.append(active_sessions["count"]),
    )

    def counting_embedder():
        embedder_factory_calls["count"] += 1
        return stub

    app.dependency_overrides[deps.get_embedder] = counting_embedder
    monkeypatch.setattr(check_ins_router, "get_embedder", counting_embedder)

    with TestClient(app) as client:
        headers = bearer_headers(admin_id, Role.ADMIN)

        assert client.get("/api/v1/checkins", headers=headers).status_code == 200
        assert embedder_factory_calls["count"] == 0
        assert deps.get_embedder_loaded() is False

        post_resp = client.post(
            "/api/v1/checkins",
            files={"image": ("face.png", valid_png_bytes(), "image/png")},
        )
        assert post_resp.status_code == 201
        body = post_resp.json()
        assert body["full_name"] == "Member One"
        assert sessions_seen_during_embed == [0]
        assert embedder_factory_calls["count"] == 1

        record_id = body["id"]
        assert client.get(f"/api/v1/checkins/{record_id}", headers=headers).status_code == 200
        assert client.delete(f"/api/v1/checkins/{record_id}", headers=headers).status_code == 204
        assert embedder_factory_calls["count"] == 1
