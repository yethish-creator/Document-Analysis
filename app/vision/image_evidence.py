"""Compare independently observed delivery evidence with reconciled document lines."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.reconciliation.checks import FAILED, PASSED, UNAVAILABLE, description_keys, match_items, normalized_unit
from app.reconciliation.confidence import normalize_text
from app.reconciliation.decision_engine import NEEDS_REVIEW

SKIPPED = "skipped"
CHECK_NAME = "image_evidence_support"
CHECKLIST = json.loads(Path(__file__).with_name("checklist.json").read_text(encoding="utf-8"))
_POLICIES = {check["id"]: check["policy"] for check in CHECKLIST}
if not set(_POLICIES.values()) <= {"required", "on_failure", "informational"}:
    raise ValueError("Unknown delivery checklist policy")
# An ambiguous (needs_review) verdict on these checks must stop approval, not just a clear failure.
_REVIEW_BLOCKING = {"quantity", "package_capacity", "packaging_integrity", "moisture", "tampering"}
_PACKAGING = {"industrial", "shipping", "box", "boxes", "carton", "cartons", "package", "packaging",
              "pallet", "pallets", "item", "items", "product", "products", "pack", "packs"}


def skipped_image_check(reason: str) -> dict[str, Any]:
    return {"check": CHECK_NAME, "status": SKIPPED, "justification": reason, "evidence": []}


def _words(text: Any) -> tuple[str, ...]:
    return tuple(re.findall(r"[^\W_]+", normalize_text(text) or ""))


def _combined_status(statuses: set[str]) -> str:
    if FAILED in statuses:
        return FAILED
    if NEEDS_REVIEW in statuses:
        return NEEDS_REVIEW
    return PASSED if statuses == {PASSED} else UNAVAILABLE


def delivery_expectations(invoice: dict, po: dict, receipt: dict) -> dict:
    items = invoice["typed"]["line_items"]
    lines = []
    for item, order, received in zip(items, match_items(items, po), match_items(items, receipt)):
        if not order or not received:
            raise ValueError("Delivery checklist requires reconciled document lines")
        units = {normalized_unit(value) for value in (
            item.get("quantity_unit"), order.get("quantity_unit"), received.get("unit")
        ) if value}
        lines.append({
            "description": item["description"],
            "quantity": item["quantity"],
            "unit": next(iter(units)) if len(units) == 1 else None,
        })
    return {"supplier": invoice["typed"]["vendor_name"], "lines": lines}


def delivery_questions(expected: dict) -> list[dict[str, str]]:
    lines = expected["lines"]
    values = {
        "supplier": json.dumps(expected["supplier"]),
        "products": ", ".join(json.dumps(line["description"]) for line in lines),
        "quantities": "; ".join(
            f'{line["quantity"]} {line["unit"] or "(unit unknown)"} of {json.dumps(line["description"])}'
            for line in lines
        ),
    }
    return [{"id": check["id"], "question": check["question"].format(**values)} for check in CHECKLIST]


def _quantity_comparison(products: list, lines: list, verdict: str) -> str:
    if not lines or len(products) != len(lines):
        return UNAVAILABLE
    for product, line in zip(products, lines):
        unit = product.get("unit")
        if not isinstance(unit, str) or not line["unit"] or normalized_unit(unit) != line["unit"]:
            return UNAVAILABLE
    return NEEDS_REVIEW if verdict == FAILED else verdict


def _check_photo(name: str, observation: dict, expected: dict, *, single_photo: bool) -> dict:
    rows = observation.get("checks")
    products = observation.get("product_list")
    comparisons = {}
    issues = []
    known = _POLICIES.keys()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or row["id"] not in known:
            issues.append("unknown checklist entry")
            continue
        key = row["id"]
        status = row.get("status")
        if (key in comparisons or status not in (PASSED, FAILED, NEEDS_REVIEW, UNAVAILABLE)
                or not isinstance(row.get("evidence"), str) or not row["evidence"].strip()
                or (status == PASSED and (not isinstance(row.get("observed"), str) or not row["observed"].strip()))):
            issues.append(f"invalid or duplicate {key}")
            status = NEEDS_REVIEW
        comparisons[key] = status
    for key in sorted(known - comparisons.keys()):
        comparisons[key] = UNAVAILABLE
        if _POLICIES[key] != "informational":
            issues.append(f"missing {key}")

    supplier = observation.get("company_name")
    if comparisons["supplier"] in (PASSED, NEEDS_REVIEW):
        brand = _words(supplier) if isinstance(supplier, str) else ()
        vendor = _words(expected["supplier"])
        if not brand:
            comparisons["supplier"] = UNAVAILABLE
        elif brand == vendor[:len(brand)]:
            comparisons["supplier"] = PASSED
        else:
            comparisons["supplier"] = NEEDS_REVIEW
            issues.append("different supplier branding requires verification")
    if not isinstance(products, list) or not all(isinstance(p, dict) for p in products):
        products = []
        issues.append("invalid product_list")
    descriptions = [_words(p["description"]) for p in products if isinstance(p.get("description"), str)]
    if comparisons["product"] == PASSED and (
        not products or len(products) != len(expected["lines"]) or len(set(descriptions)) != len(products)
        or any(not any(word not in _PACKAGING and not word.isdigit() for word in name) for name in descriptions)
    ):
        comparisons["product"] = UNAVAILABLE
    if comparisons["quantity"] in (PASSED, NEEDS_REVIEW, FAILED):
        comparisons["quantity"] = _quantity_comparison(products, expected["lines"], comparisons["quantity"])
    if comparisons["package_capacity"] == FAILED:
        lines = expected["lines"]
        if (not single_photo or issues or comparisons["image_quality"] != PASSED
                or len(lines) != 1 or lines[0]["unit"] not in ("boxes", "cartons")
                or len(products) != 1 or type(products[0].get("item_count")) is not int
                or products[0].get("full_count_visible") is not True
                or normalized_unit(products[0].get("unit")) not in ("boxes", "cartons")
                or not 0 < products[0]["item_count"] < lines[0]["quantity"]):
            comparisons["package_capacity"] = NEEDS_REVIEW
    blocking = {
        key: status for key, status in comparisons.items()
        if _POLICIES[key] == "required" or (_POLICIES[key] == "on_failure" and status == FAILED)
        or (key in _REVIEW_BLOCKING and status == NEEDS_REVIEW)
    }
    statuses = set(blocking.values())
    if issues:
        statuses.add(NEEDS_REVIEW)
    summary = [f"{key}={value}" for key, value in blocking.items() if value != PASSED]
    if comparisons["package_capacity"] == FAILED:
        summary.append(next(row["evidence"] for row in rows if row["id"] == "package_capacity"))
    return {
        "check": CHECK_NAME, "status": _combined_status(statuses), "comparisons": comparisons,
        "justification": "Delivery photo: " + (", ".join(summary + issues) or "mandatory checks passed"),
        "evidence": [{"source_file": name, "field": "visual_observation", "value": observation,
                      "expected": expected, "comparisons": comparisons, "validation_issues": issues,
                      "analyzer_id": "foundry-vision-model", "analyzer_version": None, "region": None}],
    }


def _compare_lines(invoice: dict, po: dict | None, receipt: dict | None, observation: dict) -> tuple[str, str]:
    items = invoice["typed"].get("line_items") or []
    products = observation.get("product_list")
    if not items or not isinstance(products, list) or not products:
        return UNAVAILABLE, UNAVAILABLE

    visible = []
    for product in products:
        # Older captures provide only an aggregate count, usable for a single product.
        if isinstance(product, str):
            product = {
                "description": product,
                "item_count": observation.get("item_count") if len(products) == 1 else None,
                "unit": observation.get("item_unit"),
            }
        if not isinstance(product, dict):
            return UNAVAILABLE, UNAVAILABLE
        name = _words(product.get("description"))
        if not any(word not in _PACKAGING and not word.isdigit() for word in name):
            return UNAVAILABLE, UNAVAILABLE
        visible.append((name, product))

    quantity = PASSED
    used = set()
    for line, ordered, received in zip(items, match_items(items, po), match_items(items, receipt)):
        if not ordered or not received:
            return UNAVAILABLE, UNAVAILABLE
        names = {_words(key) for row in (line, ordered, received) for key in description_keys(row)}
        matches = [i for i, (name, _) in enumerate(visible) if name in names]
        if not matches:
            return FAILED, UNAVAILABLE
        if len(matches) != 1 or matches[0] in used:
            return UNAVAILABLE, UNAVAILABLE
        used.add(matches[0])
        product = visible[matches[0]][1]
        count = product.get("item_count")
        unit = normalized_unit(product.get("unit"))
        units = {normalized_unit(value) for value in (
            line.get("quantity_unit"), ordered.get("quantity_unit"), received.get("unit")
        ) if value}
        expected = (line.get("quantity"), ordered.get("quantity"), received.get("received_quantity"))
        if (type(count) is not int or count <= 0 or not unit or units != {unit}
                or any(type(value) not in (float, int) for value in expected)):
            if quantity != FAILED:
                quantity = UNAVAILABLE
        elif any(count != value for value in expected):
            quantity = FAILED
    if len(used) != len(visible):
        return FAILED, UNAVAILABLE
    return PASSED, quantity


def check_image_evidence(
    invoice_result: dict, visual_observation: dict[str, Any] | None, *,
    po_result: dict | None = None, gr_result: dict | None = None, image_file_name: str | None = None,
) -> dict[str, Any]:
    comparisons = {"product": UNAVAILABLE, "quantity": UNAVAILABLE, "supplier": UNAVAILABLE}
    evidence = []
    reason = "No standalone image evidence was supplied for this case."
    if visual_observation is not None:
        evidence.append({
            "source_file": image_file_name or "standalone_image", "field": "visual_observation",
            "value": visual_observation, "analyzer_id": "foundry-vision-model",
            "analyzer_version": None, "region": None, "comparisons": comparisons,
        })
        quality = visual_observation.get("quality_flag")
        reason = f"Image quality is not clear ({quality}); visual comparisons unavailable."
        if quality == "clear":
            supplier = _words(visual_observation.get("company_name"))
            invoice_vendor = _words(invoice_result["typed"].get("vendor_name"))
            po_vendor = _words(po_result["typed"].get("vendor_name")) if po_result else ()
            receipt_vendor = _words(gr_result["typed"].get("supplier")) if gr_result else ()
            if supplier and invoice_vendor and po_vendor and gr_result:
                vendors = {invoice_vendor, po_vendor}
                if receipt_vendor:
                    vendors.add(receipt_vendor)
                comparisons["supplier"] = PASSED if vendors == {supplier} else FAILED
            comparisons["product"], comparisons["quantity"] = _compare_lines(
                invoice_result, po_result, gr_result, visual_observation
            )
            reason = "Delivery photo: " + ", ".join(f"{key}={value}" for key, value in comparisons.items())

    return {"check": CHECK_NAME, "status": _combined_status(set(comparisons.values())), "justification": reason,
            "comparisons": comparisons, "evidence": evidence}


def check_images_evidence(
    invoice_result: dict, observations: list[tuple[str, dict[str, Any]]], *,
    po_result: dict | None = None, gr_result: dict | None = None,
    expected: dict | None = None,
) -> dict[str, Any]:
    """Require each photo to support the delivery; never add counts across views."""
    if not observations:
        return check_image_evidence(invoice_result, None)
    results = [
        _check_photo(name, observation, expected, single_photo=len(observations) == 1) if expected is not None else
        check_image_evidence(invoice_result, observation, image_file_name=name,
                             po_result=po_result, gr_result=gr_result)
        for name, observation in observations
    ]
    if len(results) == 1:
        return results[0]
    comparisons = {
        key: _combined_status({result["comparisons"][key] for result in results})
        for key in results[0]["comparisons"]
    }
    return {
        "check": CHECK_NAME,
        "status": _combined_status({result["status"] for result in results}),
        "comparisons": comparisons,
        "justification": " | ".join(f"{name}: {result['justification']}" for (name, _), result in zip(observations, results)),
        "evidence": [item for result in results for item in result["evidence"]],
    }
