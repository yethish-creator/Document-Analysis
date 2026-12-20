"""Run the full case pipeline against case folders using real Azure services.
Write each case's extraction, decision, checks and evidence to output/<case>.json.
Requires:
- CU_ENDPOINT / CU_API_KEY (Content Understanding) — see .env.example
- FOUNDRY_VISION_ENDPOINT / FOUNDRY_VISION_API_KEY / FOUNDRY_VISION_DEPLOYMENT
  (only used when the invoice, PO and goods receipt all reconcile and the case
  includes a standalone evidentiary photo, e.g. clean_case's delivery_photo.png)

Usage:
    python scripts/start_pipeline.py [case_name ...]

With no arguments, runs every case under data/samples/.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.clients.content_understanding_client import ContentUnderstandingClient  # noqa: E402
from app.extraction.invoice import ANALYZER_ID as INVOICE_ANALYZER_ID  # noqa: E402
from app.pipeline.run_case import run_case  # noqa: E402

SAMPLES_DIR = ROOT / "data" / "samples"
OUTPUT_DIR = ROOT / "output"

STAGE_COLORS = {
    "invoice": "\033[35m",
    "purchase_order": "\033[36m",
    "goods_receipt": "\033[33m",
    "image": "\033[34m",
    "success": "\033[32m",
    "review": "\033[33m",
    "reject": "\033[31m",
}
RESET = "\033[0m"


class StageFormatter(logging.Formatter):
    def __init__(self, *, color: bool):
        super().__init__("%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
        self.color = color

    def format(self, record: logging.LogRecord) -> str:
        message = super().format(record)
        if not self.color:
            return message
        stage = "reject" if record.levelno >= logging.ERROR else record.__dict__.get("stage")
        color = STAGE_COLORS.get(stage, "")
        return f"{color}{message}{RESET}" if color else message


def save_invoice_response(file_path: Path, body: dict) -> None:
    path = OUTPUT_DIR / "raw" / f"{file_path.parent.name}.{INVOICE_ANALYZER_ID}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    logging.getLogger(__name__).info("Raw invoice response saved: %s", path)


def save_current_custom_response(file_path: Path, body: dict) -> None:
    if body.get("status") != "Succeeded":
        return
    result = body.get("result")
    if not isinstance(result, dict) or result.get("analyzerId") != INVOICE_ANALYZER_ID:
        return
    path = OUTPUT_DIR / "Current Custom" / f"{file_path.parent.name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    logging.getLogger(__name__).info("Custom invoice response saved: %s", path)


def main() -> int:
    handler = logging.StreamHandler()
    handler.setFormatter(StageFormatter(
        color=sys.stderr.isatty() and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"
    ))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    logging.getLogger("app.clients").setLevel(logging.WARNING)
    logging.getLogger("app.extraction").setLevel(logging.WARNING)
    logger = logging.getLogger(__name__)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save-invoice-response", action="store_true",
                        help="Also save the full custom invoice polling response under output/raw")
    parser.add_argument("cases", nargs="*")
    args = parser.parse_args()
    def on_invoice_response(file_path: Path, body: dict) -> None:
        save_current_custom_response(file_path, body)
        if args.save_invoice_response:
            save_invoice_response(file_path, body)

    cu_client = ContentUnderstandingClient(
        on_invoice_response=on_invoice_response,
        invoice_analyzer_id=INVOICE_ANALYZER_ID,
    )
    requested = args.cases
    case_dirs = (
        [SAMPLES_DIR / name for name in requested]
        if requested
        else sorted(p for p in SAMPLES_DIR.iterdir() if p.is_dir())
    )

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    failed = False

    for case_dir in case_dirs:
        if not case_dir.is_dir():
            message = f"Unknown case: {case_dir.name}"
            logger.error("%s", message)
            failed = True
            continue

        try:
            result = run_case(case_dir, cu_client=cu_client)
            out_file = OUTPUT_DIR / f"{case_dir.name}.json"
            out_file.write_text(json.dumps(result, indent=2, default=str) + "\n", encoding="utf-8")
        except Exception as exc:  # noqa: BLE001 - surfaced to the operator, not swallowed
            logger.error("Case failed: case=%s error_type=%s error=%s", case_dir.name, type(exc).__name__, exc)
            failed = True
            continue

        decision = result["decision"]
        stage = {"ready_for_approval": "success", "needs_review": "review", "reject": "reject"}.get(decision)
        logger.info("Decision: %s", decision, extra={"stage": stage})
        logger.info("Result saved: %s", out_file, extra={"stage": "success"})
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
