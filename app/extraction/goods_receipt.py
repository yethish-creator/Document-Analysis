"""Goods receipt extraction pipeline.

No Content Understanding prebuilt analyzer targets warehouse goods-receipt
documents (`prebuilt-receipt` is for retail/dining sales receipts only — see
the validation notes in docs/architecture.md). This pipeline instead
combines:

- `prebuilt-documentFields` (utility analyzer; discovers key-value pairs
  with no predefined schema) for header-level fields, matched to our
  canonical goods-receipt schema via a synonym search over the discovered
  field names.
- Structured table cells or Markdown pipe tables from the same response
  for received/accepted/rejected quantity line items.

The analyzer id, header-field synonyms, and table column aliases all come
from app/extraction/schema/field_schemas.json (see the "goods_receipt" entry) —
not hardcoded here — since this is the least "prebuilt" of the four
pipelines and its field-matching heuristics are the most likely to need
tuning against real documents (see docs/implementation-plan.md risk notes).
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from app.clients.content_understanding_client import ContentUnderstandingClient
from app.extraction.common import UNAVAILABLE, field_entry, normalize_result
from app.extraction.field_schemas import get_document_schema, get_extraction_profile

SCHEMA = get_document_schema("goods_receipt")
ANALYZER_ID = SCHEMA["analyzer_id"]
PROFILE = get_extraction_profile("goods_receipt", SCHEMA)

_SEPARATOR_ROW = re.compile(r"^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?$")


def parse_markdown_tables(markdown: str) -> list[list[dict[str, str]]]:
    """Parse GitHub-flavored Markdown pipe tables into row dicts keyed by
    header cell text. Returns one list of row-dicts per table found."""
    tables: list[list[dict[str, str]]] = []
    lines = markdown.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("|") and i + 1 < len(lines) and _SEPARATOR_ROW.match(lines[i + 1].strip()):
            header = [cell.strip() for cell in line.strip("|").split("|")]
            row_index = i + 2
            rows: list[dict[str, str]] = []
            while row_index < len(lines) and lines[row_index].strip().startswith("|"):
                cells = [cell.strip() for cell in lines[row_index].strip().strip("|").split("|")]
                row = {header[idx]: cells[idx] for idx in range(min(len(header), len(cells)))}
                rows.append(row)
                row_index += 1
            tables.append(rows)
            i = row_index
        else:
            i += 1
    return tables


def _find_record_by_synonyms(fields: dict[str, Any], *synonyms: str) -> dict[str, Any] | None:
    normalized_synonyms = [syn.replace(" ", "").lower() for syn in synonyms]
    for key, record in fields.items():
        key_norm = "".join(ch for ch in key.lower() if ch.isalnum())
        if any(syn in key_norm for syn in normalized_synonyms):
            return record
    return None


def _header_record(fields: dict[str, Any], key: str) -> dict[str, Any] | None:
    synonyms = SCHEMA["header_field_synonyms"][key]
    if key not in {"supplier", "po_reference", "invoice_reference"}:
        return _find_record_by_synonyms(fields, *synonyms)

    # Exact aliases avoid mistaking e.g. SupplierInvoice or SupplierId for a supplier name.
    groups = [fields]
    nested_key = "SupplierInformation" if key == "supplier" else "DocumentCrossReferences"
    nested = fields.get(nested_key, {}).get("normalized_value")
    if isinstance(nested, dict):
        groups.append(nested)
    for group in groups:
        for name, record in group.items():
            if group is nested and key == "supplier" and name == "Name" and record["type"] == "string":
                return record
            if re.sub(r"[^a-z0-9]", "", name.lower()) in synonyms and record["type"] == "string":
                return record
    return None


def extract_headers(fields: dict[str, Any]) -> dict[str, Any]:
    headers = {}
    for key in PROFILE["fields"]:
        record = _header_record(fields, key)
        headers[key] = field_entry(
            record.get("normalized_value") if record else None,
            record.get("confidence", {}).get("field_confidence", UNAVAILABLE) if record else UNAVAILABLE,
        )
    return headers


def find_field_by_synonyms(fields: dict[str, Any], *synonyms: str) -> Any:
    """Fuzzy-match a prebuilt-documentFields key (arbitrary, document-driven
    name) against canonical synonyms by stripping whitespace/punctuation and
    comparing lowercase substrings."""
    record = _find_record_by_synonyms(fields, *synonyms)
    return record.get("normalized_value") if record else None


def _to_number(value: str | None) -> float | None:
    if value is None:
        return None
    match = re.fullmatch(r"(-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*[A-Za-z]*", value.strip())
    return float(match[1].replace(",", "")) if match else None


def _row_value(row: dict[str, str], aliases: list[str]) -> str | None:
    columns = {" ".join(key.split()).lower(): value for key, value in row.items()}
    for alias in aliases:
        if alias.lower() in columns:
            return columns[alias.lower()]
    return None


def _table_rows(table: dict[str, Any]) -> list[dict[str, str]]:
    cells = table.get("cells", [])
    headers = {
        cell["columnIndex"]: cell["content"] for cell in cells
        if cell.get("kind") == "columnHeader" and cell.get("columnSpan", 1) == 1
    }
    rows: dict[int, dict[str, str]] = {}
    for cell in cells:
        header = headers.get(cell["columnIndex"])
        if header and cell.get("kind") in {"content", "rowHeader"} and cell.get("columnSpan", 1) == 1:
            rows.setdefault(cell["rowIndex"], {})[header] = cell.get("content", "")
    return list(rows.values())


def _extract_line_items(markdown: str, tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    table_config = SCHEMA["line_item_table"]
    row_markers = table_config["row_marker_keywords"]
    numeric_columns = set(table_config["numeric_columns"])
    column_aliases = table_config["column_aliases"]

    line_items = []
    rows = [row for table in tables for row in _table_rows(table)]
    if not any(_row_value(row, column_aliases["received_quantity"]) for row in rows):
        rows = [row for table in parse_markdown_tables(markdown) for row in table]
    for row in rows:
        if not any(marker in key.lower() for key in row for marker in row_markers):
            continue
        entry: dict[str, Any] = {}
        for output_key in PROFILE["line_item_fields"]:
            aliases = column_aliases[output_key]
            raw_value = _row_value(row, aliases)
            entry[output_key] = _to_number(raw_value) if output_key in numeric_columns else raw_value
        entry["evidence"] = {"raw_row": row, "analyzer_id": ANALYZER_ID}
        line_items.append(entry)
    return line_items


def extract_goods_receipt(
    file_path: Path, client: ContentUnderstandingClient | None = None
) -> dict[str, Any]:
    client = client or ContentUnderstandingClient()
    result = client.analyze_file(ANALYZER_ID, file_path)
    normalized_contents = normalize_result(result, source_file=file_path)

    content = normalized_contents[0] if normalized_contents else {"markdown": "", "fields": {}}
    fields = content["fields"]
    markdown = content["markdown"]

    extracted_fields = extract_headers(fields)
    typed = {"document_type": "goods_receipt", **{k: v["value"] for k, v in extracted_fields.items()}}
    contents = result.get("contents", [])
    typed["line_items"] = _extract_line_items(markdown, contents[0].get("tables", []) if contents else [])

    # Layout cells are not extracted fields and have no field confidence.
    extracted = {
        "fields": extracted_fields,
        "line_items": [
            {key: field_entry(item[key]) for key in PROFILE["line_item_fields"]}
            for item in typed["line_items"]
        ],
    }

    return {
        "document_type": "goods_receipt",
        "analyzer_id": result.get("analyzerId", ANALYZER_ID),
        "analyzer_version": result.get("apiVersion"),
        "markdown": markdown,
        "fields": fields,
        "typed": typed,
        "extracted": extracted,
        "contents": normalized_contents,
        "raw_result": result,
    }
