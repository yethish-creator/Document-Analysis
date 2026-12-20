"""Unit tests for the invoice/PO/goods-receipt/image extraction pipelines,
using a fake Content Understanding client (duck-typed: just needs
`analyze_file(analyzer_id, file_path) -> result_dict`) so no network calls
or real Azure resource is needed.
"""
from __future__ import annotations

from pathlib import Path

from app.extraction.goods_receipt import extract_goods_receipt, find_field_by_synonyms, parse_markdown_tables
from app.extraction.image_extractor import extract_standalone_image
from app.extraction.invoice import ANALYZER_ID as INVOICE_ANALYZER_ID, extract_invoice
from app.extraction.purchase_order import extract_purchase_order


class _FakeClient:
    def __init__(self, results_by_analyzer: dict[str, dict]):
        self.results_by_analyzer = results_by_analyzer
        self.calls = []

    def analyze_file(self, analyzer_id: str, file_path: Path):
        self.calls.append((analyzer_id, file_path))
        return self.results_by_analyzer[analyzer_id]


def _invoice_cu_result():
    return {
        "analyzerId": INVOICE_ANALYZER_ID,
        "apiVersion": "2025-11-01",
        "contents": [
            {
                "path": "input1",
                "markdown": "INV-2026-1 TOTAL 5830",
                "fields": {
                    "InvoiceId": {"type": "string", "valueString": "INV-2026-1", "confidence": 0.9},
                    "PONumber": {"type": "string", "valueString": "PO-3001", "confidence": 0.8},
                    "VendorName": {"type": "string", "valueString": "Acme Traders", "confidence": 0.95},
                    "TotalAmount": {
                        "type": "object",
                        "valueObject": {
                            "Amount": {"type": "number", "valueNumber": 5830.0, "confidence": 0.97},
                            "CurrencyCode": {"type": "string", "valueString": "INR"},
                        },
                    },
                    "LineItems": {
                        "type": "array",
                        "valueArray": [
                            {
                                "type": "object",
                                "valueObject": {
                                    "Description": {"type": "string", "valueString": "Laptop", "confidence": 0.9},
                                    "Quantity": {"type": "number", "valueNumber": 10, "confidence": 0.9},
                                    "UnitPrice": {
                                        "type": "object",
                                        "valueObject": {
                                            "Amount": {"type": "number", "valueNumber": 500.0, "confidence": 0.9}
                                        },
                                    },
                                },
                            }
                        ],
                    },
                },
            }
        ],
    }


def _po_cu_result():
    return {
        "analyzerId": "prebuilt-purchaseOrder",
        "apiVersion": "2025-11-01",
        "contents": [
            {
                "path": "input1",
                "markdown": "PO-3001",
                "fields": {
                    "PONumber": {"type": "string", "valueString": "PO-3001", "confidence": 0.9},
                    "VendorName": {"type": "string", "valueString": "Acme Traders", "confidence": 0.9},
                },
            }
        ],
    }


def test_extract_invoice_maps_typed_fields_and_line_items(tmp_path: Path):
    client = _FakeClient({INVOICE_ANALYZER_ID: _invoice_cu_result()})
    result = extract_invoice(tmp_path / "invoice.pdf", client=client)

    assert client.calls == [(INVOICE_ANALYZER_ID, tmp_path / "invoice.pdf")]
    assert result["analyzer_id"] == INVOICE_ANALYZER_ID
    assert result["analyzer_version"] == "2025-11-01"
    typed = result["typed"]
    assert typed["invoice_id"] == "INV-2026-1"
    assert typed["po_reference"] == "PO-3001"
    assert typed["vendor_name"] == "Acme Traders"
    assert typed["grand_total"] == 5830.0
    assert typed["currency"] == "INR"
    assert typed["line_items"] == [
        {
            "description": "Laptop",
            "product_code": None,
            "quantity": 10,
            "quantity_unit": None,
            "unit_price": 500.0,
            "currency": None,
            "tax_amount": None,
            "total_amount": None,
            "evidence": typed["line_items"][0]["evidence"],
        }
    ]


def test_extract_invoice_profile_limits_application_output(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "app.extraction.invoice.PROFILE",
        {"fields": ["invoice_id"], "line_item_fields": ["description", "quantity"]},
    )
    client = _FakeClient({INVOICE_ANALYZER_ID: _invoice_cu_result()})
    result = extract_invoice(tmp_path / "invoice.pdf", client=client)

    assert result["typed"] == {
        "document_type": "invoice",
        "invoice_id": "INV-2026-1",
        "line_items": [
            {
                "description": "Laptop",
                "quantity": 10,
                "evidence": result["typed"]["line_items"][0]["evidence"],
            }
        ],
    }


def test_extract_purchase_order_maps_typed_fields(tmp_path: Path):
    client = _FakeClient({"prebuilt-purchaseOrder": _po_cu_result()})
    result = extract_purchase_order(tmp_path / "po.pdf", client=client)

    assert result["typed"]["po_number"] == "PO-3001"
    assert result["typed"]["vendor_name"] == "Acme Traders"
    assert result["typed"]["document_type"] == "purchase_order"


def test_invoice_gst_fallback_requires_complete_same_currency_components(tmp_path):
    response = _invoice_cu_result()
    fields = response["contents"][0]["fields"]
    rows = [
        {"type": "object", "valueObject": {
            "Description": {"type": "string", "valueString": name},
            "Amount": {"type": "object", "valueObject": {
                "Amount": {"type": "number", "valueNumber": 180},
                "CurrencyCode": {"type": "string", "valueString": "INR"},
            }},
        }} for name in ("CGST", "SGST")
    ]
    fields["TaxDetails"] = {"type": "array", "valueArray": rows}
    client = _FakeClient({INVOICE_ANALYZER_ID: response})
    invoice = extract_invoice(tmp_path / "invoice.pdf", client)
    assert invoice["typed"]["total_tax"] == 360
    tax = invoice["extracted"]["fields"]["total_tax"]
    assert tax["derived_from"] == {"CGST": 180, "SGST": 180}
    assert tax["confidence"] == "unavailable"
    rows[1]["valueObject"]["Amount"]["valueObject"]["CurrencyCode"]["valueString"] = "USD"
    assert extract_invoice(tmp_path / "invoice.pdf", client)["typed"]["total_tax"] is None
    rows.pop()
    assert extract_invoice(tmp_path / "invoice.pdf", client)["typed"]["total_tax"] is None


def test_receipt_reads_layout_cells_when_markdown_is_html(tmp_path):
    cells = [
        {"rowIndex": row, "columnIndex": col, "kind": "columnHeader" if row == 0 else "content", "content": text}
        for row, values in enumerate([["ITEM DESCRIPTION", "Qty Received"], ["Copier Paper", "16 boxes"]])
        for col, text in enumerate(values)
    ]
    response = {"contents": [{"markdown": "<table>...</table>", "tables": [{"cells": cells}]}]}
    receipt = extract_goods_receipt(tmp_path / "receipt.pdf", _FakeClient({"prebuilt-documentFields": response}))
    item, = receipt["typed"]["line_items"]
    assert (item["description"], item["received_quantity"]) == ("Copier Paper", 16)


def test_parse_markdown_tables_extracts_rows():
    markdown = "\n".join(
        [
            "GOODS RECEIPT",
            "GR Number: GR-5001",
            "",
            "| Item | Ordered Quantity | Received Quantity |",
            "| --- | --- | --- |",
            "| Laptop | 100 | 80 |",
        ]
    )
    tables = parse_markdown_tables(markdown)
    assert tables == [[{"Item": "Laptop", "Ordered Quantity": "100", "Received Quantity": "80"}]]


def test_find_field_by_synonyms_matches_regardless_of_spacing():
    fields = {
        "GR Number": {"normalized_value": "GR-5001"},
        "PO Reference": {"normalized_value": "PO-3001"},
    }
    assert find_field_by_synonyms(fields, "grnumber") == "GR-5001"
    assert find_field_by_synonyms(fields, "poreference", "ponumber") == "PO-3001"
    assert find_field_by_synonyms(fields, "doesnotexist") is None


def test_extract_goods_receipt_combines_kv_fields_and_table_line_items(tmp_path: Path):
    cu_result = {
        "analyzerId": "prebuilt-documentFields",
        "apiVersion": "2025-11-01",
        "contents": [
            {
                "path": "input1",
                "markdown": "\n".join(
                    [
                        "GOODS RECEIPT",
                        "GR Number: GR-5001",
                        "PO Reference: PO-3001",
                        "",
                        "| Item | Ordered Quantity | Received Quantity |",
                        "| --- | --- | --- |",
                        "| Laptop | 100 | 80 |",
                    ]
                ),
                "fields": {
                    "GR Number": {"type": "string", "valueString": "GR-5001", "confidence": 0.9},
                    "PO Reference": {"type": "string", "valueString": "PO-3001", "confidence": 0.9},
                    "Supplier": {"type": "string", "valueString": "Acme Traders", "confidence": 0.9},
                },
            }
        ],
    }
    client = _FakeClient({"prebuilt-documentFields": cu_result})
    result = extract_goods_receipt(tmp_path / "gr.pdf", client=client)

    typed = result["typed"]
    assert typed["gr_number"] == "GR-5001"
    assert typed["po_reference"] == "PO-3001"
    assert typed["supplier"] == "Acme Traders"
    assert typed["line_items"] == [
        {
            "description": "Laptop",
            "ordered_quantity": 100.0,
            "received_quantity": 80.0,
            "accepted_quantity": None,
            "rejected_quantity": None,
            "unit": None,
            "evidence": typed["line_items"][0]["evidence"],
        }
    ]


def test_extract_standalone_image_routes_by_hint(tmp_path: Path):
    client = _FakeClient(
        {
            INVOICE_ANALYZER_ID: _invoice_cu_result(),
            "prebuilt-documentSearch": {
                "analyzerId": "prebuilt-documentSearch",
                "apiVersion": "2025-11-01",
                "contents": [{"path": "input1", "markdown": "some ocr text", "fields": {}}],
            },
        }
    )

    invoice_result = extract_standalone_image(tmp_path / "photo.jpg", hint_document_type="invoice", client=client)
    assert invoice_result["typed"]["invoice_id"] == "INV-2026-1"

    generic_result = extract_standalone_image(tmp_path / "photo.jpg", hint_document_type=None, client=client)
    assert generic_result["document_type"] == "standalone_image_text"
    assert generic_result["typed"]["ocr_text"] == "some ocr text"

    assert (INVOICE_ANALYZER_ID, tmp_path / "photo.jpg") in client.calls
    assert ("prebuilt-documentSearch", tmp_path / "photo.jpg") in client.calls
