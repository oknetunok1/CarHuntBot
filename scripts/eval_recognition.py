"""Оценка качества распознавания на реальных фото (раздел 10, №2, к 16 декабря).

    LLM_API_KEY=... python -m scripts.eval_recognition \
        --manifest eval/manifest.csv --catalog data/cars.csv \
        --provider anthropic --model <model-id> --report eval/report.md

manifest.csv: image_path,expected_is_car,expected_brand,expected_model,expected_generation
(expected_is_car: true/false; для кадров без авто остальные колонки пустые).
Ключ API берётся только из переменной окружения LLM_API_KEY. В отчёт попадают
настройки, объём выборки, доля точных и примеры неудач: без фото и сырых ответов.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import os
import sys
import time
from collections import Counter
from datetime import date
from pathlib import Path

from game.matching import FUZZY_THRESHOLD, MIN_SCORE_GAP, make_keys
from game.service import decide
from recognition.client import RecognitionClient, build_client
from recognition.errors import RecognitionError
from scripts.prepare_dataset import read_prepared_catalog
from shared.schemas import Car

MAX_FAILURE_EXAMPLES = 15


async def evaluate(
    client: RecognitionClient,
    manifest: list[dict[str, str]],
    base_dir: Path,
    catalog: list[Car],
    *,
    delay: float = 0.0,
) -> tuple[Counter, list[str], int]:
    verdicts: Counter = Counter()
    failures: list[str] = []
    with_car = 0
    for row in manifest:
        name = row["image_path"]
        expects_car = row["expected_is_car"].strip().lower() == "true"
        with_car += expects_car
        try:
            rec = await client.recognize_car((base_dir / name).read_bytes())
        except RecognitionError as exc:
            verdicts["llm_error"] += 1
            failures.append(f"- {name}: ошибка {exc.safe_code}")
            continue
        finally:
            if delay:
                await asyncio.sleep(delay)

        decision = decide(rec, catalog)
        if not expects_car:
            ok = decision.code == "not_car"
            verdicts["correct_reject" if ok else "false_positive"] += 1
            if not ok:
                failures.append(f"- {name}: кадра без авто засчитан как {decision.code}")
            continue

        want = make_keys(
            row["expected_brand"],
            row["expected_model"],
            row["expected_generation"] or None,
        )
        if decision.code == "found" and decision.car is not None:
            car = decision.car
            exact = (car.brand_key, car.model_key) == want[:2] and (
                not want[2] or car.generation_key == want[2]
            )
            verdicts["exact" if exact else "wrong_model"] += 1
            if not exact:
                failures.append(
                    f"- {name}: ждали {row['expected_brand']} {row['expected_model']}, "
                    f"засчитано {car.brand} {car.model}"
                )
        else:
            verdicts[decision.code] += 1
            failures.append(
                f"- {name}: ждали {row['expected_brand']} {row['expected_model']}; "
                f"LLM: {rec.brand} / {rec.model} / {rec.generation}; итог {decision.code}"
            )
    return verdicts, failures, with_car


def render_report(
    verdicts: Counter,
    failures: list[str],
    with_car: int,
    *,
    provider: str,
    model: str,
    seconds: float,
) -> str:
    total = sum(verdicts.values())
    share = f"{verdicts['exact'] / with_car:.0%}" if with_car else "n/a"
    lines = [
        "# Оценка распознавания",
        "",
        f"- дата: {date.today().isoformat()}",
        f"- провайдер / модель: {provider} / {model}",
        f"- пороги: fuzz.ratio >= {FUZZY_THRESHOLD}, отрыв >= {MIN_SCORE_GAP}",
        f"- объём выборки: {total} (с автомобилем: {with_car})",
        f"- доля точных распознаваний (среди кадров с авто): {share}",
        f"- время прогона: {seconds:.0f} с",
        "",
        "## Распределение итогов",
        *[f"- {k}: {v}" for k, v in sorted(verdicts.items())],
        "",
        "## Примеры неудач",
        *(failures[:MAX_FAILURE_EXAMPLES] or ["нет"]),
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate recognition quality")
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--mode", default="live", choices=["live", "stub"])
    parser.add_argument("--provider")
    parser.add_argument("--model")
    parser.add_argument("--base-url")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--delay", type=float, default=0.0, help="seconds between requests")
    args = parser.parse_args(argv)

    try:
        client = build_client(
            args.mode,
            provider=args.provider,
            model=args.model,
            api_key=os.environ.get(
                "YANDEX_API_KEY" if args.provider == "yandex" else "LLM_API_KEY"
            ),
            base_url=args.base_url,
            yandex_folder_id=os.environ.get("YANDEX_FOLDER_ID"),
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    with args.manifest.open(encoding="utf-8-sig", newline="") as handle:
        manifest = list(csv.DictReader(handle))
    catalog = read_prepared_catalog(args.catalog)

    async def run() -> tuple[Counter, list[str], int]:
        try:
            return await evaluate(client, manifest, args.manifest.parent, catalog, delay=args.delay)
        finally:
            closer = getattr(client, "aclose", None)
            if closer is not None:
                await closer()

    started = time.monotonic()
    verdicts, failures, with_car = asyncio.run(run())
    text = render_report(
        verdicts,
        failures,
        with_car,
        provider=args.provider or args.mode,
        model=args.model or args.mode,
        seconds=time.monotonic() - started,
    )
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
