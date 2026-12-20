"""Orchestrates the full per-case pipeline: extraction (Content
Understanding) for invoice/PO/goods-receipt files, visual observation
(Azure AI Foundry vision model) for a standalone evidentiary image, the
deterministic reconciliation checks, and the final decision.

A case folder (see data/samples/<case_name>/) is expected to contain some
subset of these recognized files:
- invoice.pdf OR invoice_noisy.jpg     -> configured invoice analyzer (via
                                           Content Understanding; images use the
                                           same document pipeline, per
                                           docs/architecture.md §3.1 —
                                           content-based routing, not
                                           handwriting-based)
- purchase_order.pdf                   -> prebuilt-purchaseOrder
- goods_receipt.pdf                    -> prebuilt-documentFields + table parsing
- delivery_photo.png/.jpg (or any   -> Foundry vision-capable model, called
  other standalone photo that is not    only after the three documents all
  itself the invoice)                   reconcile (visual observation only)
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

from app.clients.content_understanding_client import ContentUnderstandingClient
from app.clients.foundry_vision_client import FoundryVisionClient
from app.extraction.goods_receipt import extract_goods_receipt
from app.extraction.image_extractor import extract_standalone_image
from app.extraction.invoice import (
    ANALYZER_DISPLAY_NAME as INVOICE_ANALYZER_DISPLAY_NAME,
    ANALYZER_ID as INVOICE_ANALYZER_ID,
    extract_invoice,
)
from app.extraction.purchase_order import extract_purchase_order
from app.reconciliation.checks import (
    check_extraction_confidence,
    check_header_agreement,
    check_po_reference_match,
    check_quantity_match,
    check_supplier_match,
    check_totals_recompute,
    check_unit_price_match,
)
from app.reconciliation.confidence import annotate_fields
from app.reconciliation.decision_engine import decide
from app.vision.image_evidence import (
    check_images_evidence, delivery_expectations, delivery_questions, skipped_image_check,
)

logger = logging.getLogger(__name__)
INVOICE_IMAGE_FILE_NAMES = {"invoice_noisy.jpg", "invoice_photo.jpg"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}


def _log_checklist(name: str, questions: list[dict[str, str]], observation: dict, comparisons: dict) -> None:
    rows = observation.get("checks")
    labels = {"passed": "CHECKED", "failed": "FAIL", "needs_review": "NEEDS REVIEW", "unavailable": "UNAVAILABLE"}
    for question in questions:
        key = question["id"]
        matches = [row for row in rows if isinstance(row, dict) and row.get("id") == key] if isinstance(rows, list) else []
        status = matches[0].get("status") if len(matches) == 1 else None
        if key in ("supplier", "quantity", "package_capacity") and status in ("passed", "needs_review", "failed"):
            status = comparisons[key]
        label = labels.get(status, "INVALID") if isinstance(status, str) else "INVALID"
        if not matches:
            label = "MISSING"
        elif status in ("failed", "needs_review"):
            reason = "No reason provided by the model."
            for field in ("observed", "evidence"):
                value = matches[0].get(field)
                if isinstance(value, str) and value.strip():
                    reason = " ".join(value.split())
                    break
            label += f" | Reason: {reason}"
        logger.info("LLM checklist: %s | %s | %s", name, key, label, extra={"stage": "image"})


def _document_output(result: dict[str, Any] | None, source_file: str | None) -> dict[str, Any] | None:
    """Only the extraction-profile fields (value + confidence) are reported;
    the full analyzer output stays in memory for the reconciliation checks."""
    if result is None:
        return None
    return {
        "source_file": source_file,
        "document_type": result["document_type"],
        "analyzer_id": result["analyzer_id"],
        "analyzer_version": result["analyzer_version"],
        "fields": result["extracted"]["fields"],
        "line_items": result["extracted"]["line_items"],
    }


def run_case(
    case_dir: Path,
    cu_client: ContentUnderstandingClient | None = None,
    vision_client: FoundryVisionClient | None = None,
) -> dict[str, Any]:
    case_dir = Path(case_dir)
    case_id = case_dir.name
    started = time.monotonic()
    cu_client = cu_client or ContentUnderstandingClient()

    files = {p.name: p for p in case_dir.iterdir() if p.is_file()}
    logger.info("Data source loaded from dir: %s", case_dir.resolve())

    invoice_result = None
    invoice_name = None
    if "invoice.pdf" in files:
        invoice_name = "invoice.pdf"
        logger.info(
            "Invoice: extracting %s with %s (Azure analyzer ID: %s)",
            invoice_name, INVOICE_ANALYZER_DISPLAY_NAME, INVOICE_ANALYZER_ID,
            extra={"stage": "invoice"},
        )
        invoice_result = extract_invoice(files["invoice.pdf"], client=cu_client)
    else:
        for name in INVOICE_IMAGE_FILE_NAMES:
            if name in files:
                invoice_name = name
                logger.info(
                    "Invoice: extracting %s with %s (Azure analyzer ID: %s)",
                    name, INVOICE_ANALYZER_DISPLAY_NAME, INVOICE_ANALYZER_ID,
                    extra={"stage": "invoice"},
                )
                invoice_result = extract_standalone_image(
                    files[name], hint_document_type="invoice", client=cu_client
                )
                break

    if "purchase_order.pdf" in files:
        logger.info("Purchase order: extracting purchase_order.pdf", extra={"stage": "purchase_order"})
    po_result = (
        extract_purchase_order(files["purchase_order.pdf"], client=cu_client)
        if "purchase_order.pdf" in files
        else None
    )
    if "goods_receipt.pdf" in files:
        logger.info("Goods receipt: extracting goods_receipt.pdf", extra={"stage": "goods_receipt"})
    gr_result = (
        extract_goods_receipt(files["goods_receipt.pdf"], client=cu_client)
        if "goods_receipt.pdf" in files
        else None
    )

    documents = {
        "invoice": _document_output(invoice_result, invoice_name),
        "purchase_order": _document_output(po_result, "purchase_order.pdf"),
        "goods_receipt": _document_output(gr_result, "goods_receipt.pdf"),
    }
    logger.info(
        "Extraction completed: %d/3 documents extracted",
        sum(result is not None for result in documents.values()),
        extra={"stage": "success"},
    )

    standalone_image_names = [
        name
        for name in files
        if Path(name).suffix.lower() in IMAGE_SUFFIXES and name not in INVOICE_IMAGE_FILE_NAMES
    ]

    if invoice_result is None:
        logger.info("Case requires review: case=%s reason=missing_invoice", case_id)
        return {
            "case_id": case_id,
            "decision": "needs_review",
            "documents": documents,
            "checks": [],
            "evidence": [],
            "review_reasons": ["No invoice document was found in this case; nothing to reconcile."],
        }

    annotate_fields(documents)
    confidence_check = check_extraction_confidence(invoice_result, po_result, documents=documents)
    business_checks = [
        check_header_agreement(documents),
        check_supplier_match(invoice_result, po_result),
        check_po_reference_match(invoice_result, po_result),
        check_unit_price_match(invoice_result, po_result),
        check_quantity_match(invoice_result, po_result, gr_result),
        check_totals_recompute(invoice_result),
    ]
    logger.info(
        "Business checks: %d/%d passed; extraction confidence: %s",
        sum(check["status"] == "passed" for check in business_checks),
        len(business_checks), confidence_check["status"],
    )
    for check in [*business_checks, confidence_check]:
        passed = check["status"] == "passed"
        reason = "" if passed else " | Reason: " + " ".join(check["justification"].split())
        logger.info(
            "Document check: %s | %s%s", check["check"], check["status"].upper(), reason,
            extra={"stage": "success" if passed else "review"},
        )

    if all(c["status"] == "passed" for c in business_checks):
        observations = []
        expected = None
        if standalone_image_names:
            logger.info("Image analysis started: %d image(s)", len(standalone_image_names), extra={"stage": "image"})
            vision_client = vision_client or FoundryVisionClient()
            expected = delivery_expectations(invoice_result, po_result, gr_result)
            questions = delivery_questions(expected)
            instruction = json.dumps({"checklist": questions, "expected": expected})
            for name in standalone_image_names:
                observation = vision_client.analyze_image(files[name], instruction=instruction)
                observations.append((name, observation))
        image_check = check_images_evidence(invoice_result, observations, expected=expected)
        for (name, observation), evidence in zip(observations, image_check["evidence"]):
            _log_checklist(name, questions, observation, evidence["comparisons"])
    else:
        logger.info("Image analysis skipped: document checks did not all pass", extra={"stage": "image"})
        image_check = skipped_image_check(
            "Image comparison skipped: the invoice, purchase order and goods receipt did not all reconcile."
        )

    logger.info("Image check: %s", image_check["status"], extra={"stage": "image"})
    result = decide(case_id, [confidence_check, *business_checks, image_check])
    result["documents"] = documents
    logger.info(
        "Case completed: case=%s elapsed_seconds=%.2f",
        case_id, time.monotonic() - started,
    )
    return result
