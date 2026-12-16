"""Подготовка каталога: исходный CSV -> cars.csv формата ТЗ (раздел 5).

    python -m scripts.prepare_dataset --input raw.csv --output data/cars.csv \
        --report data/cars_report.md [--assume-usd]

Выход: UTF-8, заголовок brand,model,generation,price_usd, ключи уникальны.
Правила:
  * цена должна быть однозначной, положительной и в USD; без валюты цена
    принимается только с --assume-usd (оператор подтвердил смысл колонки);
  * явные USD приводятся к целым долларам, половина округляется вверх;
  * для одного ключа с разными ценами берётся медиана (половина вверх),
    расхождение попадает в отчёт;
  * исключённые строки получают причину и попадают в отчёт.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

from game.matching import make_keys
from shared.schemas import Car

OUTPUT_COLUMNS = ("brand", "model", "generation", "price_usd")

COLUMN_SYNONYMS = {
    "brand": ("brand", "make", "manufacturer", "марка"),
    "model": ("model", "модель"),
    "generation": ("generation", "gen", "series", "поколение"),
    "price": ("price_usd", "price usd", "price (usd)", "price", "msrp", "цена"),
    "currency": ("currency", "cur", "валюта"),
}

_USD_MARKS = {"$", "usd", "us$", "u.s. dollar", "dollar", "dollars"}
_OTHER_CURRENCY = re.compile(
    r"[€£¥₽]|\b(eur|gbp|rub|jpy|cny|chf|cad|aud)\b", re.IGNORECASE
)
_PLAIN = re.compile(r"^\d+(\.\d+)?$")
_THOUSANDS_COMMA = re.compile(r"^\d{1,3}(,\d{3})+(\.\d+)?$")
_EU_AMBIGUOUS = re.compile(r"^\d{1,3}(\.\d{3})+$|^\d+,\d{1,2}$")

MAX_EXAMPLES = 5


@dataclass
class PriceParse:
    value: int | None
    reason: str | None = None  # причина исключения


def parse_price(
    raw: str, currency: str = "", *, assume_usd: bool = False
) -> PriceParse:
    """Однозначная положительная цена в USD -> целые доллары, иначе причина."""
    text = (raw or "").strip().replace("\u00a0", " ")
    cur = (currency or "").strip().lower()
    if not text:
        return PriceParse(None, "missing_price")
    if _OTHER_CURRENCY.search(text) or (cur and cur not in _USD_MARKS):
        return PriceParse(None, "non_usd_currency")

    explicit_usd = cur in _USD_MARKS or bool(
        re.search(r"\$|\busd\b", text, re.IGNORECASE)
    )
    number = re.sub(r"\$|\busd\b|\bus\b", "", text, flags=re.IGNORECASE).strip()
    number = number.replace(" ", "").replace("_", "")
    if _EU_AMBIGUOUS.match(number):
        return PriceParse(None, "ambiguous_price_format")
    if _THOUSANDS_COMMA.match(number):
        number = number.replace(",", "")
    if not _PLAIN.match(number):
        return PriceParse(None, "unparseable_price")
    if not (explicit_usd or assume_usd):
        return PriceParse(None, "currency_not_stated")

    try:
        dollars = int(Decimal(number).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    except InvalidOperation:
        return PriceParse(None, "unparseable_price")
    if dollars <= 0:
        return PriceParse(None, "non_positive_price")
    return PriceParse(dollars)


def median_half_up(prices: list[int]) -> int:
    ordered = sorted(prices)
    n = len(ordered)
    if n % 2:
        return ordered[n // 2]
    return (ordered[n // 2 - 1] + ordered[n // 2] + 1) // 2


def clean_text(value: str | None) -> str:
    return " ".join((value or "").split())


@dataclass
class Report:
    source_rows: int = 0
    excluded: Counter = field(default_factory=Counter)
    excluded_examples: dict[str, list[int]] = field(
        default_factory=lambda: defaultdict(list)
    )
    merged_duplicates: int = 0
    discrepancies: list[tuple[str, list[int], int]] = field(default_factory=list)
    kept: int = 0

    def exclude(self, line_no: int, reason: str) -> None:
        self.excluded[reason] += 1
        if len(self.excluded_examples[reason]) < MAX_EXAMPLES:
            self.excluded_examples[reason].append(line_no)

    def render(self) -> str:
        lines = [
            "# Отчёт подготовки каталога",
            "",
            f"- строк в источнике: {self.source_rows}",
            f"- записей в каталоге: {self.kept}",
            f"- исключено строк: {sum(self.excluded.values())}",
            f"- объединено дублей ключа: {self.merged_duplicates}",
            "",
            "## Исключённые строки",
        ]
        if not self.excluded:
            lines.append("нет")
        for reason, count in sorted(self.excluded.items()):
            examples = ", ".join(map(str, self.excluded_examples[reason]))
            lines.append(f"- {reason}: {count} (строки источника: {examples})")
        lines += ["", "## Расхождения цен (взята медиана, половина вверх)"]
        if not self.discrepancies:
            lines.append("нет")
        for label, prices, chosen in self.discrepancies:
            lines.append(f"- {label}: цены {sorted(prices)} -> {chosen}")
        return "\n".join(lines) + "\n"


def detect_columns(
    header: list[str], overrides: dict[str, str | None]
) -> dict[str, str | None]:
    lowered = {h.strip().lower(): h for h in header}
    result: dict[str, str | None] = {}
    for logical, synonyms in COLUMN_SYNONYMS.items():
        chosen = overrides.get(logical)
        if chosen:
            if chosen not in header:
                raise ValueError(f"column {chosen!r} not found in source header")
            result[logical] = chosen
            continue
        result[logical] = next((lowered[s] for s in synonyms if s in lowered), None)
    for required in ("brand", "model", "price"):
        if result[required] is None:
            raise ValueError(f"cannot find {required} column; pass --{required}-col")
    return result


def prepare(
    rows: list[dict[str, str]],
    columns: dict[str, str | None],
    *,
    assume_usd: bool = False,
) -> tuple[list[dict[str, str | int]], Report]:
    report = Report(source_rows=len(rows))
    groups: dict[tuple[str, str, str], dict] = {}

    for index, row in enumerate(rows):
        line_no = index + 2  # строка 1 — заголовок
        brand = clean_text(row.get(columns["brand"] or ""))
        model = clean_text(row.get(columns["model"] or ""))
        generation = (
            clean_text(row.get(columns["generation"] or ""))
            if columns["generation"]
            else ""
        )
        if not brand:
            report.exclude(line_no, "missing_brand")
            continue
        if not model:
            report.exclude(line_no, "missing_model")
            continue
        currency = row.get(columns["currency"] or "", "") if columns["currency"] else ""
        parsed = parse_price(
            row.get(columns["price"] or "", ""), currency, assume_usd=assume_usd
        )
        if parsed.value is None:
            report.exclude(line_no, parsed.reason or "unparseable_price")
            continue
        keys = make_keys(brand, model, generation or None)
        if not keys[0] or not keys[1]:
            report.exclude(line_no, "empty_key")
            continue
        group = groups.setdefault(
            keys,
            {"brand": brand, "model": model, "generation": generation, "prices": []},
        )
        group["prices"].append(parsed.value)

    output: list[dict[str, str | int]] = []
    for keys in sorted(groups):
        group = groups[keys]
        prices = group["prices"]
        report.merged_duplicates += len(prices) - 1
        price = median_half_up(prices)
        if len(set(prices)) > 1:
            label = " / ".join(part for part in keys if part)
            report.discrepancies.append((label, prices, price))
        output.append(
            {
                "brand": group["brand"],
                "model": group["model"],
                "generation": group["generation"],
                "price_usd": price,
            }
        )
    report.kept = len(output)
    return output, report


def write_catalog(path: Path, records: list[dict[str, str | int]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=OUTPUT_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)


def read_prepared_catalog(path: Path | str) -> list[Car]:
    """Прочитать подготовленный cars.csv в Car (id по порядку, с 1).

    Нужен для оценки качества и тестов; настоящие id выдаёт SQLite.
    """
    cars: list[Car] = []
    with Path(path).open(encoding="utf-8", newline="") as handle:
        for number, row in enumerate(csv.DictReader(handle), start=1):
            brand_key, model_key, generation_key = make_keys(
                row["brand"], row["model"], row["generation"] or None
            )
            cars.append(
                Car(
                    id=number,
                    brand=row["brand"],
                    model=row["model"],
                    generation=row["generation"] or None,
                    brand_key=brand_key,
                    model_key=model_key,
                    generation_key=generation_key,
                    price_usd=int(row["price_usd"]),
                )
            )
    return cars


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Prepare Car Hunt catalog CSV")
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--report", type=Path, help="markdown report path")
    parser.add_argument("--delimiter", default=",")
    parser.add_argument("--encoding", default="utf-8-sig")
    parser.add_argument(
        "--assume-usd",
        action="store_true",
        help="prices without a currency are USD (confirm in docs/catalog.md first)",
    )
    for logical in ("brand", "model", "generation", "price", "currency"):
        parser.add_argument(f"--{logical}-col")
    args = parser.parse_args(argv)

    with args.input.open(encoding=args.encoding, newline="") as handle:
        reader = csv.DictReader(handle, delimiter=args.delimiter)
        rows = list(reader)
        header = list(reader.fieldnames or [])
    try:
        columns = detect_columns(
            header, {k: getattr(args, f"{k}_col") for k in COLUMN_SYNONYMS}
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    records, report = prepare(rows, columns, assume_usd=args.assume_usd)
    write_catalog(args.output, records)
    text = report.render()
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
