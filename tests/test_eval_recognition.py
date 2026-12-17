import asyncio
from pathlib import Path

from recognition.client import StubRecognitionClient
from recognition.errors import TemporaryRecognitionError
from scripts.eval_recognition import evaluate, main, render_report
from scripts.prepare_dataset import read_prepared_catalog

FIXTURE = Path(__file__).parent.parent / "data" / "cars_fixture.csv"


def write_manifest(tmp_path):
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        (tmp_path / name).write_bytes(b"\xff\xd8\xffx")
    manifest = tmp_path / "manifest.csv"
    manifest.write_text(
        "image_path,expected_is_car,expected_brand,expected_model,expected_generation\n"
        "a.jpg,true,Porsche,911 Turbo S,992\n"
        "b.jpg,true,Bugatti,Veyron,\n"
        "c.jpg,false,,,\n",
        encoding="utf-8",
    )
    return manifest


def test_stub_run_reports_exact_rate_and_failures(tmp_path):
    manifest = write_manifest(tmp_path)
    report = tmp_path / "report.md"
    code = main(["--manifest", str(manifest), "--catalog", str(FIXTURE),
                 "--mode", "stub", "--report", str(report)])  # fmt: skip
    assert code == 0
    text = report.read_text(encoding="utf-8")
    assert "объём выборки: 3 (с автомобилем: 2)" in text
    assert (
        "доля точных распознаваний (среди кадров с авто): 50%" in text
    )  # Porsche верно
    assert "false_positive: 1" in text and "wrong_model: 1" in text


def test_llm_errors_are_counted_with_safe_code(tmp_path):
    manifest = write_manifest(tmp_path)
    import csv

    rows = list(csv.DictReader(manifest.open(encoding="utf-8")))
    client = StubRecognitionClient(TemporaryRecognitionError("llm_timeout"))
    verdicts, failures, with_car = asyncio.run(
        evaluate(client, rows, tmp_path, read_prepared_catalog(FIXTURE))
    )
    assert verdicts["llm_error"] == 3 and "llm_timeout" in failures[0]
    assert with_car == 2  # кадр без авто в «с автомобилем» не входит
    text = render_report(
        verdicts, failures, with_car, provider="x", model="y", seconds=1
    )
    assert "доля точных распознаваний (среди кадров с авто): 0%" in text


def test_live_mode_without_settings_fails_cleanly(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    manifest = write_manifest(tmp_path)
    assert main(["--manifest", str(manifest), "--catalog", str(FIXTURE)]) == 2
    assert "LLM_PROVIDER" in capsys.readouterr().err
