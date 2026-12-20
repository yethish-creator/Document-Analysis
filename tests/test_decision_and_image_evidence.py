"""Unit tests for the image-evidence contradiction check and the final
decision engine."""
from __future__ import annotations

import pytest

from app.reconciliation.decision_engine import (
    NEEDS_REVIEW,
    READY_FOR_APPROVAL,
    REJECT,
    decide,
)
from app.vision.image_evidence import (
    FAILED,
    PASSED,
    UNAVAILABLE,
    check_image_evidence,
    check_images_evidence,
)


def _invoice_result(vendor_name="Acme Traders", products=("Laptop",)):
    return {
        "typed": {
            "vendor_name": vendor_name,
            "supplier": vendor_name,
            "line_items": [{"description": p, "quantity": 10, "received_quantity": 10, "unit": "pcs",
                            "quantity_unit": "pcs"} for p in products],
        }
    }


@pytest.mark.parametrize("check_id", ["tampering", "moisture", "packaging_integrity"])
def test_ambiguous_condition_check_blocks_approval(check_id):
    from app.vision.image_evidence import CHECKLIST, _check_photo

    expected = {"supplier": "Acme Supplies", "lines": [{"description": "A4 Paper", "quantity": 10, "unit": "boxes"}]}
    rows = [{"id": c["id"], "status": PASSED, "observed": "ok", "evidence": "visible"} for c in CHECKLIST]
    observation = {
        "company_name": "Acme",
        "product_list": [{"description": "A4 paper reams", "item_count": 10, "unit": "boxes", "full_count_visible": True}],
        "checks": rows,
    }
    assert _check_photo("p.png", observation, expected, single_photo=True)["status"] == PASSED

    next(row for row in rows if row["id"] == check_id).update(status=NEEDS_REVIEW, observed="seal looks resealed")
    result = _check_photo("p.png", observation, expected, single_photo=True)
    assert result["status"] == NEEDS_REVIEW
    assert f"{check_id}={NEEDS_REVIEW}" in result["justification"]
    assert decide("case", [result])["decision"] == NEEDS_REVIEW


def test_supplier_punctuation_difference_is_not_a_conflict():
    from app.reconciliation.checks import check_header_agreement, check_supplier_match
    from app.reconciliation.confidence import annotate_fields

    documents = {
        "invoice": {"fields": {"vendor_name": {"value": "Apex Office Supplies Pvt. Ltd.", "confidence": 0.9}}},
        "purchase_order": {"fields": {"vendor_name": {"value": "Apex Office Supplies Pvt Ltd", "confidence": 0.9}}},
    }
    annotate_fields(documents)
    assert documents["invoice"]["fields"]["vendor_name"]["validation_status"] == "corroborated"
    assert check_header_agreement(documents)["status"] == PASSED

    def result(name):
        return {"fields": {"VendorName": {"normalized_value": name, "source": {}}}}

    assert check_supplier_match(result("Apex Office Supplies Pvt. Ltd."), result("APEX office supplies pvt ltd"))["status"] == PASSED
    assert check_supplier_match(result("Apex Office Supplies"), result("Apex Stationers"))["status"] == FAILED


def test_check_image_evidence_unavailable_when_no_image():
    result = check_image_evidence(_invoice_result(), None)
    assert result["status"] == UNAVAILABLE


def test_check_image_evidence_unavailable_when_unreadable():
    observation = {"quality_flag": "unreadable", "notes": "blurry"}
    result = check_image_evidence(_invoice_result(), observation)
    assert result["status"] == UNAVAILABLE


def test_check_image_evidence_unavailable_when_conflicting():
    observation = {"quality_flag": "conflicting", "notes": "ambiguous"}
    result = check_image_evidence(_invoice_result(), observation)
    assert result["status"] == UNAVAILABLE


def test_check_image_evidence_passes_when_clear_and_consistent():
    observation = {
        "company_name": "Acme Traders",
        "product_list": [{"description": "Laptop", "item_count": 10, "unit": "pieces"}],
        "quality_flag": "clear",
    }
    result = check_image_evidence(_invoice_result(), observation, po_result=_invoice_result(), gr_result=_invoice_result())
    assert result["status"] == PASSED


def test_check_image_evidence_contradiction_on_clear_company_mismatch():
    observation = {
        "company_name": "Totally Different Corp",
        "product_list": [],
        "quality_flag": "clear",
    }
    result = check_image_evidence(_invoice_result(), observation, po_result=_invoice_result(), gr_result=_invoice_result())
    assert result["status"] == FAILED


def test_check_image_evidence_contradiction_on_clear_product_mismatch():
    observation = {
        "company_name": None,
        "product_list": ["Office Chair"],
        "quality_flag": "clear",
    }
    result = check_image_evidence(_invoice_result(), observation, po_result=_invoice_result(), gr_result=_invoice_result())
    assert result["status"] == FAILED


@pytest.mark.parametrize("count, unit, status", [
    (9, "pcs", FAILED), (10, "boxes", UNAVAILABLE), (None, "pcs", UNAVAILABLE),
    (10, None, UNAVAILABLE), (True, "pcs", UNAVAILABLE),
])
def test_photo_requires_comparable_counts(count, unit, status):
    photo = {"company_name": "Acme Traders", "quality_flag": "clear",
             "product_list": [{"description": "Laptop", "item_count": count, "unit": unit}]}
    result = check_image_evidence(_invoice_result(), photo, po_result=_invoice_result(), gr_result=_invoice_result())
    assert result["comparisons"] == {"product": PASSED, "supplier": PASSED, "quantity": status}
    assert decide("case", [result])["decision"] == NEEDS_REVIEW


def test_photo_requires_every_product_and_does_not_accept_aggregate_count():
    doc = _invoice_result(products=("Laptop", "Mouse"))
    photo = {"company_name": "Acme Traders", "quality_flag": "clear", "product_list": ["Laptop", "Mouse"],
             "item_count": 20, "item_unit": "pcs"}
    assert check_image_evidence(doc, photo, po_result=doc, gr_result=doc)["status"] == UNAVAILABLE
    photo["product_list"] = [{"description": "Laptop", "item_count": 10, "unit": "pcs"}]
    assert check_image_evidence(doc, photo, po_result=doc, gr_result=doc)["status"] == FAILED
    photo["product_list"].append({"description": "Mouse", "item_count": 10, "unit": "pcs"})
    assert check_image_evidence(doc, photo, po_result=doc, gr_result=doc)["status"] == PASSED
    photo["company_name"] = None
    assert check_image_evidence(doc, photo, po_result=doc, gr_result=doc)["status"] == UNAVAILABLE


def test_decide_ready_for_approval_when_all_checks_pass():
    checks = [{"status": "passed", "justification": "ok", "evidence": []}]
    result = decide("CASE-1", checks)
    assert result["decision"] == READY_FOR_APPROVAL
    assert result["review_reasons"] == []


def test_decide_rejects_all_confirmed_document_mismatches():
    checks = [
        {"check": "extraction_confidence", "status": "passed", "justification": "ok", "evidence": []},
        {"check": "quantity_match", "status": "failed", "justification": "quantity mismatch", "evidence": [{"field": "q"}]},
        {"check": "totals_recompute", "status": "failed", "justification": "wrong total", "evidence": [{"field": "total"}]},
        {"check": "image_evidence_support", "status": "skipped", "justification": "skipped", "evidence": []},
    ]
    result = decide("CASE-1", checks)
    assert result["decision"] == REJECT
    assert result["review_reasons"] == ["quantity mismatch", "wrong total"]
    assert result["decision_evidence"] == [{"field": "q"}, {"field": "total"}]


def test_decide_needs_review_on_unavailable_check():
    checks = [
        {"check": "extraction_confidence", "status": "passed", "justification": "ok", "evidence": []},
        {"check": "image_evidence_support", "status": "unavailable", "justification": "blurry", "evidence": []},
    ]
    result = decide("CASE-1", checks)
    assert result["decision"] == NEEDS_REVIEW
    assert result["review_reasons"] == ["blurry"]


def test_decide_single_mismatch_overrides_low_confidence():
    checks = [
        {"check": "extraction_confidence", "status": "failed", "justification": "low confidence", "evidence": []},
        {"check": "quantity_match", "status": "failed", "justification": "quantity mismatch", "evidence": []},
    ]
    result = decide("CASE-1", checks)
    assert result["decision"] == REJECT
    assert result["review_reasons"] == ["low confidence", "quantity mismatch"]


def test_decide_review_on_verified_image_contradiction():
    checks = [
        {"status": "passed", "justification": "ok", "evidence": []},
        {"status": "failed_verified_contradiction", "justification": "image contradicts invoice", "evidence": []},
    ]
    result = decide("CASE-1", checks)
    assert result["decision"] == NEEDS_REVIEW
    assert "image contradicts invoice" in result["review_reasons"]


def test_generic_packaging_cannot_verify_product_even_on_vendor_match():
    observation = {
        "company_name": "Apex Office Supplies Pvt. Ltd.",
        "product_list": ["Industrial Shipping Cartons"],
        "quality_flag": "clear",
    }
    invoice = _invoice_result(vendor_name="Apex Office Supplies Pvt. Ltd.", products=("A4 Copier Paper — 75 GSM",))
    assert check_image_evidence(invoice, observation, po_result=invoice, gr_result=invoice)["status"] == UNAVAILABLE


def test_check_image_evidence_unavailable_when_nothing_comparable_is_visible():
    observation = {"company_name": None, "product_list": [], "quality_flag": "clear"}
    assert check_image_evidence(_invoice_result(), observation)["status"] == UNAVAILABLE


def test_check_images_evidence_any_contradicting_image_requires_review():
    good = {"company_name": "Acme Traders", "product_list": ["Laptop"], "quality_flag": "clear"}
    bad = {"company_name": "Other Corp", "product_list": [], "quality_flag": "clear"}
    result = check_images_evidence(_invoice_result(), [("a.png", good), ("b.png", bad)],
                                   po_result=_invoice_result(), gr_result=_invoice_result())
    assert result["status"] == FAILED
    assert len(result["evidence"]) == 2


def test_decide_aggregates_evidence_across_checks():
    checks = [
        {"status": "passed", "justification": "ok", "evidence": [{"source_file": "invoice", "field": "x", "value": 1}]},
        {"status": "failed", "justification": "mismatch", "evidence": [{"source_file": "po", "field": "y", "value": 2}]},
    ]
    result = decide("CASE-1", checks)
    assert len(result["evidence"]) == 2
