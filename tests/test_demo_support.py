from __future__ import annotations

from dev_support import DemoRepository


def test_demo_repository_registers_and_updates_user_without_losing_identity() -> None:
    repo = DemoRepository()
    first = repo.register_user(12345, "driver", "First Name")
    second = repo.register_user(12345, "new_name", "Updated Name")

    assert first.id == second.id
    assert second.telegram_id == 12345
    assert second.username == "new_name"
    assert second.display_name == "Updated Name"


def test_demo_repository_returns_empty_collection_and_zero_profile() -> None:
    repo = DemoRepository()
    user = repo.register_user(12345, "driver", "Driver")

    page = repo.get_collection(user.id, limit=12, offset=0)
    profile = repo.get_profile(user.id)

    assert page.items == []
    assert page.total == 0
    assert profile.total_points == 0
    assert profile.capture_count == 0
    assert profile.distinct_models == 0


def test_demo_repository_leaderboard_is_stable_for_equal_scores() -> None:
    repo = DemoRepository()
    first = repo.register_user(100, "first", "First")
    second = repo.register_user(200, "second", "Second")

    rows = repo.get_leaderboard(limit=10)

    assert [row["user_id"] for row in rows] == [first.id, second.id]
    assert [row["total_points"] for row in rows] == [0, 0]


def test_demo_repository_requires_photo_identifier() -> None:
    repo = DemoRepository()
    user = repo.register_user(12345, None, "Driver")

    try:
        repo.was_captured(user.id)
    except ValueError as exc:
        assert "identifier" in str(exc)
    else:  # pragma: no cover - assertion branch
        raise AssertionError("Expected photo identifier validation")
