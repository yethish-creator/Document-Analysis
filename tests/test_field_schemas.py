"""Unit tests for analyzer field mappings and application extraction profiles."""
from __future__ import annotations

import pytest

from app.extraction.field_schemas import (
    get_document_schema,
    get_extraction_profile,
    get_line_item_schema,
)


def test_invoice_schema_has_expected_analyzer_and_fields():
    schema = get_document_schema("invoice")
    assert schema["analyzer_id"] == "procurementInvoiceFull20261218"
    assert schema["fields"]["invoice_id"] == ["InvoiceId"]
    assert schema["fields"]["grand_total"] == ["TotalAmount", "Amount"]


def test_purchase_order_schema_has_expected_analyzer_and_fields():
    schema = get_document_schema("purchase_order")
    assert schema["analyzer_id"] == "prebuilt-purchaseOrder"
    assert schema["fields"]["po_number"] == ["PONumber"]


def test_invoice_and_purchase_order_share_the_same_line_item_schema():
    invoice_schema = get_document_schema("invoice")
    po_schema = get_document_schema("purchase_order")
    assert invoice_schema["line_items_schema"] == po_schema["line_items_schema"]

    line_item_schema = get_line_item_schema(invoice_schema["line_items_schema"])
    assert line_item_schema["quantity"] == ["Quantity"]
    assert line_item_schema["unit_price"] == ["UnitPrice", "Amount"]


def test_extraction_profiles_only_select_mapped_fields():
    for document_type in ("invoice", "purchase_order", "goods_receipt"):
        schema = get_document_schema(document_type)
        line_item_schema = (
            get_line_item_schema(schema["line_items_schema"])
            if "line_items_schema" in schema
            else None
        )
        profile = get_extraction_profile(document_type, schema, line_item_schema)

        available_fields = schema.get("fields", schema.get("header_field_synonyms", {}))
        available_line_item_fields = (
            line_item_schema
            if line_item_schema is not None
            else schema["line_item_table"]["column_aliases"]
        )
        assert set(profile["fields"]) <= set(available_fields)
        assert set(profile["line_item_fields"]) <= set(available_line_item_fields)


def test_goods_receipt_schema_has_synonyms_and_table_aliases():
    schema = get_document_schema("goods_receipt")
    assert "gr_number" in schema["header_field_synonyms"]
    assert "quantity" in schema["line_item_table"]["row_marker_keywords"][0]
    assert "ordered_quantity" in schema["line_item_table"]["column_aliases"]


def test_get_document_schema_raises_for_unknown_document_type():
    with pytest.raises(KeyError):
        get_document_schema("not_a_real_document_type")


def test_get_line_item_schema_raises_for_unknown_schema_name():
    with pytest.raises(KeyError):
        get_line_item_schema("not_a_real_schema")
