"""Invoice extraction pipeline.

The analyzer id and field list come from app/extraction/schema/field_schemas.json
(see the "invoice" entry); the live invoice analyzer is defined in
app/extraction/schema/invoice_full_candidate.json.

Maps the configured invoice analyzer's field schema into this project's typed invoice
JSON (supplier, IDs, dates, currency, line items, tax, totals) while keeping
the full normalized evidence trail for every field — see
docs/architecture.md Stage 4 (Normalization & evidence model).
"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

from app.clients.content_understanding_client import ContentUnderstandingClient
from app.extraction.common import UNAVAILABLE, extract_profile_fields, get_field_value, map_line_items, normalize_result
from app.extraction.field_schemas import get_document_schema, get_extraction_profile, get_line_item_schema

SCHEMA = get_document_schema("invoice")
ANALYZER_ID = SCHEMA["analyzer_id"]
ANALYZER_DISPLAY_NAME = "CustomInvoiceAnalyser"
LINE_ITEM_SCHEMA = get_line_item_schema(SCHEMA["line_items_schema"])
PROFILE = get_extraction_profile("invoice", SCHEMA, LINE_ITEM_SCHEMA)


def _gst_components(fields: dict[str, Any]) -> dict[str, float] | None:
    details = get_field_value(fields, "TaxDetails")
    currency = get_field_value(fields, "TotalAmount", "CurrencyCode")
    if not isinstance(details, list) or len(details) != 2 or currency != "INR":
        return None
    components = {}
    for row in details:
        name = get_field_value(row, "Description")
        amount = get_field_value(row, "Amount", "Amount")
        if not isinstance(name, str) or type(amount) not in (float, int) or amount < 0:
            return None
        if get_field_value(row, "Amount", "CurrencyCode") != currency:
            return None
        components[name.strip().upper()] = amount
    return components if components.keys() == {"CGST", "SGST"} else None


def extract_invoice(
    file_path: Path, client: ContentUnderstandingClient | None = None
) -> dict[str, Any]:
    client = client or ContentUnderstandingClient()
    result = client.analyze_file(ANALYZER_ID, file_path)
    normalized_contents = normalize_result(result, source_file=file_path)

    # The invoice analyzer analyzes one input at a time, so one content item is expected.
    content = normalized_contents[0] if normalized_contents else {"markdown": "", "fields": {}}
    fields = content["fields"]

    field_paths = {key: SCHEMA["fields"][key] for key in PROFILE["fields"]}
    line_item_paths = {key: LINE_ITEM_SCHEMA[key] for key in PROFILE["line_item_fields"]}
    raw_line_items = get_field_value(fields, SCHEMA["line_items_field"]) or []

    typed = {"document_type": "invoice"}
    for output_key, path in field_paths.items():
        typed[output_key] = get_field_value(fields, *path)
    typed["line_items"] = map_line_items(raw_line_items, line_item_paths)

    extracted = {
        "fields": extract_profile_fields(fields, field_paths),
        "line_items": [extract_profile_fields(item, line_item_paths) for item in raw_line_items],
    }
    if "total_tax" in typed and typed["total_tax"] is None:
        components = _gst_components(fields)
        if components:
            typed["total_tax"] = float(sum(Decimal(str(amount)) for amount in components.values()))
            extracted["fields"]["total_tax"].update(
                value=typed["total_tax"], confidence=UNAVAILABLE, derived_from=components,
            )

    return {
        "document_type": "invoice",
        "analyzer_id": result.get("analyzerId", ANALYZER_ID),
        "analyzer_version": result.get("apiVersion"),
        "markdown": content["markdown"],
        "fields": fields,
        "typed": typed,
        "extracted": extracted,
        "contents": normalized_contents,
        "raw_result": result,
    }
