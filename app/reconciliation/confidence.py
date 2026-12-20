"""Cross-document support for critical fields, separate from service confidence."""
from __future__ import annotations

import re
from datetime import date
from math import isfinite
from typing import Any

DEFAULT_THRESHOLD = 0.60
OCR_THRESHOLD = 0.70
CRITICAL_FIELDS = {
    "invoice.invoice_id": ("InvoiceId",),
    "invoice.vendor_name": ("VendorName",),
    "invoice.grand_total": ("TotalAmount", "Amount"),
    "purchase_order.po_number": ("PONumber",),
    "purchase_order.vendor_name": ("VendorName",),
}
COMPARISONS = (
    {"invoice": "vendor_name", "purchase_order": "vendor_name", "goods_receipt": "supplier"},
    {"invoice": "po_reference", "purchase_order": "po_number", "goods_receipt": "po_reference"},
    {"invoice": "invoice_id", "goods_receipt": "invoice_reference"},
    {"invoice": "grand_total", "purchase_order": "grand_total"},
)


def valid_score(score: Any) -> bool:
    return type(score) in (int, float) and 0 <= score <= 1


def low_ocr_score(score: Any) -> bool:
    return valid_score(score) and score < OCR_THRESHOLD


def normalize_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    return " ".join(value.split()).lower() or None


def normalize_name(value: Any) -> str | None:
    """Like normalize_text, but also ignores punctuation, so company names such
    as 'Pvt. Ltd.' and 'Pvt Ltd' compare equal. Use for supplier names only;
    identifiers such as PO numbers must keep their punctuation."""
    if not isinstance(value, str):
        return None
    return " ".join(re.findall(r"[^\W_]+", value.lower())) or None


def _valid_format(key: str, value: Any) -> bool | None:
    if value is None:
        return None
    if key in {"invoice_id", "po_number", "po_reference", "invoice_reference"}:
        return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", value))
    if key in {"invoice_date", "due_date", "po_date"}:
        try:
            return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
        except ValueError:
            return False
    if key == "currency":
        return isinstance(value, str) and bool(re.fullmatch("[A-Z]{3}", value))
    if key == "grand_total":
        return type(value) in (int, float) and isfinite(value)
    if key in {"supplier", "vendor_name"}:
        return bool(normalize_text(value))
    return None


def annotate_fields(documents: dict[str, Any]) -> None:
    """Annotate a fresh case output. A weak match cannot vouch for another weak match."""
    for document in documents.values():
        if not document:
            continue
        for key, entry in document["fields"].items():
            valid = _valid_format(key, entry["value"])
            if valid is not None:
                entry["format_valid"] = valid

    for group in COMPARISONS:
        entries = {}
        values = {}
        for doc, key in group.items():
            fields = (documents.get(doc) or {}).get("fields", {})
            if key not in fields:
                continue
            entries[doc] = fields[key]
            value = fields[key]["value"]
            if key == "grand_total":
                currency = normalize_text(fields.get("currency", {}).get("value"))
                if currency and fields["currency"].get("format_valid") and type(value) in (int, float):
                    values[doc] = (currency, value)
            elif text := (normalize_name if key in {"vendor_name", "supplier"} else normalize_text)(value):
                values[doc] = text

        for doc, entry in entries.items():
            peers = [other for other in values if other != doc] if doc in values else []
            matches = [other for other in peers if values[doc] == values[other]]
            conflicts = [other for other in peers if other not in matches]
            strong = any(
                entries[other].get("format_valid") and valid_score(entries[other]["confidence"])
                and entries[other]["confidence"] >= DEFAULT_THRESHOLD
                for other in matches
            )
            entry.update(
                matched_with=matches,
                conflicting_with=conflicts,
                validation_status="conflict" if conflicts else "corroborated" if matches else "unavailable",
                eligible_for_corroborated_threshold=bool(
                    strong and not conflicts and entry.get("format_valid") and entry.get("source_grounded")
                    and valid_score(entry.get("ocr_word_confidence_min"))
                    and entry["ocr_word_confidence_min"] >= OCR_THRESHOLD
                ),
            )
