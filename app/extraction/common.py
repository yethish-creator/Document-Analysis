"""Shared helpers for mapping raw Content Understanding field output into the
normalized evidence-record schema described in docs/architecture.md Stage 4
(Normalization & evidence model).

Every extracted field is represented as a record that keeps:
- the raw substring from the source content (sliced from `markdown` using the
  field's span offset/length, when available) and the service-normalized
  value, as two distinct values — never just one;
- the source region (grounding polygon) and analyzer id/version, so every
  claim is traceable;
- three *separate* confidence concepts (field_confidence from the service,
  ocr_word_confidence derived from words covering the field spans, and
  correctness, which is never set from the
  model and defaults to "unverified" until a deterministic check runs).
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

UNAVAILABLE = "unavailable"
logger = logging.getLogger(__name__)
# Source text of a number: optional currency code or symbol, then western (1,234,567) or Indian (12,34,567) grouping.
_NUMBER_TEXT = re.compile(
    r"(?:[A-Za-z]{3}\s*|[$€£₹]\s*)?(?P<number>-?(?:\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})+,\d{3}|\d+)(?:\.\d+)?)"
)


def _value_key_for_type(field_type: str) -> str:
    return "value" + field_type[0].upper() + field_type[1:]


def _span_bounds(span: Any, text: str) -> tuple[int, int] | None:
    if isinstance(span, dict):
        start, length = span.get("offset"), span.get("length")
        if type(start) is int and type(length) is int and start >= 0 and length > 0 and start + length <= len(text):
            return start, start + length
    return None


def _word_scores(content: dict[str, Any], text: str) -> dict[int, float]:
    scores = {}
    for page in content.get("pages", []):
        for word in page.get("words", []):
            bounds = _span_bounds(word.get("span"), text)
            score = word.get("confidence")
            if bounds and type(score) in (int, float) and 0 <= score <= 1:
                for index in range(*bounds):
                    scores[index] = min(score, scores.get(index, score))
    return scores


def _span_evidence(field: dict[str, Any], text: str, scores: dict[int, float]) -> tuple[str | None, float | str]:
    parts = []
    minimum = 1.0
    covered = True
    for span in field.get("spans") or []:
        bounds = _span_bounds(span, text)
        if not bounds:
            return None, UNAVAILABLE
        start, end = bounds
        part = text[start:end].strip()
        if not part:
            return None, UNAVAILABLE
        parts.append(part)
        for index in range(start, end):
            if not text[index].isspace():
                if index not in scores:
                    covered = False
                else:
                    minimum = min(minimum, scores[index])
    return " ".join(parts) or None, minimum if parts and covered else UNAVAILABLE


def normalize_field(
    name: str,
    field_obj: dict[str, Any],
    *,
    analyzer_id: str,
    api_version: str,
    content_text: str | None = None,
    word_scores: dict[int, float] | None = None,
) -> dict[str, Any]:
    """Convert one Content Understanding field object into our evidence
    record. Recurses into object/array fields so nested structures (e.g.
    invoice LineItems) keep the same per-field evidence shape throughout.
    """
    field_type = field_obj.get("type", "unknown")
    confidence_value = field_obj.get("confidence", UNAVAILABLE)

    record: dict[str, Any] = {
        "field": name,
        "type": field_type,
        "source": {
            "analyzer_id": analyzer_id,
            "analyzer_version": api_version,
            "region": field_obj.get("source"),
            "spans": field_obj.get("spans"),
        },
        "confidence": {
            "field_confidence": confidence_value,
            "ocr_word_confidence": UNAVAILABLE,
            "correctness": "unverified",
        },
    }

    if field_type == "object":
        nested = field_obj.get("valueObject", {})
        record["normalized_value"] = {
            child_name: normalize_field(
                child_name,
                child_obj,
                analyzer_id=analyzer_id,
                api_version=api_version,
                content_text=content_text,
                word_scores=word_scores,
            )
            for child_name, child_obj in nested.items()
        }
        record["raw_value"] = None
        return record

    if field_type == "array":
        items = field_obj.get("valueArray", [])
        record["normalized_value"] = [
            {
                child_name: normalize_field(
                    child_name,
                    child_obj,
                    analyzer_id=analyzer_id,
                    api_version=api_version,
                    content_text=content_text,
                    word_scores=word_scores,
                )
                for child_name, child_obj in item.get("valueObject", {}).items()
            }
            for item in items
        ]
        record["raw_value"] = None
        return record

    value_key = _value_key_for_type(field_type)
    normalized_value = field_obj.get(value_key)
    raw_value, minimum = _span_evidence(field_obj, content_text or "", word_scores or {})
    record["confidence"]["ocr_word_confidence"] = minimum
    region = field_obj.get("source")
    grounded = bool(raw_value and isinstance(region, str) and re.fullmatch(
        r"D\([1-9]\d*(?:,\s*\d+(?:\.\d+)?){8}\)", region
    ))
    if grounded and field_type == "string":
        grounded = isinstance(normalized_value, str) and " ".join(raw_value.split()) == " ".join(normalized_value.split())
    if grounded and field_type == "number":
        amount = _NUMBER_TEXT.fullmatch(raw_value)
        grounded = bool(amount) and float(amount["number"].replace(",", "")) == normalized_value
    record["source"]["grounded"] = grounded and normalized_value is not None
    record["normalized_value"] = normalized_value
    record["raw_value"] = raw_value if raw_value is not None else normalized_value
    return record


def normalize_result(result: dict[str, Any], *, source_file: Path | None = None) -> list[dict[str, Any]]:
    """Normalize every content item (page/document segment) in a Content
    Understanding result into {path, markdown, fields} with evidence records.
    """
    analyzer_id = result.get("analyzerId", "unknown")
    api_version = result.get("apiVersion", "unknown")

    normalized_contents = []
    for content in result.get("contents", []):
        markdown = content.get("markdown", "")
        fields = content.get("fields", {}) or {}
        # Non-code-point offsets cannot safely index Python strings.
        span_text = markdown if result.get("stringEncoding", "codePoint") == "codePoint" else ""
        scores = _word_scores(content, span_text)
        if fields and span_text and not scores:
            logger.warning(
                "No word-level OCR confidence returned: file=%s analyzer=%s. OCR confidence will be "
                "'unavailable' for every field; enable config.returnDetails on the analyzer.",
                source_file.name if source_file is not None else "unknown", analyzer_id,
            )
        normalized_fields = {
            field_name: normalize_field(
                field_name,
                field_obj,
                analyzer_id=analyzer_id,
                api_version=api_version,
                content_text=span_text,
                word_scores=scores,
            )
            for field_name, field_obj in fields.items()
        }
        # Azure sometimes extracts only the first line of a multi-line description cell.
        cells = {
            cell["span"]["offset"]: cell
            for table in content.get("tables", []) for cell in table.get("cells", [])
            if cell.get("kind") == "content" and _span_bounds(cell.get("span"), span_text)
        }
        for item in get_field_value(normalized_fields, "LineItems") or []:
            description = item.get("Description") or {}
            spans = description.get("source", {}).get("spans") or []
            if len(spans) == 1 and description["source"].get("grounded"):
                cell = cells.get(spans[0]["offset"])
                value = description["normalized_value"]
                if cell and isinstance(value, str) and cell.get("content", "").startswith(value + " "):
                    description["source"]["cell_text"] = cell["content"]
        normalized_content = {
            "path": content.get("path"),
            "markdown": markdown,
            "fields": normalized_fields,
        }
        normalized_contents.append(normalized_content)
        logger.info(
            "Normalized content: file=%s analyzer=%s version=%s fields=%d",
            source_file.name if source_file is not None else "unknown",
            analyzer_id,
            api_version,
            len(normalized_fields),
        )
    return normalized_contents


def get_field_value(fields: dict[str, Any], *path: str) -> Any:
    """Convenience accessor: get_field_value(fields, "AmountDue", "Amount")
    walks nested object records and returns the leaf normalized_value, or
    None if any part of the path is missing."""
    current: Any = fields
    for key in path:
        if not isinstance(current, dict):
            return None
        record = current.get(key)
        if record is None:
            return None
        current = record.get("normalized_value")
    return current


def get_field_with_evidence(fields: dict[str, Any], *path: str) -> tuple[Any, dict[str, Any] | None]:
    """Like get_field_value, but also returns the leaf field's `source`
    evidence (analyzer id/version + grounding region) so callers that need
    to *cite* evidence (reconciliation checks, decision justifications) can
    do so without re-deriving it from the flattened `typed` dicts, which
    only carry values. Returns (value, None) if the path is missing."""
    current: Any = fields
    evidence: dict[str, Any] | None = None
    for key in path:
        if not isinstance(current, dict):
            return None, None
        record = current.get(key)
        if record is None:
            return None, None
        evidence = record.get("source")
        current = record.get("normalized_value")
    return current, evidence


def get_field_confidence(fields: dict[str, Any], *path: str, ocr: bool = False) -> Any:
    """Return the requested leaf score without substituting OCR for extraction confidence."""
    current: Any = fields
    record: dict[str, Any] | None = None
    for key in path:
        if not isinstance(current, dict):
            return UNAVAILABLE
        record = current.get(key)
        if record is None:
            return UNAVAILABLE
        current = record.get("normalized_value")
    key = "ocr_word_confidence" if ocr else "field_confidence"
    return record.get("confidence", {}).get(key, UNAVAILABLE) if record else UNAVAILABLE


def plain_value(value: Any) -> Any:
    """Strip nested evidence records (object/array fields) down to their plain values."""
    if isinstance(value, dict):
        return {
            key: plain_value(item.get("normalized_value")) if isinstance(item, dict) and "normalized_value" in item else plain_value(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [plain_value(item) for item in value]
    return value


def field_entry(value: Any, confidence: Any = UNAVAILABLE) -> dict[str, Any]:
    return {"value": plain_value(value), "confidence": confidence}


def extract_profile_fields(fields: dict[str, Any], field_paths: dict[str, list[str]]) -> dict[str, dict[str, Any]]:
    """Keep service confidence separate from OCR and grounding evidence."""
    entries = {}
    for key, path in field_paths.items():
        parent = get_field_value(fields, *path[:-1])
        record = parent.get(path[-1]) if isinstance(parent, dict) else None
        entry = field_entry(get_field_value(fields, *path), get_field_confidence(fields, *path))
        entry["source_grounded"] = bool(record and record["source"].get("grounded"))
        entry["ocr_word_confidence_min"] = (
            record["confidence"].get("ocr_word_confidence", UNAVAILABLE) if record else UNAVAILABLE
        )
        entries[key] = entry
    return entries


def map_line_items(line_items: list[dict[str, Any]], field_schema: dict[str, list[str]]) -> list[dict[str, Any]]:
    """Flatten a normalized LineItems array into plain line-item dicts,
    using a field-path schema (output key -> path into the item's fields)
    loaded from app/extraction/schema/field_schemas.json — see
    app.extraction.field_schemas.get_line_item_schema.

    Shared by the invoice and purchase-order pipelines, which both pass the
    "standard_procurement_line_item" schema since both analyzers use the
    identical LineItems.* shape (Description/ProductCode/Quantity/
    QuantityUnit/UnitPrice/TaxAmount/TotalAmount).
    """
    mapped = []
    for item in line_items:
        entry = {output_key: get_field_value(item, *path) for output_key, path in field_schema.items()}
        entry["evidence"] = item
        mapped.append(entry)
    return mapped

