"""Purchase order extraction pipeline.

The analyzer id and field list come from app/extraction/schema/field_schemas.json
(see the "purchase_order" entry), not hardcoded here — that JSON file
mirrors the prebuilt-purchaseOrder schema published at
https://github.com/Azure/content-understanding-toolkit/blob/main/prebuilt-schema/2025-11-01/procurement/purchaseOrder.md

Same LineItems.* shape as the configured invoice analyzer, so both schemas reference the
shared "standard_procurement_line_item" entry in field_schemas.json.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from app.clients.content_understanding_client import ContentUnderstandingClient
from app.extraction.common import extract_profile_fields, get_field_value, map_line_items, normalize_result
from app.extraction.field_schemas import get_document_schema, get_extraction_profile, get_line_item_schema

SCHEMA = get_document_schema("purchase_order")
ANALYZER_ID = SCHEMA["analyzer_id"]
LINE_ITEM_SCHEMA = get_line_item_schema(SCHEMA["line_items_schema"])
PROFILE = get_extraction_profile("purchase_order", SCHEMA, LINE_ITEM_SCHEMA)


def extract_purchase_order(
    file_path: Path, client: ContentUnderstandingClient | None = None
) -> dict[str, Any]:
    client = client or ContentUnderstandingClient()
    result = client.analyze_file(ANALYZER_ID, file_path)
    normalized_contents = normalize_result(result, source_file=file_path)

    content = normalized_contents[0] if normalized_contents else {"markdown": "", "fields": {}}
    fields = content["fields"]

    field_paths = {key: SCHEMA["fields"][key] for key in PROFILE["fields"]}
    line_item_paths = {key: LINE_ITEM_SCHEMA[key] for key in PROFILE["line_item_fields"]}
    raw_line_items = get_field_value(fields, SCHEMA["line_items_field"]) or []

    typed = {"document_type": "purchase_order"}
    for output_key, path in field_paths.items():
        typed[output_key] = get_field_value(fields, *path)
    typed["line_items"] = map_line_items(raw_line_items, line_item_paths)

    extracted = {
        "fields": extract_profile_fields(fields, field_paths),
        "line_items": [extract_profile_fields(item, line_item_paths) for item in raw_line_items],
    }

    return {
        "document_type": "purchase_order",
        "analyzer_id": result.get("analyzerId", ANALYZER_ID),
        "analyzer_version": result.get("apiVersion"),
        "markdown": content["markdown"],
        "fields": fields,
        "typed": typed,
        "extracted": extracted,
        "contents": normalized_contents,
        "raw_result": result,
    }
