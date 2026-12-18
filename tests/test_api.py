from __future__ import annotations

import asyncio

import pytest
from conftest import make_init_data
from fastapi.testclient import TestClient

from api import _fetch_telegram_photo, create_app


def auth_header(telegram_id: int) -> dict[str, str]:
    return {"Authorization": f"tma {make_init_data(telegram_id)}"}


def test_telegram_photo_fetch_streams_jpeg_without_redirects(monkeypatch) -> None:
    import api

    requests = []

    class ApiResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"ok": True, "result": {"file_path": "photos/file_1.jpg"}}

    class StreamResponse:
        def __init__(self):
            self.headers = {"content-type": "application/octet-stream"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        def raise_for_status(self):
            return None

        async def aiter_bytes(self):
            yield b"\xff\xd8\xffjpeg-part-1"
            yield b"jpeg-part-2"

    class Client:
        def __init__(self, **kwargs):
            assert kwargs["follow_redirects"] is False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, url, params):
            requests.append((url, params))
            return ApiResponse()

        def stream(self, method, url):
            requests.append((method, url))
            return StreamResponse()

    monkeypatch.setattr(api.httpx, "AsyncClient", Client)
    body, media_type = asyncio.run(_fetch_telegram_photo("file-id", "123:secret"))
    assert body == b"\xff\xd8\xffjpeg-part-1jpeg-part-2"
    assert media_type == "image/jpeg"
    assert requests[0][1] == {"file_id": "file-id"}
    assert requests[1][0] == "GET"
    assert "/photos/file_1.jpg" in requests[1][1]


def test_telegram_photo_fetch_rejects_unsafe_file_path(monkeypatch) -> None:
    import api

    class ApiResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"ok": True, "result": {"file_path": "../secrets.txt"}}

    class Client:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, _url, params):
            return ApiResponse()

        def stream(self, *_args):
            raise AssertionError("unsafe file path must not be downloaded")

    monkeypatch.setattr(api.httpx, "AsyncClient", Client)
    with pytest.raises(ValueError, match="telegram_file_unavailable"):
        asyncio.run(_fetch_telegram_photo("file-id", "123:secret"))


def test_health_is_public_and_minimal(fake_repository, settings) -> None:
    client = TestClient(create_app(fake_repository, settings))
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_game_routes_require_telegram_init_data(fake_repository, settings) -> None:
    client = TestClient(create_app(fake_repository, settings))
    response = client.get("/api/profile")
    assert response.status_code == 401


def test_profile_returns_live_user_stats_and_extremes(fake_repository, settings) -> None:
    client = TestClient(create_app(fake_repository, settings))
    response = client.get("/api/profile", headers=auth_header(101))
    assert response.status_code == 200
    payload = response.json()
    assert payload["total_points"] == 450
    assert payload["capture_count"] == 2
    assert payload["distinct_models"] == 2
    assert payload["rank"] == 1
    assert payload["most_expensive"]["brand"] == "Bugatti"
    assert payload["rarest_capture"]["rarity"] == "legendary"
    assert payload["recent_captures"][0]["photo_url"] == "/api/captures/11/photo"
    assert "photo_file_id" not in payload["recent_captures"][0]


def test_collection_only_returns_current_users_captures(fake_repository, settings) -> None:
    client = TestClient(create_app(fake_repository, settings))
    response = client.get("/api/collection?limit=1&offset=0", headers=auth_header(101))
    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 2
    assert len(payload["items"]) == 1
    assert payload["items"][0]["id"] == 11


def test_collection_rejects_excessive_page_size(fake_repository, settings) -> None:
    client = TestClient(create_app(fake_repository, settings))
    response = client.get("/api/collection?limit=500", headers=auth_header(101))
    assert response.status_code == 422


def test_leaderboard_returns_top_and_current_player_position(fake_repository, settings) -> None:
    client = TestClient(create_app(fake_repository, settings))
    response = client.get("/api/leaderboard", headers=auth_header(202))
    assert response.status_code == 200
    payload = response.json()
    assert payload["items"][0]["user_id"] == 1
    assert payload["me"]["user_id"] == 2
    assert payload["me"]["place"] == 2


def test_owner_can_load_own_photo(fake_repository, settings) -> None:
    async def photo_fetcher(file_id: str, token: str) -> tuple[bytes, str]:
        assert file_id == "file-own"
        assert token == settings.telegram_bot_token
        return b"fake-jpeg-bytes", "image/jpeg"

    client = TestClient(create_app(fake_repository, settings, photo_fetcher))
    response = client.get("/api/captures/11/photo", headers=auth_header(101))
    assert response.status_code == 200
    assert response.content == b"fake-jpeg-bytes"
    assert response.headers["cache-control"] == "private, max-age=60"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_other_player_cannot_load_capture_photo(fake_repository, settings) -> None:
    calls: list[str] = []

    async def photo_fetcher(file_id: str, token: str) -> tuple[bytes, str]:
        calls.append(file_id)
        return b"must-not-be-read", "image/jpeg"

    client = TestClient(create_app(fake_repository, settings, photo_fetcher))
    response = client.get("/api/captures/21/photo", headers=auth_header(101))
    assert response.status_code == 404
    assert response.json()["detail"] == "Photo not found"
    assert calls == []


def test_missing_capture_and_foreign_capture_have_same_response(fake_repository, settings) -> None:
    client = TestClient(create_app(fake_repository, settings))
    headers = auth_header(101)
    foreign = client.get("/api/captures/21/photo", headers=headers)
    absent = client.get("/api/captures/9999/photo", headers=headers)
    assert foreign.status_code == absent.status_code == 404
    assert foreign.json() == absent.json()


def test_mini_app_static_page_is_served(fake_repository, settings) -> None:
    client = TestClient(create_app(fake_repository, settings))
    response = client.get("/")
    assert response.status_code == 200
    assert "Car Hunt" in response.text


def test_leaderboard_includes_current_player_outside_top_ten(fake_repository, settings) -> None:
    from conftest import Capture, User

    for user_id in range(3, 13):
        fake_repository.users[user_id] = User(
            user_id,
            1000 + user_id,
            f"p{user_id}",
            f"Player {user_id}",
        )
        fake_repository.captures[user_id] = [
            Capture(
                100 + user_id,
                user_id,
                "Test",
                f"Model {user_id}",
                None,
                300000,
                "epic",
                500,
                f"file-{user_id}",
                "2026-12-15T12:00:00.000Z",
            )
        ]

    client = TestClient(create_app(fake_repository, settings))
    response = client.get("/api/leaderboard", headers=auth_header(202))
    assert response.status_code == 200
    payload = response.json()
    assert len(payload["items"]) == 10
    assert all(row["user_id"] != 2 for row in payload["items"])
    assert payload["me"]["user_id"] == 2
    assert payload["me"]["place"] == 12


def test_leaderboard_rank_is_exact_even_when_player_is_beyond_100(
    fake_repository, settings
) -> None:
    from conftest import Capture, User

    for user_id in range(3, 115):
        fake_repository.users[user_id] = User(
            user_id, 10_000 + user_id, f"player{user_id}", f"Player {user_id}"
        )
        fake_repository.captures[user_id] = [
            Capture(
                1_000 + user_id,
                user_id,
                "Test",
                f"Model {user_id}",
                None,
                500_000,
                "epic",
                500,
                f"file-{user_id}",
                "2026-12-18T10:00:00.000Z",
            )
        ]

    client = TestClient(create_app(fake_repository, settings))
    response = client.get("/api/leaderboard", headers=auth_header(202))
    assert response.status_code == 200
    payload = response.json()
    assert len(payload["items"]) == 10
    assert payload["me"]["user_id"] == 2
    assert payload["me"]["place"] == 114


def test_client_cannot_choose_another_user_by_query_parameter(fake_repository, settings) -> None:
    client = TestClient(create_app(fake_repository, settings))
    response = client.get("/api/collection?user_id=2", headers=auth_header(101))
    assert response.status_code == 200
    payload = response.json()
    assert {item["id"] for item in payload["items"]} == {11, 12}


def test_demo_mode_can_serve_empty_live_api_payloads(settings) -> None:
    from dataclasses import replace

    demo_settings = replace(settings, app_mode="demo")
    client = TestClient(create_app(repository=None, settings=demo_settings))
    response = client.get("/api/profile", headers=auth_header(987654321))

    assert response.status_code == 200
    payload = response.json()
    assert payload["total_points"] == 0
    assert payload["capture_count"] == 0
    assert payload["distinct_models"] == 0
    assert payload["most_expensive"] is None
    assert payload["rarest_capture"] is None
