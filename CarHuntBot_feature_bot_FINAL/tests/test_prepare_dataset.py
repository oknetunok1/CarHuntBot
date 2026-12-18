import csv
from pathlib import Path

import pytest

from game.matching import find_matching_car
from game.scoring import calculate_reward
from scripts.prepare_dataset import (
    main,
    median_half_up,
    parse_price,
    prepare,
    read_prepared_catalog,
)
from shared.schemas import Recognition

FIXTURE = Path(__file__).parent.parent / "data" / "cars_fixture.csv"
COLS = {"brand": "brand", "model": "model", "generation": "generation",
        "price": "price", "currency": None}  # fmt: skip


def rows(*items):
    return [
        {"brand": b, "model": m, "generation": g, "price": p} for b, m, g, p in items
    ]


@pytest.mark.parametrize(
    ("raw", "currency", "assume", "value", "reason"),
    [
        ("230000", "", True, 230_000, None),
        ("$230,000", "", False, 230_000, None),
        ("USD 230 000", "", False, 230_000, None),
        ("1999.50", "", True, 2_000, None),  # половина вверх
        ("1999.49", "", True, 1_999, None),
        ("230000", "usd", False, 230_000, None),
        ("230000", "", False, None, "currency_not_stated"),
        ("", "", True, None, "missing_price"),
        ("   ", "USD", True, None, "missing_price"),
        ("€230,000", "", True, None, "non_usd_currency"),
        ("230000", "EUR", True, None, "non_usd_currency"),
        ("230000 RUB", "", True, None, "non_usd_currency"),
        ("0", "", True, None, "non_positive_price"),
        ("0.4", "", True, None, "non_positive_price"),
        ("-5", "", True, None, "unparseable_price"),
        ("abc", "", True, None, "unparseable_price"),
        ("230.000", "", True, None, "ambiguous_price_format"),
        ("230,5", "", True, None, "ambiguous_price_format"),
    ],
)
def test_parse_price(raw, currency, assume, value, reason):
    parsed = parse_price(raw, currency, assume_usd=assume)
    assert (parsed.value, parsed.reason) == (value, reason)


def test_median_half_up():
    assert median_half_up([5]) == 5
    assert median_half_up([1, 9, 5]) == 5
    assert median_half_up([100, 101]) == 101  # 100.5 -> 101
    assert median_half_up([100, 102, 110, 111]) == 106  # (102+110)/2


def test_prepare_excludes_bad_rows_and_reports():
    source = rows(
        ("Porsche", "911 Turbo S", "992", "230000"),
        ("Porsche", "Cayenne", "", ""),  # нет цены
        ("Porsche", "Macan", "", "€50,000"),  # не USD
        ("", "Mystery", "", "1000"),  # нет марки
        ("Ford", "", "", "1000"),  # нет модели
        ("Ford", "GT", "", "0"),  # цена 0
    )
    records, report = prepare(source, COLS, assume_usd=True)
    assert [r["model"] for r in records] == ["911 Turbo S"]
    assert report.source_rows == 6 and report.kept == 1
    assert report.excluded == {
        "missing_price": 1, "non_usd_currency": 1, "missing_brand": 1,
        "missing_model": 1, "non_positive_price": 1,
    }  # fmt: skip
    assert report.excluded_examples["missing_price"] == [3]  # строка источника
    text = report.render()
    assert "missing_price: 1" in text and "строки источника: 3" in text


def test_duplicates_use_median_and_report_discrepancy():
    source = rows(
        ("BMW", "M3", "", "70000"),
        ("bmw", "M3", "", "80001"),  # тот же ключ после нормализации
        ("BMW", "M3", "", "75000"),
        ("Honda", "Civic", "", "25000"),
        ("Honda", "Civic", "", "25000"),  # дубль без расхождения
    )
    records, report = prepare(source, COLS, assume_usd=True)
    by_model = {r["model"]: r["price_usd"] for r in records}
    assert by_model == {"M3": 75_000, "Civic": 25_000}
    assert report.merged_duplicates == 3
    assert len(report.discrepancies) == 1 and "bmw / m3" in report.discrepancies[0][0]


def test_keys_collapse_brand_prefix_and_aliases():
    source = rows(
        ("VW", "VW Golf GTI", "", "35000"), ("Volkswagen", "Golf GTI", "", "36000")
    )
    records, report = prepare(source, COLS, assume_usd=True)
    assert len(records) == 1 and records[0]["price_usd"] == 35_500
    assert report.discrepancies


def test_cli_end_to_end(tmp_path, capsys):
    src = tmp_path / "raw.csv"
    src.write_text(
        "Make,Model,Series,MSRP,Currency\n"
        "Porsche,911 Turbo S,992,230000,USD\n"
        "Porsche,911 Turbo S,992,232000,USD\n"
        "Bugatti,Veyron,,1900000,USD\n"
        "Skoda,Octavia,,20000,EUR\n"
        "Fiat,Panda,,,USD\n",
        encoding="utf-8",
    )
    out, report = tmp_path / "cars.csv", tmp_path / "report.md"
    code = main(["--input", str(src), "--output", str(out), "--report", str(report)])
    assert code == 0
    with out.open(encoding="utf-8", newline="") as fh:
        parsed = list(csv.DictReader(fh))
    assert (
        out.read_text(encoding="utf-8").splitlines()[0]
        == "brand,model,generation,price_usd"
    )
    assert parsed == [
        {
            "brand": "Bugatti",
            "model": "Veyron",
            "generation": "",
            "price_usd": "1900000",
        },
        {
            "brand": "Porsche",
            "model": "911 Turbo S",
            "generation": "992",
            "price_usd": "231000",
        },
    ]
    text = report.read_text(encoding="utf-8")
    assert "non_usd_currency: 1" in text and "missing_price: 1" in text
    assert "231000" in text  # медиана двух цен 230000 и 232000


def test_cli_requires_known_columns(tmp_path, capsys):
    src = tmp_path / "raw.csv"
    src.write_text("a,b,c\n1,2,3\n", encoding="utf-8")
    assert main(["--input", str(src), "--output", str(tmp_path / "o.csv")]) == 2
    assert "cannot find" in capsys.readouterr().err


def test_cli_without_currency_and_without_flag_excludes_everything(tmp_path):
    src = tmp_path / "raw.csv"
    src.write_text("brand,model,price\nFord,GT,450000\n", encoding="utf-8")
    out = tmp_path / "o.csv"
    assert main(["--input", str(src), "--output", str(out)]) == 0
    assert out.read_text(encoding="utf-8").strip() == "brand,model,generation,price_usd"


# --- фикстура каталога для CI ---------------------------------------------


def test_fixture_is_already_in_prepared_format_and_keys_are_unique():
    cars = read_prepared_catalog(FIXTURE)
    keys = {(c.brand_key, c.model_key, c.generation_key) for c in cars}
    assert len(keys) == len(cars) >= 10
    source = list(csv.DictReader(FIXTURE.open(encoding="utf-8")))
    _records, report = prepare(
        [{**r, "price": r["price_usd"]} for r in source], COLS, assume_usd=True
    )
    assert report.kept == len(cars) and not report.excluded and not report.discrepancies


def test_fixture_stub_scenario_and_examples_from_spec():
    cars = read_prepared_catalog(FIXTURE)
    stub = Recognition(
        is_car=True,
        brand="Porsche",
        model="911 Turbo S",
        generation="992",
        color="black",
    )
    match = find_matching_car(stub, [c for c in cars if c.brand_key == "porsche"])
    assert match.code == "matched" and match.car.price_usd == 230_000
    assert calculate_reward(match.car.price_usd).points == 150
    veyron = next(c for c in cars if c.model_key == "veyron")
    assert calculate_reward(veyron.price_usd).points == 300
