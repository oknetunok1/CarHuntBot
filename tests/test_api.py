from __future__ import annotations

from fastapi.testclient import TestClient

from api import create_app
from conftest import make_init_data


def auth_header(telegram_id: int) -> dict[str, str]:
    return {"Authorization": f"tma {make_init_data(telegram_id)}"}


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
