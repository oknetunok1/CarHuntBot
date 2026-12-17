from __future__ import annotations

from types import SimpleNamespace

from bot.messages import format_outcome


def test_found_outcome_contains_all_required_game_details() -> None:
    outcome = SimpleNamespace(
        code="found",
        capture=SimpleNamespace(
            brand="Porsche",
            model="911 Turbo S",
            generation="992",
            price_usd=230000,
            rarity="epic",
            points=150,
        ),
        total_points=175,
    )
    text = format_outcome(outcome)
    assert "Porsche 911 Turbo S" in text
    assert "$230,000" in text
    assert "Эпическая" in text
    assert "+150" in text
    assert "175" in text


def test_non_found_outcome_uses_technical_spec_message() -> None:
    assert format_outcome(SimpleNamespace(code="duplicate_photo")) == (
        "Этот снимок уже есть в твоей коллекции."
    )
