"""Unit tests for Content Understanding field normalization.

These use a canned response shaped exactly like the documented
prebuilt-invoice REST response (see
https://learn.microsoft.com/azure/ai-services/content-understanding/quickstart/use-rest-api)
so the tests validate our mapping logic, not Azure's behavior.
"""
from __future__ import annotations

import logging
from pathlib import Path

from app.extraction.common import get_field_value, map_line_items, normalize_result

SAMPLE_RESULT = {
    "analyzerId": "prebuilt-invoice",
    "apiVersion": "2025-11-01",
    "contents": [
        {
            "path": "input1",
            "markdown": "INVOICE: INV-100\nTOTAL: 165.00\n",
            "fields": {
                "InvoiceId": {
                    "type": "string",
                    "valueString": "INV-100",
                    "spans": [{"offset": 9, "length": 7}],
                    "confidence": 0.733,
                    "source": "D(1,7.36,8.04,7.92,8.04,7.92,8.20,7.36,8.20)",
                },
                "CustomerTaxId": {"type": "string", "confidence": 0.912},
                "AmountDue": {
                    "type": "object",
                    "valueObject": {
                        "Amount": {
                            "type": "number",
                            "valueNumber": 610,
                            "spans": [{"offset": 17, "length": 6}],
                            "confidence": 0.773,
                        },
                        "CurrencyCode": {"type": "string", "valueString": "USD"},
                    },
                },
                "LineItems": {
                    "type": "array",
                    "valueArray": [
                        {
                            "type": "object",
                            "valueObject": {
                                "Description": {
                                    "type": "string",
                                    "valueString": "Consulting Services",
                                    "confidence": 0.589,
                                },
                                "Quantity": {
                                    "type": "number",
                                    "valueNumber": 2,
                                    "confidence": 0.939,
                                },
                                "UnitPrice": {
                                    "type": "object",
                                    "valueObject": {
                                        "Amount": {
                                            "type": "number",
                                            "valueNumber": 40,
                                            "confidence": 0.9,
                                        },
                                        "CurrencyCode": {"type": "string", "valueString": "USD"},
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


def test_normalize_result_produces_one_content_item_with_markdown():
    normalized = normalize_result(SAMPLE_RESULT)
    assert len(normalized) == 1
    assert normalized[0]["markdown"].startswith("INVOICE")


def test_extraction_log_is_concise_and_does_not_include_document_contents(caplog):
    with caplog.at_level(logging.INFO, logger="app.extraction.common"):
        normalize_result(SAMPLE_RESULT, source_file=Path("invoice.pdf"))

    # SAMPLE_RESULT has no word-level OCR data, so a warning precedes the summary line.
    assert [record.levelno for record in caplog.records] == [logging.WARNING, logging.INFO]
    for record in caplog.records:
        message = record.getMessage()
        assert "invoice.pdf" in message
        assert "prebuilt-invoice" in message
        assert "INV-100" not in message


def test_number_grounding_accepts_currency_prefix_and_indian_grouping():
    from app.extraction.common import normalize_field

    def grounded(text, value):
        field = {"type": "number", "valueNumber": value, "source": "D(1,1,1,2,1,2,2,1,2)",
                 "spans": [{"offset": 0, "length": len(text)}]}
        return normalize_field("Amount", field, analyzer_id="a", api_version="v", content_text=text)["source"]["grounded"]

    assert grounded("1,23,456.00", 123456)
    assert grounded("INR 2,000.00", 2000)
    assert grounded("₹ 12,34,567", 1234567)
    assert grounded("123,456.00", 123456)
    assert not grounded("INR 2,000.00", 2001)
    assert not grounded("12,3456", 123456)
    assert not grounded("2,000 INR extra", 2000)


def test_leaf_field_keeps_raw_and_normalized_value_distinct_via_spans():
    normalized = normalize_result(SAMPLE_RESULT)
    fields = normalized[0]["fields"]
    invoice_id = fields["InvoiceId"]
    assert invoice_id["normalized_value"] == "INV-100"
    # raw_value is sliced from markdown using the span, independent of the
    # service's own normalized value.
    assert invoice_id["raw_value"] == "INV-100"
    assert invoice_id["source"]["analyzer_id"] == "prebuilt-invoice"
    assert invoice_id["source"]["analyzer_version"] == "2025-11-01"
    assert invoice_id["confidence"]["field_confidence"] == 0.733
    assert invoice_id["confidence"]["correctness"] == "unverified"


def test_missing_confidence_is_reported_as_unavailable_not_zero():
    normalized = normalize_result(SAMPLE_RESULT)
    fields = normalized[0]["fields"]
    # CustomerTaxId has no valueString (not found) and no confidence override
    # beyond what's given; simulate a field with no confidence at all.
    bare_field = {"type": "string"}
    from app.extraction.common import normalize_field

    record = normalize_field("Bare", bare_field, analyzer_id="x", api_version="y")
    assert record["confidence"]["field_confidence"] == "unavailable"
    assert record["confidence"]["ocr_word_confidence"] == "unavailable"


def test_grounding_checks_literal_text_and_ocr_requires_full_coverage():
    field = {"type": "string", "valueString": "INV-1", "spans": [{"offset": 0, "length": 5}],
             "source": "D(1,1,1,2,1,2,2,1,2)", "confidence": 0.3}
    words = [{"span": {"offset": 0, "length": 3}, "confidence": 0.99}]
    response = {"contents": [{"markdown": "INV-1", "fields": {"InvoiceId": field}, "pages": [{"words": words}]}]}
    record = normalize_result(response)[0]["fields"]["InvoiceId"]
    assert record["source"]["grounded"]
    assert record["confidence"]["ocr_word_confidence"] == "unavailable"
    words.append({"span": {"offset": 3, "length": 2}, "confidence": 0.91})
    field["valueString"] = "INV-2"
    record = normalize_result(response)[0]["fields"]["InvoiceId"]
    assert not record["source"]["grounded"]
    assert record["confidence"]["ocr_word_confidence"] == 0.91
    assert record["confidence"]["field_confidence"] == 0.3


def test_nested_object_field_is_recursively_normalized():
    normalized = normalize_result(SAMPLE_RESULT)
    fields = normalized[0]["fields"]
    assert get_field_value(fields, "AmountDue", "Amount") == 610
    assert get_field_value(fields, "AmountDue", "CurrencyCode") == "USD"


def test_array_field_normalizes_each_item_and_get_field_value_walks_it():
    normalized = normalize_result(SAMPLE_RESULT)
    fields = normalized[0]["fields"]
    line_items = get_field_value(fields, "LineItems")
    assert isinstance(line_items, list) and len(line_items) == 1
    assert get_field_value(line_items[0], "Description") == "Consulting Services"
    assert get_field_value(line_items[0], "UnitPrice", "Amount") == 40


def test_map_line_items_flattens_shared_invoice_po_schema():
    normalized = normalize_result(SAMPLE_RESULT)
    fields = normalized[0]["fields"]
    schema = {
        "description": ["Description"],
        "product_code": ["ProductCode"],
        "quantity": ["Quantity"],
        "quantity_unit": ["QuantityUnit"],
        "unit_price": ["UnitPrice", "Amount"],
        "currency": ["UnitPrice", "CurrencyCode"],
        "tax_amount": ["TaxAmount", "Amount"],
        "total_amount": ["TotalAmount", "Amount"],
    }
    mapped = map_line_items(get_field_value(fields, "LineItems"), schema)
    assert mapped == [
        {
            "description": "Consulting Services",
            "product_code": None,
            "quantity": 2,
            "quantity_unit": None,
            "unit_price": 40,
            "currency": "USD",
            "tax_amount": None,
            "total_amount": None,
            "evidence": mapped[0]["evidence"],
        }
    ]


def test_get_field_value_returns_none_for_missing_path():
    normalized = normalize_result(SAMPLE_RESULT)
    fields = normalized[0]["fields"]
    assert get_field_value(fields, "DoesNotExist") is None
    assert get_field_value(fields, "AmountDue", "DoesNotExist") is None
