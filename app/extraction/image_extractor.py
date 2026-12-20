"""Standalone image extraction pipeline (text-only scope).

Per the current project scope (docs/implementation-plan.md Phase 4, "text
extraction only"), this pipeline analyzes standalone JPEG/PNG images purely
for text/fields — it does not yet invoke the Azure AI Foundry vision-capable
model for visual observations (delivery/receipt photo interpretation); that
is deferred along with reconciliation (see docs/architecture.md §4.1).

Content Understanding's document analyzers (the configured invoice analyzer,
`prebuilt-purchaseOrder`, `prebuilt-documentFields`) accept image input
directly, so a standalone photo of an invoice reuses the exact same
extraction pipeline as a PDF invoice. A caller-supplied `hint_document_type`
selects which one to use; when absent/unknown, this falls back to
`prebuilt-documentSearch` for generic OCR/markdown text extraction.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from app.clients.content_understanding_client import ContentUnderstandingClient
from app.extraction.common import field_entry, normalize_result
from app.extraction.goods_receipt import extract_goods_receipt
from app.extraction.invoice import extract_invoice
from app.extraction.purchase_order import extract_purchase_order

GENERIC_ANALYZER_ID = "prebuilt-documentSearch"

DocumentTypeHint = Literal["invoice", "purchase_order", "goods_receipt", None]


def extract_standalone_image(
    file_path: Path,
    hint_document_type: DocumentTypeHint = None,
    client: ContentUnderstandingClient | None = None,
) -> dict[str, Any]:
    client = client or ContentUnderstandingClient()

    if hint_document_type == "invoice":
        return extract_invoice(file_path, client=client)
    if hint_document_type == "purchase_order":
        return extract_purchase_order(file_path, client=client)
    if hint_document_type == "goods_receipt":
        return extract_goods_receipt(file_path, client=client)

    result = client.analyze_file(GENERIC_ANALYZER_ID, file_path)
    normalized_contents = normalize_result(result, source_file=file_path)
    content = normalized_contents[0] if normalized_contents else {"markdown": "", "fields": {}}

    return {
        "document_type": "standalone_image_text",
        "analyzer_id": result.get("analyzerId", GENERIC_ANALYZER_ID),
        "analyzer_version": result.get("apiVersion"),
        "markdown": content["markdown"],
        "fields": content["fields"],
        "typed": {"document_type": "standalone_image_text", "ocr_text": content["markdown"]},
        "extracted": {"fields": {"ocr_text": field_entry(content["markdown"])}, "line_items": []},
        "raw_result": result,
    }
