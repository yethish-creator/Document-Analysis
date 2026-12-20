"""Deterministic reconciliation checks across invoice / purchase order /
goods-receipt extraction results.

Per docs/architecture.md Stage 5/6: these checks are the sole authority for
`ready_for_approval` — nothing upstream of them (extraction, vision model)
can approve a case on its own. Every check cites the evidence it compared,
and distinguishes "failed" (a real discrepancy) from "unavailable"
(evidence couldn't be compared at all, e.g. a document is missing) —
missing/unavailable evidence routes to needs_review, never to reject.

Status values:
- "passed": the check's comparison succeeded with no discrepancy.
- "failed": the comparison found a mismatch requiring human review.
- "unavailable": the comparison could not be made (missing document/field).
"""
from __future__ import annotations

import re
from typing import Any

from app.extraction.common import get_field_confidence, get_field_with_evidence
from app.reconciliation.confidence import (
    CRITICAL_FIELDS, DEFAULT_THRESHOLD, OCR_THRESHOLD, low_ocr_score, normalize_name as _normalize_name,
    normalize_text as _normalize_text, valid_score,
)

PASSED = "passed"
FAILED = "failed"
UNAVAILABLE = "unavailable"

TOTALS_TOLERANCE = 0.01


def _evidence_item(source_file: str, field: str, value: Any, evidence: dict | None) -> dict[str, Any]:
    evidence = evidence or {}
    return {
        "source_file": source_file,
        "field": field,
        "value": value,
        "analyzer_id": evidence.get("analyzer_id"),
        "analyzer_version": evidence.get("analyzer_version"),
        "region": evidence.get("region"),
    }


def _line_item_evidence(source_file: str, item: dict[str, Any], field_name: str) -> dict[str, Any]:
    record = (item.get("evidence") or {}).get(field_name) or {}
    if field_name == "UnitPrice":
        record = (record.get("normalized_value") or {}).get("Amount") or record
    return _evidence_item(source_file, f"LineItems[{item.get('description')}].{field_name}", item.get(_snake(field_name)), record.get("source"))


def _snake(camel_field_name: str) -> str:
    # Maps the CU field name (e.g. "Quantity") back to our mapped line-item
    # dict key (e.g. "quantity") for the handful of fields checks use.
    return {
        "Quantity": "quantity",
        "UnitPrice": "unit_price",
        "Description": "description",
    }.get(camel_field_name, camel_field_name.lower())


def check_supplier_match(invoice_result: dict, po_result: dict | None) -> dict[str, Any]:
    check_name = "supplier_match"
    if po_result is None:
        return {
            "check": check_name,
            "status": UNAVAILABLE,
            "justification": "No purchase order was supplied for this case; supplier cannot be cross-checked.",
            "evidence": [],
        }

    invoice_value, invoice_evidence = get_field_with_evidence(invoice_result["fields"], "VendorName")
    po_value, po_evidence = get_field_with_evidence(po_result["fields"], "VendorName")
    evidence = [
        _evidence_item("invoice", "VendorName", invoice_value, invoice_evidence),
        _evidence_item("purchase_order", "VendorName", po_value, po_evidence),
    ]

    if not _normalize_name(invoice_value) or not _normalize_name(po_value):
        return {
            "check": check_name,
            "status": UNAVAILABLE,
            "justification": "Supplier name could not be extracted from the invoice and/or purchase order.",
            "evidence": evidence,
        }

    if _normalize_name(invoice_value) == _normalize_name(po_value):
        return {
            "check": check_name,
            "status": PASSED,
            "justification": f"Supplier '{invoice_value}' matches between invoice and purchase order.",
            "evidence": evidence,
        }

    return {
        "check": check_name,
        "status": FAILED,
        "justification": f"Supplier differs: invoice shows '{invoice_value}', purchase order shows '{po_value}'.",
        "evidence": evidence,
    }


def check_po_reference_match(invoice_result: dict, po_result: dict | None) -> dict[str, Any]:
    check_name = "po_reference_match"
    if po_result is None:
        return {
            "check": check_name,
            "status": UNAVAILABLE,
            "justification": "No purchase order was supplied for this case; PO reference cannot be cross-checked.",
            "evidence": [],
        }

    invoice_value, invoice_evidence = get_field_with_evidence(invoice_result["fields"], "PONumber")
    po_value, po_evidence = get_field_with_evidence(po_result["fields"], "PONumber")
    evidence = [
        _evidence_item("invoice", "PONumber", invoice_value, invoice_evidence),
        _evidence_item("purchase_order", "PONumber", po_value, po_evidence),
    ]

    if not _normalize_text(invoice_value) or not _normalize_text(po_value):
        return {
            "check": check_name,
            "status": UNAVAILABLE,
            "justification": "PO reference could not be extracted from the invoice and/or purchase order.",
            "evidence": evidence,
        }

    if _normalize_text(invoice_value) == _normalize_text(po_value):
        return {
            "check": check_name,
            "status": PASSED,
            "justification": f"Invoice PO reference '{invoice_value}' matches the purchase order number.",
            "evidence": evidence,
        }

    return {
        "check": check_name,
        "status": FAILED,
        "justification": f"Invoice references PO '{invoice_value}', but the supplied purchase order is '{po_value}'.",
        "evidence": evidence,
    }


def description_keys(item: dict) -> set[str]:
    source = (item.get("evidence") or {}).get("Description", {}).get("source", {})
    names = set()
    for text in (item.get("description"), source.get("cell_text")):
        key = _normalize_text(text)
        if key:
            names.add(re.sub(r"\s*[-\u2010-\u2014]\s*", " - ", key).strip())
    return names


def normalized_unit(value: Any) -> str | None:
    unit = _normalize_text(value)
    return {
        "box": "boxes", "carton": "cartons", "pack": "packs",
        "piece": "pcs", "pieces": "pcs", "pc": "pcs", "unit": "pcs", "units": "pcs",
    }.get(unit, unit)


def check_header_agreement(documents: dict[str, Any]) -> dict[str, Any]:
    """Include supplemental receipt references and monetary conflicts when available."""
    conflicts = [
        {"source_file": name, "field": key, "value": entry["value"], "conflicts_with": entry["conflicting_with"]}
        for name, document in documents.items() if document
        for key, entry in document["fields"].items() if entry.get("conflicting_with")
    ]
    return {
        "check": "header_agreement",
        "status": FAILED if conflicts else PASSED,
        "justification": (
            "Conflicting document fields: " + ", ".join(
                f"{c['source_file']}.{c['field']}={c['value']}" for c in conflicts
            )
            if conflicts else "No conflicts among comparable document headers."
        ),
        "evidence": conflicts,
    }


def _compatible_extension(left: str, right: str) -> bool:
    short, long = sorted((left, right), key=len)
    if not long.startswith(short + " ") or not any(char.isdigit() for char in short):
        return False
    words = {word for word in short.split() if word.isalpha()}
    suffix = set(long[len(short):].split())
    # Only repeated product words and packaging prose may follow the shared specification.
    return len(words) >= 2 and suffix <= words | {
        "standard", "office", "carton", "cartons", "box", "boxes", "pack", "packs", "packaging",
    }


def match_items(items: list[dict], other: dict | None) -> list[dict | None]:
    """Prefer exact descriptions; allow only unambiguous, specification-preserving extensions."""
    candidates = (other["typed"].get("line_items") or []) if other else []
    keys = [description_keys(candidate) for candidate in candidates]
    codes = [_normalize_text(candidate.get("product_code")) for candidate in candidates]
    matches = []
    used = set()
    repeated = set()
    for item in items:
        names = description_keys(item)
        code = _normalize_text(item.get("product_code"))
        indices = [i for i, candidate in enumerate(keys) if names & candidate]
        if not indices and names:
            indices = [
                i for i, candidate in enumerate(keys)
                if candidate and not (code and codes[i] and code != codes[i])
                and _compatible_extension(max(names, key=len), max(candidate, key=len))
            ]
        if code:
            same_code = [i for i in indices if codes[i] == code]
            if same_code:
                indices = same_code
        repeated.update(used.intersection(indices))
        used.update(indices)
        matches.append(indices[0] if len(indices) == 1 else None)
    return [candidates[i] if i is not None and i not in repeated else None for i in matches]


def check_unit_price_match(invoice_result: dict, po_result: dict | None) -> dict[str, Any]:
    check_name = "unit_price_match"
    if po_result is None:
        return {
            "check": check_name,
            "status": UNAVAILABLE,
            "justification": "No purchase order was supplied for this case; unit prices cannot be cross-checked.",
            "evidence": [],
        }

    invoice_items = invoice_result["typed"].get("line_items") or []

    evidence: list[dict[str, Any]] = []
    mismatches: list[str] = []
    unmatched: list[str] = [] if invoice_items else ["<no invoice lines>"]

    for item, po_item in zip(invoice_items, match_items(invoice_items, po_result)):
        evidence.append(_line_item_evidence("invoice", item, "UnitPrice"))
        if po_item is None:
            unmatched.append(item.get("description") or "<unknown item>")
            continue
        evidence.append(_line_item_evidence("purchase_order", po_item, "UnitPrice"))
        if item.get("unit_price") is None or po_item.get("unit_price") is None:
            unmatched.append(item.get("description") or "<unknown item>")
        elif abs(item["unit_price"] - po_item["unit_price"]) > TOTALS_TOLERANCE:
            mismatches.append(
                f"'{item.get('description')}': invoice unit price {item['unit_price']} vs. PO {po_item['unit_price']}"
            )

    if mismatches:
        return {
            "check": check_name,
            "status": FAILED,
            "justification": "Unit price mismatch(es): " + "; ".join(mismatches),
            "evidence": evidence,
        }
    if unmatched:
        return {
            "check": check_name,
            "status": UNAVAILABLE,
            "justification": "Could not match line item(s) to the purchase order to compare unit price: "
            + ", ".join(unmatched),
            "evidence": evidence,
        }
    return {
        "check": check_name,
        "status": PASSED,
        "justification": "All matched line-item unit prices agree between invoice and purchase order.",
        "evidence": evidence,
    }


def check_quantity_match(invoice_result: dict, po_result: dict | None, gr_result: dict | None) -> dict[str, Any]:
    """Cross-checks invoiced quantity against ordered quantity (PO) and
    received quantity (goods receipt) per line item — the core check behind
    the "partial delivery" scenario (docs/requirements.md §5)."""
    check_name = "quantity_match"
    invoice_items = invoice_result["typed"].get("line_items") or []

    evidence: list[dict[str, Any]] = []
    mismatches: list[str] = []
    unmatched: list[str] = [] if invoice_items else ["<no invoice lines>"]

    for item, po_item, gr_item in zip(
        invoice_items, match_items(invoice_items, po_result), match_items(invoice_items, gr_result)
    ):
        desc = item.get("description")
        invoiced_qty = item.get("quantity")
        evidence.append(_line_item_evidence("invoice", item, "Quantity"))

        if po_item is None or gr_item is None or invoiced_qty is None:
            unmatched.append(desc or "<unknown item>")
            continue

        ordered_qty = po_item.get("quantity")
        received_qty = gr_item.get("received_quantity")
        units = {normalized_unit(unit) for unit in (
            item.get("quantity_unit"), po_item.get("quantity_unit"), gr_item.get("unit")
        ) if unit}
        if len(units) > 1:
            mismatches.append(f"'{desc}': documents use different quantity units: {sorted(units)}")
        if item.get("product_code") and po_item.get("product_code") and (
            _normalize_text(item["product_code"]) != _normalize_text(po_item["product_code"])
        ):
            mismatches.append(f"'{desc}': product codes differ between invoice and PO")
        evidence.append(_line_item_evidence("purchase_order", po_item, "Quantity"))
        evidence.append(
            {
                "source_file": "goods_receipt",
                "field": f"LineItems[{desc}].received_quantity",
                "value": received_qty,
                "analyzer_id": (gr_item.get("evidence") or {}).get("analyzer_id"),
                "analyzer_version": None,
                "region": None,
            }
        )

        if ordered_qty is None or received_qty is None:
            unmatched.append(desc or "<unknown item>")
            continue

        if invoiced_qty != ordered_qty:
            mismatches.append(f"'{desc}': invoiced quantity {invoiced_qty} does not match ordered quantity {ordered_qty}")
        if invoiced_qty != received_qty:
            difference = "exceeds" if invoiced_qty > received_qty else "is below"
            mismatches.append(
                f"'{desc}': invoiced quantity {invoiced_qty} {difference} received quantity {received_qty}"
            )

    if mismatches:
        return {
            "check": check_name,
            "status": FAILED,
            "justification": "; ".join(mismatches),
            "evidence": evidence,
        }
    if unmatched:
        return {
            "check": check_name,
            "status": UNAVAILABLE,
            "justification": "Could not match line item(s) across invoice/PO/goods-receipt to compare quantities: "
            + ", ".join(unmatched),
            "evidence": evidence,
        }
    return {
        "check": check_name,
        "status": PASSED,
        "justification": "Invoiced quantities match ordered and received quantities for all line items.",
        "evidence": evidence,
    }


def check_totals_recompute(invoice_result: dict) -> dict[str, Any]:
    """Deterministic Python arithmetic — never LLM judgment — per
    docs/requirements.md §3.4 ('Reconcile totals deterministically')."""
    check_name = "totals_recompute"
    typed = invoice_result["typed"]
    line_items = typed.get("line_items") or []

    computed_subtotal = 0.0
    has_all_components = bool(line_items)
    problems = []
    for index, item in enumerate(line_items, start=1):
        qty, price = item.get("quantity"), item.get("unit_price")
        if qty is None or price is None:
            has_all_components = False
            continue
        computed_subtotal += qty * price
        stated = item.get("total_amount")
        tax_amount = item.get("tax_amount") or 0
        if stated is not None and min(abs(qty * price - stated), abs(qty * price + tax_amount - stated)) > TOTALS_TOLERANCE:
            problems.append(f"line {index}: quantity x price = {qty * price:.2f}, printed amount = {stated}")

    subtotal = typed.get("subtotal")
    tax = typed.get("total_tax")
    grand_total = typed.get("grand_total")
    components = invoice_result.get("extracted", {}).get("fields", {}).get("total_tax", {}).get("derived_from")

    evidence = [
        {"source_file": "invoice", "field": "line_items(quantity*unit_price)", "value": round(computed_subtotal, 2)},
        {"source_file": "invoice", "field": "SubtotalAmount.Amount", "value": subtotal},
        {"source_file": "invoice", "field": "TaxDetails" if components else "TotalTaxAmount.Amount",
         "value": components or tax},
        {"source_file": "invoice", "field": "TotalAmount.Amount", "value": grand_total},
    ]

    if not has_all_components or subtotal is None or tax is None or grand_total is None:
        return {
            "check": check_name,
            "status": UNAVAILABLE,
            "justification": "One or more amount fields required to recompute totals were not extracted.",
            "evidence": evidence,
        }

    subtotal_ok = abs(computed_subtotal - subtotal) <= TOTALS_TOLERANCE
    total_ok = abs((subtotal + tax) - grand_total) <= TOTALS_TOLERANCE

    if subtotal_ok and total_ok and not problems:
        return {
            "check": check_name,
            "status": PASSED,
            "justification": "Line items sum to the stated subtotal, and subtotal + tax equals the stated grand total.",
            "evidence": evidence,
        }

    if not subtotal_ok:
        problems.append(f"line items sum to {computed_subtotal:.2f} but the stated subtotal is {subtotal}")
    if not total_ok:
        problems.append(f"subtotal + tax = {subtotal + tax:.2f} but the stated grand total is {grand_total}")
    return {
        "check": check_name,
        "status": FAILED,
        "justification": "Arithmetic does not reconcile: " + "; ".join(problems),
        "evidence": evidence,
    }


def check_extraction_confidence(
    invoice_result: dict, po_result: dict | None = None, *, threshold: float = DEFAULT_THRESHOLD,
    documents: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assess critical fields for final approval, independently of the vision gate."""
    check_name = "extraction_confidence"
    sources = {"invoice": invoice_result, "purchase_order": po_result}

    evidence: list[dict[str, Any]] = []
    low_confidence: list[str] = []
    low_ocr: list[str] = []
    corroborated: list[str] = []
    missing: list[str] = []
    invalid = [
        f"{doc}.{key}" for doc, document in (documents or {}).items() if document
        for key, field in document["fields"].items() if field.get("format_valid") is False
    ]

    for label, path in CRITICAL_FIELDS.items():
        source_name, key = label.split(".")
        result = sources[source_name]
        if result is None:
            continue
        value, source = get_field_with_evidence(result["fields"], *path)
        confidence = get_field_confidence(result["fields"], *path)
        entry = ((documents or {}).get(source_name) or {}).get("fields", {}).get(key)
        ocr = (entry["ocr_word_confidence_min"] if entry and "ocr_word_confidence_min" in entry
               else get_field_confidence(result["fields"], *path, ocr=True))
        supported = entry and entry.get("eligible_for_corroborated_threshold")
        item = _evidence_item(source_name, ".".join(path), value, source)
        item.update(confidence=confidence, threshold=threshold, ocr_word_confidence_min=ocr, ocr_threshold=OCR_THRESHOLD)
        evidence.append(item)
        verdict = "passed"
        if value is None or (isinstance(value, str) and not value.strip()) or not valid_score(confidence):
            missing.append(label)
            verdict = "needs_review"
        elif confidence < threshold and supported:
            verdict = "passed_by_corroboration"
            corroborated.append(label)
            item["matched_with"] = entry["matched_with"]
        elif confidence < threshold:
            low_confidence.append(f"{label} ({confidence:g} < {threshold:g})")
            verdict = "needs_review"
        if low_ocr_score(ocr):
            low_ocr.append(f"{label} ({ocr:g} < {OCR_THRESHOLD:g})")
            verdict = "needs_review"
        if entry is not None:
            entry["threshold"] = threshold
            entry["verdict"] = "needs_review" if label in invalid else verdict
            item["verdict"] = entry["verdict"]

    reasons = []
    if low_confidence:
        reasons.append("Field confidence below review threshold: " + ", ".join(low_confidence))
    if low_ocr:
        reasons.append("OCR word confidence below review threshold: " + ", ".join(low_ocr))
    if missing:
        reasons.append("Confidence unavailable or field missing for: " + ", ".join(missing))
    if invalid:
        reasons.append("Invalid field format: " + ", ".join(invalid))
    if reasons:
        return {
            "check": check_name,
            "status": FAILED if low_confidence or low_ocr else UNAVAILABLE,
            "justification": "; ".join(reasons),
            "evidence": evidence,
        }
    return {
        "check": check_name,
        "status": PASSED,
        "justification": (
            "Below-threshold fields independently corroborated: " + ", ".join(corroborated)
            if corroborated else "All critical fields meet their applicable confidence thresholds."
        ),
        "evidence": evidence,
    }
