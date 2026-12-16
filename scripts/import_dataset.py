"""Импорт каталога cars.csv в SQLite (раздел 5 ТЗ): одна транзакция.

    python -m scripts.import_dataset --csv data/cars.csv --db data/car_hunt.db

Формат: UTF-8, заголовок brand,model,generation,price_usd. Ключи считает
game.matching.make_keys, то же самое делает сопоставление ответа LLM.
Повторный запуск обновляет цену и отображаемые поля по составному ключу,
ID записей и старые находки не трогает. Любая ошибка формата или дубль
ключа отменяет весь импорт: в базу ничего не попадает.
Если ключи существующих записей должны измениться (правка алиасов брендов),
нужен явный план миграции: импортёр такие записи добавит как новые.
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from database.connection import init_db, write_transaction
from game.matching import make_keys

EXPECTED_HEADER = ["brand", "model", "generation", "price_usd"]
MAX_ERRORS_SHOWN = 20


class CatalogImportError(Exception):
    """Ошибка данных каталога; сообщение содержит номера строк."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors[:MAX_ERRORS_SHOWN]))
        self.errors = errors


@dataclass
class ImportResult:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    keys: set[tuple[str, str, str]] = field(default_factory=set)

    @property
    def total(self) -> int:
        return self.inserted + self.updated + self.unchanged


def read_catalog(csv_path: Path | str) -> list[dict]:
    """Прочитать и проверить CSV; при любых ошибках бросить CatalogImportError."""
    errors: list[str] = []
    rows: list[dict] = []
    seen: dict[tuple[str, str, str], int] = {}
    with Path(csv_path).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        if header != EXPECTED_HEADER:
            raise CatalogImportError(
                [f"header must be {','.join(EXPECTED_HEADER)}, got {header}"]
            )
        for line_no, raw in enumerate(reader, start=2):
            if not raw or all(not cell.strip() for cell in raw):
                continue
            if len(raw) != len(EXPECTED_HEADER):
                errors.append(f"line {line_no}: expected 4 columns, got {len(raw)}")
                continue
            brand, model, generation, price = (" ".join(c.split()) for c in raw)
            if not brand or not model:
                errors.append(f"line {line_no}: brand and model are required")
                continue
            if not price.isascii() or not price.isdigit() or int(price) <= 0:
                errors.append(f"line {line_no}: price_usd must be a positive integer")
                continue
            keys = make_keys(brand, model, generation or None)
            if not keys[0] or not keys[1]:
                errors.append(f"line {line_no}: empty brand or model key")
                continue
            if keys in seen:
                errors.append(
                    f"line {line_no}: duplicate key {keys} (first at line {seen[keys]})"
                )
                continue
            seen[keys] = line_no
            rows.append(
                {
                    "brand": brand,
                    "model": model,
                    "generation": generation or None,
                    "keys": keys,
                    "price_usd": int(price),
                }
            )
    if errors:
        raise CatalogImportError(errors)
    return rows


def import_catalog(db_path: Path | str, csv_path: Path | str) -> ImportResult:
    rows = read_catalog(csv_path)  # вся проверка до первой записи в БД
    init_db(db_path)
    result = ImportResult()
    with write_transaction(db_path) as conn:
        for row in rows:
            brand_key, model_key, generation_key = row["keys"]
            existing = conn.execute(
                """SELECT brand, model, generation, price_usd FROM cars
                   WHERE brand_key = ? AND model_key = ? AND generation_key = ?""",
                row["keys"],
            ).fetchone()
            new_values = (
                row["brand"],
                row["model"],
                row["generation"],
                row["price_usd"],
            )
            if existing is None:
                conn.execute(
                    """INSERT INTO cars (brand, model, generation, brand_key, model_key,
                           generation_key, price_usd) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        *new_values[:3],
                        brand_key,
                        model_key,
                        generation_key,
                        new_values[3],
                    ),
                )
                result.inserted += 1
            elif tuple(existing) == new_values:
                result.unchanged += 1
            else:
                conn.execute(
                    """UPDATE cars SET brand = ?, model = ?, generation = ?, price_usd = ?
                       WHERE brand_key = ? AND model_key = ? AND generation_key = ?""",
                    (*new_values, brand_key, model_key, generation_key),
                )
                result.updated += 1
            result.keys.add(row["keys"])
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Import the Car Hunt catalog into SQLite"
    )
    parser.add_argument("--csv", required=True, type=Path)
    parser.add_argument("--db", type=Path, default=os.environ.get("DB_PATH"))
    args = parser.parse_args(argv)
    if args.db is None:
        print("error: pass --db or set DB_PATH", file=sys.stderr)
        return 2
    try:
        result = import_catalog(args.db, args.csv)
    except CatalogImportError as exc:
        print(
            f"error: catalog was not imported ({len(exc.errors)} problem(s)):",
            file=sys.stderr,
        )
        for message in exc.errors[:MAX_ERRORS_SHOWN]:
            print(f"  {message}", file=sys.stderr)
        return 2
    print(
        f"imported {result.total} cars: inserted {result.inserted}, "
        f"updated {result.updated}, unchanged {result.unchanged}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
