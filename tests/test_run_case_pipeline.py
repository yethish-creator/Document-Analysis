"""Integration-style unit tests for app.pipeline.run_case, using fake
Content Understanding and Foundry vision clients (duck-typed) so the whole
per-case orchestration (extract -> reconcile -> decide) is exercised
without any network calls."""
from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from app.extraction.invoice import ANALYZER_ID as INVOICE_ANALYZER_ID, PROFILE as INVOICE_PROFILE
from app.pipeline.run_case import run_case
from app.reconciliation.decision_engine import decide
from app.vision.image_evidence import CHECKLIST, check_images_evidence


class _FakeCUClient:
    def __init__(self, results_by_analyzer: dict[str, dict]):
        self.results_by_analyzer = results_by_analyzer

    def analyze_file(self, analyzer_id: str, file_path: Path):
        return self.results_by_analyzer[analyzer_id]


class _FakeVisionClient:
    def __init__(self, observation: dict):
        self.observation = observation

    def analyze_image(self, image_path: Path, *, instruction: str):
        self.request = json.loads(instruction)
        return self.observation


def _photo(count, company="Acme Traders", product="Laptop"):
    return {
        "company_name": company, "delivery_partner": None,
        "product_list": [{"description": product, "item_count": count, "unit": "pcs",
                          "estimated_total": None, "count_basis": "Single visible row",
                          "full_count_visible": True}],
        "checks": [
            {"id": check["id"], "status": "unavailable" if check["id"] == "delivery_partner" else "passed",
             "observed": "visible", "evidence": "Front of shipment", "limitations": None}
            for check in CHECKLIST
        ],
    }


@pytest.mark.parametrize("change, key, verdict", [
    ("missing", "physical_damage", "unavailable"),
    ("duplicate", "physical_damage", "needs_review"),
    ("contradiction", "physical_damage", "failed"),
    ("contradiction", "supplier", "failed"),
    ("unclear", "image_quality", "unavailable"),
    ("contradiction", "product", "failed"),
])
def test_checklist_blocks_unsupported_approval_across_views(change, key, verdict):
    expected = {"supplier": "Acme Traders", "lines": [{"description": "Laptop", "quantity": 10, "unit": "pcs"}]}
    photo = _photo(10)
    row = next(r for r in photo["checks"] if r["id"] == key)
    if change == "missing":
        photo["checks"].remove(row)
    elif change == "duplicate":
        photo["checks"].append(row)
    elif change in ("contradiction", "unclear"):
        row.update(status=verdict)
    elif change == "generic":
        photo["product_list"][0]["description"] = "Shipping boxes"
    result = check_images_evidence({}, [("front", _photo(10)), ("side", photo)], expected=expected)
    assert result["status"] != "passed"
    assert result["comparisons"][key] == verdict
    assert result["evidence"][1]["value"] == photo


@pytest.mark.parametrize("brand, status", [(None, "unavailable"), ("Acme", "passed")])
def test_visible_product_without_stickers_or_full_count_can_pass(brand, status):
    expected = {"supplier": "Acme Traders", "lines": [{"description": "Laptop", "quantity": 10, "unit": "pcs"}]}
    photo = _photo(10, company=brand)
    photo["product_list"][0].update(item_count=5, estimated_total=10, count_basis="Rear row obscured")
    for row in photo["checks"]:
        if row["id"] == "supplier":
            row.update(status=status, observed=brand)
        if row["id"] == "quantity":
            row.update(status="unavailable", observed=None, evidence="Rear row obscured")
        if row["id"] == "label_readability":
            row.update(status="unavailable", observed=None, evidence="No stickers")
    result = check_images_evidence({}, [("front", photo)], expected=expected)
    assert result["status"] == "passed"
    assert result["comparisons"]["supplier"] == status
    assert result["comparisons"]["quantity"] == "unavailable"


def test_undersized_parcel_rejects_only_with_clear_scale_and_complete_view():
    expected = {"supplier": "Acme", "lines": [{"description": "A4 copier paper", "quantity": 16, "unit": "boxes"}]}
    photo = _photo(1, company=None, product="Closed carton")
    parcel = photo["product_list"][0]
    parcel["unit"] = "carton"
    rows = {row["id"]: row for row in photo["checks"]}
    for key in ("quantity", "product", "supplier"):
        rows[key]["status"] = "unavailable"
    evidence = "One torso-width hand-carried carton cannot hold 16 boxes of A4 paper."
    rows["package_capacity"].update(status="failed", observed="Undersized parcel", evidence=evidence)
    views = [("delivery.jpg", photo)]
    check = check_images_evidence({}, views, expected=expected)
    assert decide("sample", [check])["decision"] == "reject"
    assert evidence in check["justification"]
    assert check_images_evidence({}, views * 2, expected=expected)["status"] == "needs_review"
    parcel["full_count_visible"] = False
    assert check_images_evidence({}, views, expected=expected)["status"] == "needs_review"
    parcel["full_count_visible"] = True
    rows["image_quality"]["status"] = "failed"
    assert decide("sample", [check_images_evidence({}, views, expected=expected)])["decision"] == "needs_review"
    rows["image_quality"]["status"] = "passed"
    rows["package_capacity"]["status"] = "passed"
    assert check_images_evidence({}, views, expected=expected)["status"] == "passed"


@pytest.mark.parametrize("verdict", ["unavailable", "needs_review", "passed"])
def test_unidentified_closed_packages_do_not_block(verdict):
    expected = {"supplier": "Acme Traders", "lines": [{"description": "Laptop", "quantity": 10, "unit": "pcs"}]}
    photo = _photo(10, product="Shipping boxes")
    next(row for row in photo["checks"] if row["id"] == "product").update(status=verdict)
    result = check_images_evidence({}, [("front", photo)], expected=expected)
    assert result["status"] == "passed"
    assert result["comparisons"]["product"] in ("unavailable", "needs_review")


@pytest.mark.parametrize("count", [9, 11])
def test_small_visual_quantity_difference_does_not_block(count):
    expected = {"supplier": "Acme Traders", "lines": [{"description": "Laptop", "quantity": 10, "unit": "pcs"}]}
    result = check_images_evidence({}, [("front", _photo(count))], expected=expected)
    assert result["comparisons"]["quantity"] == "passed"
    assert result["status"] == "passed"


@pytest.mark.parametrize("verdict", ["needs_review", "failed"])
def test_substantial_visual_quantity_discrepancy_requires_review(verdict):
    expected = {"supplier": "Acme Traders", "lines": [{"description": "Laptop", "quantity": 100, "unit": "pcs"}]}
    photo = _photo(10)
    next(row for row in photo["checks"] if row["id"] == "quantity").update(
        status=verdict, observed="Far fewer than the invoice.", evidence="Only ten units in the entire shipment"
    )
    result = check_images_evidence({}, [("front", _photo(100)), ("side", photo)], expected=expected)
    assert result["comparisons"]["quantity"] == "needs_review"
    assert result["status"] == "needs_review"
    assert "quantity=needs_review" in result["justification"]


def test_quantity_with_incomparable_units_is_unavailable():
    expected = {"supplier": "Acme Traders", "lines": [{"description": "Laptop", "quantity": 10, "unit": "boxes"}]}
    photo = _photo(10)
    result = check_images_evidence({}, [("front", photo)], expected=expected)
    assert result["comparisons"]["quantity"] == "unavailable"
    assert result["status"] == "passed"


def _field(value, confidence=0.95, field_type="string"):
    return {"type": field_type, f"value{field_type[0].upper()}{field_type[1:]}": value, "confidence": confidence}


def _amount_field(amount, confidence=0.95):
    return {
        "type": "object",
        "valueObject": {
            "Amount": {"type": "number", "valueNumber": amount, "confidence": confidence},
            "CurrencyCode": {"type": "string", "valueString": "INR"},
        },
    }


def _line_items_field(items, confidence=0.95):
    return {
        "type": "array",
        "valueArray": [
            {
                "type": "object",
                "valueObject": {
                    "Description": {"type": "string", "valueString": item["description"], "confidence": confidence},
                    "Quantity": {"type": "number", "valueNumber": item["quantity"], "confidence": confidence},
                    "UnitPrice": {
                        "type": "object",
                        "valueObject": {
                            "Amount": {"type": "number", "valueNumber": item["unit_price"], "confidence": confidence}
                        },
                    },
                },
            }
            for item in items
        ],
    }


def _invoice_cu_result(*, vendor="Acme Traders", po_number="PO-3001", items, subtotal, tax, total, confidence=0.95):
    return {
        "analyzerId": INVOICE_ANALYZER_ID,
        "apiVersion": "2025-11-01",
        "contents": [
            {
                "path": "input1",
                "markdown": "invoice text",
                "fields": {
                    "InvoiceId": _field("INV-1", confidence=confidence),
                    "VendorName": _field(vendor, confidence=confidence),
                    "PONumber": _field(po_number, confidence=confidence),
                    "LineItems": _line_items_field(items, confidence=confidence),
                    "SubtotalAmount": _amount_field(subtotal, confidence=confidence),
                    "TotalTaxAmount": _amount_field(tax, confidence=confidence),
                    "TotalAmount": _amount_field(total, confidence=confidence),
                },
            }
        ],
    }


def _po_cu_result(*, vendor="Acme Traders", po_number="PO-3001", items):
    return {
        "analyzerId": "prebuilt-purchaseOrder",
        "apiVersion": "2025-11-01",
        "contents": [
            {
                "path": "input1",
                "markdown": "po text",
                "fields": {
                    "VendorName": _field(vendor),
                    "PONumber": _field(po_number),
                    "LineItems": _line_items_field(items),
                },
            }
        ],
    }


def _gr_cu_result(*, items):
    rows = "\n".join(
        f"| {i['description']} | {i['ordered_quantity']} | {i['received_quantity']} | {i['accepted_quantity']} | {i['rejected_quantity']} | pcs |"
        for i in items
    )
    markdown = (
        "GOODS RECEIPT\nGR Number: GR-1\nPO Reference: PO-3001\nSupplier: Acme Traders\n\n"
        "| Item | Ordered Quantity | Received Quantity | Accepted Quantity | Rejected Quantity | Unit |\n"
        "| --- | --- | --- | --- | --- | --- |\n" + rows
    )
    return {
        "analyzerId": "prebuilt-documentFields",
        "apiVersion": "2025-11-01",
        "contents": [
            {
                "path": "input1",
                "markdown": markdown,
                "fields": {
                    "GR Number": _field("GR-1"),
                    "PO Reference": _field("PO-3001"),
                    "Supplier": _field("Acme Traders"),
                },
            }
        ],
    }


@pytest.fixture
def clean_case_dir(tmp_path: Path) -> Path:
    case_dir = tmp_path / "clean_case"
    case_dir.mkdir()
    for name in ["invoice.pdf", "purchase_order.pdf", "goods_receipt.pdf", "delivery_photo.jpg"]:
        (case_dir / name).write_bytes(b"fake-bytes")
    return case_dir


def test_run_case_clean_matching_bundle_is_ready_for_approval(clean_case_dir: Path, caplog):
    items = [{"description": "Laptop", "quantity": 10, "unit_price": 50000.0}]
    gr_items = [
        {"description": "Laptop", "ordered_quantity": 10, "received_quantity": 10, "accepted_quantity": 10, "rejected_quantity": 0}
    ]
    subtotal = 500000.0
    tax = 50000.0
    total = 550000.0
    invoice_response = _invoice_cu_result(items=items, subtotal=subtotal, tax=tax, total=total)
    invoice_response["contents"].append({"path": "input2", "markdown": "second section", "fields": {}})

    cu_client = _FakeCUClient(
        {
            INVOICE_ANALYZER_ID: invoice_response,
            "prebuilt-purchaseOrder": _po_cu_result(items=items),
            "prebuilt-documentFields": _gr_cu_result(items=gr_items),
        }
    )
    vision_client = _FakeVisionClient(_photo(10))

    with caplog.at_level(logging.INFO, logger="app.pipeline.run_case"):
        result = run_case(clean_case_dir, cu_client=cu_client, vision_client=vision_client)

    assert result["decision"] == "ready_for_approval"
    assert vision_client.request["expected"] == {
        "supplier": "Acme Traders", "lines": [{"description": "Laptop", "quantity": 10, "unit": "pcs"}]
    }
    questions = {row["id"]: row["question"] for row in vision_client.request["checklist"]}
    assert "Acme Traders" in questions["supplier"]
    assert "Laptop" in questions["product"]
    assert "10 pcs" in questions["quantity"]
    assert result["checks"][-1]["comparisons"]["delivery_partner"] == "unavailable"
    assert {getattr(record, "stage", None) for record in caplog.records} >= {
        "invoice", "purchase_order", "goods_receipt", "image", "success"
    }
    assert f"Data source loaded from dir: {clean_case_dir.resolve()}" in caplog.text
    assert "Extraction completed: 3/3 documents extracted" in caplog.text
    assert caplog.text.count("LLM checklist: delivery_photo.jpg |") == len(CHECKLIST)
    assert "physical_damage | CHECKED" in caplog.text
    assert "delivery_partner | UNAVAILABLE" in caplog.text
    assert result["review_reasons"] == []
    assert set(result["documents"]) == {"invoice", "purchase_order", "goods_receipt"}
    invoice = result["documents"]["invoice"]
    assert invoice["source_file"] == "invoice.pdf"
    vendor = invoice["fields"]["vendor_name"]
    assert (vendor["value"], vendor["confidence"]) == ("Acme Traders", 0.95)
    assert vendor["matched_with"] == ["purchase_order", "goods_receipt"]
    assert vendor["validation_status"] == "corroborated"
    amount = invoice["fields"]["grand_total"]
    assert (amount["value"], amount["confidence"]) == (total, 0.95)
    assert amount["validation_status"] == "unavailable"
    assert set(invoice["fields"]) == set(INVOICE_PROFILE["fields"])
    assert set(invoice["line_items"][0]) == set(INVOICE_PROFILE["line_item_fields"])
    assert invoice["line_items"][0]["unit_price"]["value"] == 50000.0
    assert "contents" not in invoice and "typed" not in invoice
    gr = result["documents"]["goods_receipt"]
    assert gr["line_items"][0]["received_quantity"] == {"value": 10.0, "confidence": "unavailable"}
    assert "raw_result" not in invoice
    assert {c["check"] for c in result["checks"]} == {
        "extraction_confidence",
        "header_agreement",
        "supplier_match",
        "po_reference_match",
        "unit_price_match",
        "quantity_match",
        "totals_recompute",
        "image_evidence_support",
    }


class _ExplodingVisionClient:
    def analyze_image(self, image_path: Path, *, instruction: str):
        raise AssertionError("vision model must not be called when documents do not reconcile")


def test_corroboration_requires_grounded_nonconflicting_support(clean_case_dir):
    items = [{"description": "Laptop", "quantity": 1, "unit_price": 100}]
    invoice = _invoice_cu_result(items=items, subtotal=100, tax=10, total=110)
    invoice["contents"][0]["fields"]["VendorName"] = _field("Acme Traders", confidence=0.55)
    po = _po_cu_result(items=items)
    gr = _gr_cu_result(items=[dict(description="Laptop", ordered_quantity=1, received_quantity=1,
                                  accepted_quantity=1, rejected_quantity=0)])
    client = _FakeCUClient({INVOICE_ANALYZER_ID: invoice, "prebuilt-purchaseOrder": po,
                            "prebuilt-documentFields": gr})
    vision = _FakeVisionClient(_photo(1))
    ungrounded = run_case(clean_case_dir, client, vision)
    assert ungrounded["decision"] == "needs_review"
    assert ungrounded["checks"][-1]["status"] == "passed"
    content = invoice["contents"][0]
    content["markdown"] = "Acme Traders"
    content["fields"]["VendorName"].update(source="D(1,1,1,2,1,2,2,1,2)", spans=[{"offset": 0, "length": 12}])
    content["pages"] = [{"words": [
        {"span": {"offset": 0, "length": 4}, "confidence": 0.99},
        {"span": {"offset": 5, "length": 7}, "confidence": 0.97},
    ]}]
    supported = run_case(clean_case_dir, client, vision)
    assert supported["decision"] == "ready_for_approval"
    assert supported["documents"]["invoice"]["fields"]["vendor_name"]["verdict"] == "passed_by_corroboration"
    vendor = supported["documents"]["invoice"]["fields"]["vendor_name"]
    assert vendor["confidence"] == 0.55
    assert vendor["ocr_word_confidence_min"] == 0.97
    word = content["pages"][0]["words"][1]
    word["confidence"] = 0.69
    content["fields"]["VendorName"]["confidence"] = 0.95
    flagged = run_case(clean_case_dir, client, vision)
    assert flagged["decision"] == "needs_review"
    assert "OCR word confidence below review threshold: invoice.vendor_name" in flagged["checks"][0]["justification"]
    assert flagged["documents"]["invoice"]["fields"]["vendor_name"]["verdict"] == "needs_review"
    word["confidence"] = 0.70
    content["markdown"] += " Main"
    content["fields"]["VendorAddress"] = {**_field("Main"), "spans": [{"offset": 13, "length": 4}]}
    content["pages"][0]["words"].append({"span": {"offset": 13, "length": 4}, "confidence": 0.40})
    boundary = run_case(clean_case_dir, client, vision)
    assert boundary["documents"]["invoice"]["fields"]["vendor_address"]["ocr_word_confidence_min"] == 0.40
    assert boundary["decision"] == "ready_for_approval"
    content["fields"]["VendorName"]["confidence"] = 0.55

    gr["contents"][0]["fields"]["Supplier"] = _field("Different supplier")
    conflict = run_case(clean_case_dir, client, _ExplodingVisionClient())
    assert conflict["decision"] == "reject"
    assert conflict["documents"]["invoice"]["fields"]["vendor_name"]["conflicting_with"] == ["goods_receipt"]
    gr["contents"][0]["fields"]["Supplier"] = _field("Acme Traders", confidence=0.5)
    po["contents"][0]["fields"]["VendorName"] = _field("Acme Traders", confidence=0.5)
    assert run_case(clean_case_dir, client, vision)["checks"][0]["evidence"][1]["threshold"] == 0.6


def test_receipt_reference_supports_id_but_wrong_currency_cannot_support_amount(clean_case_dir):
    invoice = _invoice_cu_result(items=[], subtotal=100, tax=10, total=110)
    po = _po_cu_result(items=[])
    po["contents"][0]["fields"]["TotalAmount"] = _amount_field(110)
    po["contents"][0]["fields"]["TotalAmount"]["valueObject"]["CurrencyCode"] = _field("USD")
    gr = _gr_cu_result(items=[])
    gr["contents"][0]["fields"] = {
        "DocumentCrossReferences": {"type": "object", "valueObject": {
            "SupplierInvoice": _field("INV-1"), "ReferencePO": _field("PO-3001"),
        }},
        "SupplierInformation": {"type": "object", "valueObject": {"Name": _field("Acme Traders")}},
    }
    client = _FakeCUClient({INVOICE_ANALYZER_ID: invoice, "prebuilt-purchaseOrder": po,
                            "prebuilt-documentFields": gr})
    result = run_case(clean_case_dir, client, _ExplodingVisionClient())
    fields = result["documents"]["invoice"]["fields"]
    assert fields["invoice_id"]["matched_with"] == ["goods_receipt"]
    assert fields["vendor_name"]["matched_with"] == ["purchase_order", "goods_receipt"]
    assert fields["po_reference"]["matched_with"] == ["purchase_order", "goods_receipt"]
    assert not fields["grand_total"]["eligible_for_corroborated_threshold"]


def test_invalid_calendar_date_requires_review_even_with_high_confidence(clean_case_dir):
    items = [{"description": "Laptop", "quantity": 1, "unit_price": 100}]
    invoice = _invoice_cu_result(items=items, subtotal=100, tax=10, total=110)
    invoice["contents"][0]["fields"]["InvoiceDate"] = _field("2026-02-30", field_type="date")
    client = _FakeCUClient({INVOICE_ANALYZER_ID: invoice, "prebuilt-purchaseOrder": _po_cu_result(items=items),
                            "prebuilt-documentFields": _gr_cu_result(items=[])})
    result = run_case(clean_case_dir, client, _ExplodingVisionClient())
    assert result["checks"][0]["status"] == "unavailable"
    assert "invoice.invoice_date" in result["checks"][0]["justification"]
    assert result["documents"]["invoice"]["fields"]["invoice_date"]["format_valid"] is False


def test_run_case_rejects_confident_mismatch_without_calling_vision(clean_case_dir: Path, caplog):
    items = [{"description": "Laptop", "quantity": 100, "unit_price": 50000.0}]
    gr_items = [
        {"description": "Laptop", "ordered_quantity": 100, "received_quantity": 80, "accepted_quantity": 80, "rejected_quantity": 0}
    ]
    cu_client = _FakeCUClient(
        {
            INVOICE_ANALYZER_ID: _invoice_cu_result(items=items, subtotal=5000000.0, tax=500000.0, total=5500000.0),
            "prebuilt-purchaseOrder": _po_cu_result(items=items),
            "prebuilt-documentFields": _gr_cu_result(items=gr_items),
        }
    )

    with caplog.at_level(logging.INFO, logger="app.pipeline.run_case"):
        result = run_case(clean_case_dir, cu_client=cu_client, vision_client=_ExplodingVisionClient())

    assert caplog.text.count("Document check: ") == 7
    assert "Document check: supplier_match | PASSED" in caplog.text
    assert "Document check: quantity_match | FAILED | Reason:" in caplog.text
    assert "received quantity" in caplog.text
    assert "Document check: extraction_confidence | PASSED" in caplog.text
    assert result["decision"] == "reject"
    assert any("received quantity" in reason for reason in result["review_reasons"])
    assert any(e["source_file"] == "goods_receipt" for e in result["decision_evidence"])
    assert next(c for c in result["checks"] if c["check"] == "image_evidence_support")["status"] == "skipped"


def test_run_case_matching_documents_but_contradicting_image_needs_review(clean_case_dir: Path, caplog):
    items = [{"description": "Laptop", "quantity": 10, "unit_price": 50000.0}]
    gr_items = [
        {"description": "Laptop", "ordered_quantity": 10, "received_quantity": 10, "accepted_quantity": 10, "rejected_quantity": 0}
    ]
    cu_client = _FakeCUClient(
        {
            INVOICE_ANALYZER_ID: _invoice_cu_result(items=items, subtotal=500000.0, tax=50000.0, total=550000.0),
            "prebuilt-purchaseOrder": _po_cu_result(items=items),
            "prebuilt-documentFields": _gr_cu_result(items=gr_items),
        }
    )
    photo = _photo(10, "Other Corp", "Office Chair")
    for row in photo["checks"]:
        if row["id"] == "product":
            row.update(status="failed", observed="Office chair visible,\r\nnot a laptop.")
        elif row["id"] == "supplier":
            row.update(status="failed", observed=None, evidence="Label identifies Other Corp.")
        elif row["id"] == "quantity":
            row.update(status="needs_review", observed="Rear row hidden.\nCount uncertain.")
    vision_client = _FakeVisionClient(photo)

    with caplog.at_level(logging.INFO, logger="app.pipeline.run_case"):
        result = run_case(clean_case_dir, cu_client=cu_client, vision_client=vision_client)

    assert "product | FAIL | Reason: Office chair visible, not a laptop." in caplog.text
    assert "supplier | FAIL | Reason: Label identifies Other Corp." in caplog.text
    assert "quantity | NEEDS REVIEW | Reason: Rear row hidden. Count uncertain." in caplog.text
    assert caplog.text.count(" | Reason:") == 3
    assert result["decision"] == "needs_review"
    assert result["checks"][-1]["comparisons"]["product"] == "failed"
    assert any("Other Corp" in e["value"]["company_name"] for e in result["decision_evidence"] if e["field"] == "visual_observation")


def test_run_case_low_confidence_with_mismatch_is_rejected(tmp_path: Path):
    case_dir = tmp_path / "noisy_mismatch_case"
    case_dir.mkdir()
    for name in ["invoice.pdf", "purchase_order.pdf", "goods_receipt.pdf"]:
        (case_dir / name).write_bytes(b"fake-bytes")

    items = [{"description": "Laptop", "quantity": 100, "unit_price": 50000.0}]
    gr_items = [
        {"description": "Laptop", "ordered_quantity": 100, "received_quantity": 80, "accepted_quantity": 80, "rejected_quantity": 0}
    ]
    cu_client = _FakeCUClient(
        {
            INVOICE_ANALYZER_ID: _invoice_cu_result(
                items=items, subtotal=5000000.0, tax=500000.0, total=5500000.0, confidence=0.4
            ),
            "prebuilt-purchaseOrder": _po_cu_result(items=items),
            "prebuilt-documentFields": _gr_cu_result(items=gr_items),
        }
    )

    result = run_case(case_dir, cu_client=cu_client, vision_client=None)

    assert result["decision"] == "reject"


def test_run_case_noisy_photo_invoice_is_needs_review_due_to_low_confidence(tmp_path: Path):
    case_dir = tmp_path / "noisy_case"
    case_dir.mkdir()
    (case_dir / "invoice_noisy.jpg").write_bytes(b"fake-bytes")
    (case_dir / "purchase_order.pdf").write_bytes(b"fake-bytes")
    (case_dir / "goods_receipt.pdf").write_bytes(b"fake-bytes")

    items = [{"description": "Laptop", "quantity": 10, "unit_price": 50000.0}]
    gr_items = [
        {"description": "Laptop", "ordered_quantity": 10, "received_quantity": 10, "accepted_quantity": 10, "rejected_quantity": 0}
    ]
    cu_client = _FakeCUClient(
        {
            INVOICE_ANALYZER_ID: _invoice_cu_result(
                items=items, subtotal=500000.0, tax=50000.0, total=550000.0, confidence=0.4
            ),
            "prebuilt-purchaseOrder": _po_cu_result(items=items),
            "prebuilt-documentFields": _gr_cu_result(items=gr_items),
        }
    )

    result = run_case(case_dir, cu_client=cu_client, vision_client=None)

    assert result["decision"] == "needs_review"
    confidence_check = next(c for c in result["checks"] if c["check"] == "extraction_confidence")
    assert confidence_check["status"] == "failed"
    assert result["checks"][-1]["status"] == "unavailable"


def test_run_case_without_invoice_needs_review(tmp_path: Path):
    case_dir = tmp_path / "no_invoice_case"
    case_dir.mkdir()
    (case_dir / "unrecognized.pdf").write_bytes(b"fake-bytes")

    result = run_case(case_dir, cu_client=_FakeCUClient({}), vision_client=None)

    assert result["decision"] == "needs_review"
    assert result["checks"] == []
    assert "No invoice document" in result["review_reasons"][0]
