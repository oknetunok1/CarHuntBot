import sqlite3
from pathlib import Path

import pytest

from database.repository import SqliteRepository
from game.scoring import calculate_reward
from scripts.import_dataset import (
    CatalogImportError,
    import_catalog,
    main,
    read_catalog,
)

FIXTURE = Path(__file__).parent.parent / "data" / "cars_fixture.csv"
HEADER = "brand,model,generation,price_usd\n"


def write(path, body, header=HEADER):
    path.write_text(header + body, encoding="utf-8")
    return path


def count(db):
    with sqlite3.connect(db) as conn:
        return conn.execute("SELECT COUNT(*) FROM cars").fetchone()[0]


def test_fixture_imports_and_is_reproducible(tmp_path):
    db = tmp_path / "x.db"
    first = import_catalog(db, FIXTURE)
    again = import_catalog(db, FIXTURE)
    assert (first.inserted, first.total) == (15, 15)
    assert (again.inserted, again.updated, again.unchanged) == (0, 0, 15)
    repo = SqliteRepository(db)
    cars = repo.get_catalog_candidates("porsche")
    assert [(c.model_key, c.generation_key, c.price_usd) for c in cars][:2] == [
        ("911 turbo s", "992", 230_000),
        ("911 turbo s", "991", 190_000),
    ]


def test_reimport_updates_price_and_display_keeps_ids_and_old_captures(tmp_path):
    db = tmp_path / "x.db"
    csv = write(
        tmp_path / "c.csv", "Porsche,911 Turbo S,992,230000\nFord,Mustang GT,,45000\n"
    )
    import_catalog(db, csv)
    repo = SqliteRepository(db)
    user = repo.register_user(1, None, "Alice")
    car = repo.get_catalog_candidates("porsche")[0]
    task = repo.create_task(user.id, 1, 1, "f", "u")
    repo.save_capture(
        str(task.task.task_id), car.id, "a" * 64, calculate_reward(car.price_usd)
    )

    csv = write(
        tmp_path / "c.csv",
        "PORSCHE,911  Turbo S,992,250000\nFord,Mustang GT,,45000\nHonda,Civic,,25000\n",
    )
    result = import_catalog(db, csv)
    assert (result.inserted, result.updated, result.unchanged) == (1, 1, 1)
    updated = repo.get_catalog_candidates("porsche")[0]
    assert (updated.id, updated.brand, updated.price_usd) == (
        car.id,
        "PORSCHE",
        250_000,
    )
    item = repo.get_collection(user.id).items[0]
    assert (item.price_usd, item.rarity, item.points) == (
        230_000,
        "epic",
        150,
    )  # снимок цены
    assert repo.get_profile(user.id).total_points == 150


def test_cars_missing_from_new_csv_are_kept(tmp_path):
    db = tmp_path / "x.db"
    import_catalog(
        db, write(tmp_path / "a.csv", "Ford,Mustang GT,,45000\nHonda,Civic,,25000\n")
    )
    import_catalog(db, write(tmp_path / "b.csv", "Honda,Civic,,26000\n"))
    assert count(db) == 2


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        ("Ford,,,1000\n", "brand and model"),
        (",Mustang,,1000\n", "brand and model"),
        ("Ford,Mustang,,0\n", "positive integer"),
        ("Ford,Mustang,,-5\n", "positive integer"),
        ("Ford,Mustang,,12.5\n", "positive integer"),
        ("Ford,Mustang,,1e5\n", "positive integer"),
        ("Ford,Mustang,,\n", "positive integer"),
        ("Ford,Mustang,,١٢٣\n", "positive integer"),  # не-ASCII цифры
        ("Ford,Mustang,1000\n", "4 columns"),
        ("Ford,Mustang,,1,extra\n", "4 columns"),
        ("Ford,GT,,100\nford,  gt ,,200\n", "duplicate key"),
        (
            "VW,Golf,,100\nVolkswagen,VW Golf,,200\n",
            "duplicate key",
        ),  # алиас + префикс бренда
        ("!!!,???,,100\n", "empty brand or model key"),
    ],
)
def test_bad_csv_is_rejected_atomically(tmp_path, body, fragment):
    db = tmp_path / "x.db"
    csv = write(
        tmp_path / "bad.csv", "Honda,Civic,,25000\n" + body
    )  # первая строка валидна
    with pytest.raises(CatalogImportError) as info:
        import_catalog(db, csv)
    assert fragment in str(info.value)
    assert not db.exists() or count(db) == 0  # ничего не импортировано


def test_bad_header_is_rejected(tmp_path):
    csv = write(
        tmp_path / "bad.csv", "Ford,GT,,100\n", header="make,model,generation,price\n"
    )
    with pytest.raises(CatalogImportError) as info:
        read_catalog(csv)
    assert "header" in str(info.value)


def test_bom_blank_lines_and_whitespace_are_tolerated(tmp_path):
    csv = tmp_path / "c.csv"
    csv.write_bytes(
        ("\ufeff" + HEADER + "\n  Ford ,  Mustang   GT , ,45000\n\n").encode("utf-8")
    )
    rows = read_catalog(csv)
    assert [(r["brand"], r["model"], r["generation"]) for r in rows] == [
        ("Ford", "Mustang GT", None)
    ]


def test_cli_success_and_failure(tmp_path, capsys):
    db = tmp_path / "x.db"
    assert main(["--csv", str(FIXTURE), "--db", str(db)]) == 0
    assert "imported 15 cars: inserted 15" in capsys.readouterr().out
    bad = write(tmp_path / "bad.csv", "Ford,GT,,0\n")
    assert main(["--csv", str(bad), "--db", str(db)]) == 2
    err = capsys.readouterr().err
    assert "was not imported" in err and "line 2" in err
    assert count(db) == 15


def test_cli_requires_db(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("DB_PATH", raising=False)
    assert main(["--csv", str(FIXTURE)]) == 2
    assert "DB_PATH" in capsys.readouterr().err
