"""Run the four extraction pipelines against the generated synthetic cases
and print/save the typed JSON output for manual review.

Requires a real Content Understanding resource — set CU_ENDPOINT/CU_API_KEY
in a `.env` file first (see .env.example). This makes live Azure calls.

Usage:
    python scripts/data_extraction.py [case_name ...]

With no arguments, runs every case under data/samples/.
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.clients.content_understanding_client import ContentUnderstandingClient  # noqa: E402
from app.extraction.goods_receipt import extract_goods_receipt  # noqa: E402
from app.extraction.image_extractor import extract_standalone_image  # noqa: E402
from app.extraction.invoice import extract_invoice  # noqa: E402
from app.extraction.purchase_order import extract_purchase_order  # noqa: E402

SAMPLES_DIR = ROOT / "data" / "samples"
OUTPUT_DIR = ROOT / "data" / "extraction_results"

# Maps each known sample file name to its extraction pipeline.
FILE_HANDLERS = {
    "invoice.pdf": extract_invoice,
    "invoice_noisy.jpg": lambda path, client: extract_standalone_image(
        path, hint_document_type="invoice", client=client
    ),
    "purchase_order.pdf": extract_purchase_order,
    "goods_receipt.pdf": extract_goods_receipt,
    "delivery_photo.jpg": lambda path, client: extract_standalone_image(
        path, hint_document_type=None, client=client
    ),
}


def run_case(case_dir: Path, client: ContentUnderstandingClient) -> None:
    print(f"\n=== {case_dir.name} ===")
    out_dir = OUTPUT_DIR / case_dir.name
    out_dir.mkdir(parents=True, exist_ok=True)

    for file_path in sorted(case_dir.iterdir()):
        handler = FILE_HANDLERS.get(file_path.name)
        if handler is None:
            print(f"  (skip) no handler registered for {file_path.name}")
            continue

        print(f"  extracting {file_path.name} ...")
        try:
            result = handler(file_path, client=client)
        except Exception as exc:  # noqa: BLE001 - surfaced to the operator, not swallowed
            print(f"    FAILED: {exc}")
            continue

        out_file = out_dir / f"{file_path.stem}.json"
        out_file.write_text(json.dumps(result, indent=2, default=str))
        print(f"    typed fields: {json.dumps(result['typed'], default=str)[:300]}")
        print(f"    full result saved to {out_file.relative_to(ROOT)}")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    client = ContentUnderstandingClient()
    requested = sys.argv[1:]
    case_dirs = (
        [SAMPLES_DIR / name for name in requested]
        if requested
        else sorted(p for p in SAMPLES_DIR.iterdir() if p.is_dir())
    )
    for case_dir in case_dirs:
        if not case_dir.exists():
            print(f"Unknown case: {case_dir}")
            continue
        run_case(case_dir, client)


if __name__ == "__main__":
    main()

