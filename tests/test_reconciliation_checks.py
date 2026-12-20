"""Unit tests for deterministic reconciliation checks.

Builds fake extraction results shaped exactly like the dicts returned by
app.extraction.{invoice,purchase_order,goods_receipt} (i.e. real output of
normalize_field/map_line_items), so these tests validate the comparison
logic in isolation from any Azure call.
"""
from __future__ import annotations

from app.reconciliation.checks import (
    FAILED,
    PASSED,
    UNAVAILABLE,
    check_extraction_confidence,
    check_po_reference_match,
    check_quantity_match,
    check_supplier_match,
    check_totals_recompute,
    check_unit_price_match,
)


def _field_record(value, *, confidence=0.9, field_type="string"):
    return {
        "field": "x",
        "type": field_type,
        "normalized_value": value,
        "raw_value": value,
        "source": {"analyzer_id": "prebuilt-invoice", "analyzer_version": "2025-11-01", "region": "D(1,...)"},
        "confidence": {"field_confidence": confidence, "ocr_word_confidence": "unavailable", "correctness": "unverified"},
    }


def _line_item(description, quantity, unit_price, *, confidence=0.9):
    return {
        "description": description,
        "product_code": None,
        "quantity": quantity,
        "quantity_unit": None,
        "unit_price": unit_price,
        "currency": "INR",
        "tax_amount": None,
        "total_amount": quantity * unit_price if quantity is not None and unit_price is not None else None,
        "evidence": {
            "Description": _field_record(description, confidence=confidence),
            "Quantity": _field_record(quantity, confidence=confidence, field_type="number"),
            "UnitPrice": {"normalized_value": {"Amount": _field_record(unit_price, confidence=confidence, field_type="number")}},
        },
    }


def _invoice_result(*, vendor_name="Acme Traders", po_number="PO-3001", line_items, subtotal, tax, grand_total, confidence=0.9):
    return {
        "document_type": "invoice",
        "fields": {
            "InvoiceId": _field_record("INV-1", confidence=confidence),
            "VendorName": _field_record(vendor_name, confidence=confidence),
            "PONumber": _field_record(po_number, confidence=confidence),
            "TotalAmount": {"normalized_value": {"Amount": _field_record(grand_total, confidence=confidence, field_type="number")}},
        },
        "typed": {
            "vendor_name": vendor_name,
            "po_reference": po_number,
            "line_items": line_items,
            "subtotal": subtotal,
            "total_tax": tax,
            "grand_total": grand_total,
        },
    }


def _po_result(*, vendor_name="Acme Traders", po_number="PO-3001", line_items):
    return {
        "fields": {
            "VendorName": _field_record(vendor_name),
            "PONumber": _field_record(po_number),
        },
        "typed": {"vendor_name": vendor_name, "po_number": po_number, "line_items": line_items},
    }


def _gr_result(*, line_items):
    return {"typed": {"line_items": line_items}}


def test_supplier_match_passes_when_names_match_case_insensitively():
    invoice = _invoice_result(vendor_name="Acme Traders", line_items=[], subtotal=0, tax=0, grand_total=0)
    po = _po_result(vendor_name="ACME TRADERS", line_items=[])
    result = check_supplier_match(invoice, po)
    assert result["status"] == PASSED


def test_supplier_match_fails_on_real_discrepancy():
    invoice = _invoice_result(vendor_name="Acme Traders", line_items=[], subtotal=0, tax=0, grand_total=0)
    po = _po_result(vendor_name="Globex Corp", line_items=[])
    result = check_supplier_match(invoice, po)
    assert result["status"] == FAILED
    assert "Globex Corp" in result["justification"]


def test_supplier_match_unavailable_when_po_missing():
    invoice = _invoice_result(line_items=[], subtotal=0, tax=0, grand_total=0)
    result = check_supplier_match(invoice, None)
    assert result["status"] == UNAVAILABLE


def test_po_reference_match_fails_on_mismatch():
    invoice = _invoice_result(po_number="PO-1", line_items=[], subtotal=0, tax=0, grand_total=0)
    po = _po_result(po_number="PO-2", line_items=[])
    result = check_po_reference_match(invoice, po)
    assert result["status"] == FAILED


def test_unit_price_match_passes_when_prices_align():
    items = [_line_item("Laptop", 10, 50000.0)]
    invoice = _invoice_result(line_items=items, subtotal=500000, tax=50000, grand_total=550000)
    po = _po_result(line_items=items)
    result = check_unit_price_match(invoice, po)
    assert result["status"] == PASSED


def test_unit_price_match_fails_on_discrepancy():
    invoice_items = [_line_item("Laptop", 10, 55000.0)]
    po_items = [_line_item("Laptop", 10, 50000.0)]
    invoice = _invoice_result(line_items=invoice_items, subtotal=550000, tax=55000, grand_total=605000)
    po = _po_result(line_items=po_items)
    result = check_unit_price_match(invoice, po)
    assert result["status"] == FAILED


def test_description_match_requires_unique_full_cell_not_arbitrary_prefix():
    line = _line_item("Copier Paper", 16, 125)
    invoice = _invoice_result(line_items=[line], subtotal=2000, tax=360, grand_total=2360)
    po = _po_result(line_items=[_line_item("Copier Paper - 75 GSM", 16, 125)])
    assert check_unit_price_match(invoice, po)["status"] == UNAVAILABLE
    line["evidence"]["Description"]["source"]["cell_text"] = "Copier Paper - 75 GSM"
    assert check_unit_price_match(invoice, po)["status"] == PASSED
    po["typed"]["line_items"].append(_line_item("Copier Paper - 75 GSM", 1, 300))
    assert check_unit_price_match(invoice, po)["status"] == UNAVAILABLE


def test_wrong_printed_line_amount_does_not_pass_matching_header_math():
    line = _line_item("Copier Paper", 16, 125)
    line["total_amount"] = 2100
    invoice = _invoice_result(line_items=[line], subtotal=2000, tax=360, grand_total=2360)
    assert check_totals_recompute(invoice)["status"] == FAILED


def test_short_specified_product_matches_without_masking_price_or_quantity_disputes():
    short = "A4 Copier Paper-75 GSM"
    full = "A4 Copier Paper - 75 GSM Standard office copier paper carton"
    invoice = _invoice_result(line_items=[_line_item(short, 16, 125)], subtotal=2000, tax=360, grand_total=2360)
    order = _line_item(full, 16, 125)
    po = _po_result(line_items=[order])
    received = {"description": full, "received_quantity": 16}
    gr = _gr_result(line_items=[received])
    assert check_unit_price_match(invoice, po)["status"] == PASSED
    assert check_quantity_match(invoice, po, gr)["status"] == PASSED
    order["unit_price"] = 130
    received["received_quantity"] = 15
    assert check_unit_price_match(invoice, po)["status"] == FAILED
    assert check_quantity_match(invoice, po, gr)["status"] == FAILED


def test_product_extensions_require_unique_compatible_specs_and_codes():
    short = "A4 Copier Paper - 75 GSM"
    line = _line_item(short, 16, 125)
    invoice = _invoice_result(line_items=[line], subtotal=2000, tax=360, grand_total=2360)
    for name in (short.replace("75", "80"), short + " 500 sheets", short + " blue"):
        po = _po_result(line_items=[_line_item(name, 16, 125)])
        assert check_unit_price_match(invoice, po)["status"] == UNAVAILABLE
    first = _line_item(short + " carton", 16, 125)
    second = _line_item(short + " box", 16, 150)
    po = _po_result(line_items=[first, second])
    assert check_unit_price_match(invoice, po)["status"] == UNAVAILABLE
    line["product_code"] = first["product_code"] = "P-1"
    second["product_code"] = "P-2"
    assert check_unit_price_match(invoice, po)["status"] == PASSED
    line["product_code"] = "P-3"
    assert check_unit_price_match(invoice, po)["status"] == UNAVAILABLE


def test_quantity_match_passes_for_fully_delivered_matching_quantities():
    invoice_items = [_line_item("Laptop", 100, 50000.0)]
    po_items = [_line_item("Laptop", 100, 50000.0)]
    gr_items = [
        {"description": "Laptop", "ordered_quantity": 100, "received_quantity": 100, "accepted_quantity": 100,
         "rejected_quantity": 0, "unit": "pcs", "evidence": {"raw_row": {}, "analyzer_id": "prebuilt-documentFields"}}
    ]
    invoice = _invoice_result(line_items=invoice_items, subtotal=5000000, tax=500000, grand_total=5500000)
    po = _po_result(line_items=po_items)
    gr = _gr_result(line_items=gr_items)
    result = check_quantity_match(invoice, po, gr)
    assert result["status"] == PASSED


def test_quantity_match_fails_for_partial_delivery():
    invoice_items = [_line_item("Laptop", 100, 50000.0)]
    po_items = [_line_item("Laptop", 100, 50000.0)]
    gr_items = [
        {"description": "Laptop", "ordered_quantity": 100, "received_quantity": 80, "accepted_quantity": 80,
         "rejected_quantity": 0, "unit": "pcs", "evidence": {"raw_row": {}, "analyzer_id": "prebuilt-documentFields"}}
    ]
    invoice = _invoice_result(line_items=invoice_items, subtotal=5000000, tax=500000, grand_total=5500000)
    po = _po_result(line_items=po_items)
    gr = _gr_result(line_items=gr_items)
    result = check_quantity_match(invoice, po, gr)
    assert result["status"] == FAILED
    assert "exceeds received quantity" in result["justification"]


def test_quantity_match_unavailable_when_gr_missing():
    invoice_items = [_line_item("Laptop", 100, 50000.0)]
    po_items = [_line_item("Laptop", 100, 50000.0)]
    invoice = _invoice_result(line_items=invoice_items, subtotal=5000000, tax=500000, grand_total=5500000)
    po = _po_result(line_items=po_items)
    result = check_quantity_match(invoice, po, None)
    assert result["status"] == UNAVAILABLE


def test_totals_recompute_passes_when_arithmetic_reconciles():
    items = [_line_item("Laptop", 10, 50000.0), _line_item("Mouse", 20, 800.0)]
    subtotal = 10 * 50000.0 + 20 * 800.0
    tax = round(subtotal * 0.10, 2)
    invoice = _invoice_result(line_items=items, subtotal=subtotal, tax=tax, grand_total=round(subtotal + tax, 2))
    result = check_totals_recompute(invoice)
    assert result["status"] == PASSED


def test_totals_recompute_fails_on_arithmetic_error():
    items = [_line_item("Laptop", 10, 50000.0)]
    invoice = _invoice_result(line_items=items, subtotal=500000, tax=50000, grand_total=999999)
    result = check_totals_recompute(invoice)
    assert result["status"] == FAILED


def test_extraction_confidence_fails_below_threshold():
    invoice = _invoice_result(line_items=[], subtotal=0, tax=0, grand_total=0, confidence=0.599)
    result = check_extraction_confidence(invoice)
    assert result["status"] == FAILED


def test_extraction_confidence_passes_at_threshold():
    invoice = _invoice_result(line_items=[], subtotal=0, tax=0, grand_total=0, confidence=0.60)
    result = check_extraction_confidence(invoice)
    assert result["status"] == PASSED


def test_every_check_includes_cited_evidence():
    items = [_line_item("Laptop", 10, 50000.0)]
    invoice = _invoice_result(line_items=items, subtotal=500000, tax=50000, grand_total=550000)
    po = _po_result(line_items=items)
    result = check_supplier_match(invoice, po)
    assert result["evidence"], "every check must cite the evidence it compared"
    assert result["evidence"][0]["source_file"] == "invoice"
