import pytest

from game.scoring import RARITY_TITLES, InvalidPriceError, calculate_reward


@pytest.mark.parametrize(
    ("price", "rarity", "points"),
    [
        (1, "common", 10),
        (39_999, "common", 10),
        (40_000, "uncommon", 25),
        (79_999, "uncommon", 25),
        (80_000, "rare", 50),
        (199_999, "rare", 50),
        (200_000, "epic", 150),
        (230_000, "epic", 150),  # пример из ТЗ: Porsche 911 Turbo S
        (499_999, "epic", 150),
        (500_000, "legendary", 300),
        (1_900_000, "legendary", 300),  # Bugatti Veyron
    ],
)
def test_reward_on_both_sides_of_every_threshold(price, rarity, points):
    reward = calculate_reward(price)
    assert (reward.rarity, reward.points) == (rarity, points)


@pytest.mark.parametrize("bad", [0, -1, -500_000, True, 1.5, 100.0, "100", None])
def test_invalid_price_is_data_error(bad):
    with pytest.raises(InvalidPriceError):
        calculate_reward(bad)


def test_every_rarity_has_title():
    assert set(RARITY_TITLES) == {"common", "uncommon", "rare", "epic", "legendary"}
