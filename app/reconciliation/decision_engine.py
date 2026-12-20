"""Reject confirmed document mismatches; route uncertain evidence to review."""
from __future__ import annotations

from typing import Any

NEEDS_REVIEW = "needs_review"
READY_FOR_APPROVAL = "ready_for_approval"
REJECT = "reject"
DOCUMENT_CHECKS = {
    "header_agreement", "supplier_match", "po_reference_match",
    "unit_price_match", "quantity_match", "totals_recompute",
}


def decide(case_id: str, checks: list[dict[str, Any]]) -> dict[str, Any]:
    unresolved = [c for c in checks if c["status"] != "passed"]
    driving = [c for c in unresolved if c["status"] != "skipped"] or unresolved
    decision = READY_FOR_APPROVAL if checks and not unresolved else NEEDS_REVIEW
    if any(c["status"] == "failed" and (
        c.get("check") in DOCUMENT_CHECKS or
        (c.get("check") == "image_evidence_support" and c.get("comparisons", {}).get("package_capacity") == "failed")
    ) for c in driving):
        decision = REJECT

    return {
        "case_id": case_id,
        "decision": decision,
        "checks": checks,
        "evidence": [item for c in checks for item in c.get("evidence", [])],
        "review_reasons": [c["justification"] for c in driving] if checks else ["No checks were performed."],
        "decision_evidence": [item for c in driving for item in c.get("evidence", [])],
    }
