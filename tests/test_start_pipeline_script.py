import json
import logging
import sys

import pytest

from scripts import start_pipeline


def test_runner_saves_json_without_printing_it_and_reports_failures(tmp_path, monkeypatch, capsys, caplog):
    samples = tmp_path / "samples"
    samples.mkdir()
    (samples / "good").mkdir()
    (samples / "broken").mkdir()
    output = tmp_path / "output"
    result = {
        "case_id": "good",
        "decision": "needs_review",
        "documents": {"invoice": {"typed": {"invoice_id": "INV-1"}}},
        "checks": [],
        "review_reasons": ["Missing PO"],
    }

    def fake_run_case(case_dir, *, cu_client):
        if case_dir.name == "broken":
            raise RuntimeError("extraction failed")
        return result

    monkeypatch.setattr(start_pipeline, "SAMPLES_DIR", samples)
    monkeypatch.setattr(start_pipeline, "OUTPUT_DIR", output)
    monkeypatch.setattr(start_pipeline, "ContentUnderstandingClient", lambda **kwargs: object())
    monkeypatch.setattr(start_pipeline, "run_case", fake_run_case)
    monkeypatch.setattr(sys, "argv", ["start_pipeline.py", "good", "broken", "missing"])

    with caplog.at_level(logging.INFO):
        exit_code = start_pipeline.main()

    assert exit_code == 1
    assert capsys.readouterr().out == ""
    saved = (output / "good.json").read_text(encoding="utf-8")
    assert "\x1b" not in saved
    assert json.loads(saved) == result
    assert "Case failed: case=broken" in caplog.text
    assert "Unknown case: missing" in caplog.text
    assert "Decision: needs_review" in caplog.text
    assert "good.json" in caplog.text
    assert "INV-1" not in caplog.text
    save_record = next(record for record in caplog.records if record.getMessage().startswith("Result saved:"))
    assert save_record.stage == "success"


def test_runner_succeeds_when_all_cases_succeed(tmp_path, monkeypatch, capsys):
    samples = tmp_path / "samples"
    (samples / "good").mkdir(parents=True)
    monkeypatch.setattr(start_pipeline, "SAMPLES_DIR", samples)
    monkeypatch.setattr(start_pipeline, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setattr(start_pipeline, "ContentUnderstandingClient", lambda **kwargs: object())
    monkeypatch.setattr(
        start_pipeline, "run_case",
        lambda case_dir, *, cu_client: {"case_id": case_dir.name, "decision": "ready_for_approval"},
    )
    monkeypatch.setattr(sys, "argv", ["start_pipeline.py", "good"])

    assert start_pipeline.main() == 0
    assert capsys.readouterr().out == ""
    assert json.loads((tmp_path / "output" / "good.json").read_text())["decision"] == "ready_for_approval"


@pytest.mark.parametrize(
    ("stage", "color"),
    [
        ("invoice", "\x1b[35m"),
        ("purchase_order", "\x1b[36m"),
        ("goods_receipt", "\x1b[33m"),
        ("image", "\x1b[34m"),
        ("success", "\x1b[32m"),
    ],
)
def test_stage_formatter_colors_progress(stage, color):
    record = logging.LogRecord("test", logging.INFO, "", 1, "progress", (), None)
    record.stage = stage
    assert start_pipeline.StageFormatter(color=True).format(record).startswith(color)
    assert "\x1b" not in start_pipeline.StageFormatter(color=False).format(record)


def test_stage_formatter_colors_errors_red_even_with_another_stage():
    record = logging.LogRecord("test", logging.ERROR, "", 1, "failed", (), None)
    record.stage = "invoice"
    assert start_pipeline.StageFormatter(color=True).format(record).startswith("\x1b[31m")
