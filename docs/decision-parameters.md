# Invoice reconciliation: decision parameters

The [decision engine](../app/reconciliation/decision_engine.py) prioritizes document mismatches
over low confidence. **The point weights below are a proposed scoring model and are not implemented:
the code applies only the decision rules in the second table.**

## Two separate measures

- **Extraction confidence:** Keep Azure's original field scores. Critical fields use a 60% review
  reference score. Below it, require valid format, grounding, complete OCR coverage and independent
  agreement at or above 60% with no conflicts.
  For critical fields only, a numeric minimum OCR word score below 70% always requires
  review. Missing OCR scores do not independently trigger review. Review does not prevent photo analysis.
- **Business validation score:** Add the points for passed checks. Failed, unavailable or skipped
  checks earn zero points. Report their statuses separately so missing evidence is not mistaken
  for a confirmed discrepancy. The score explains the result; it cannot override a failed check.

| Decision parameter | Points | What to verify |
|---|---:|---|
| Supplier match | 15 | Invoice and purchase order (PO) identify the same supplier. |
| PO reference | 15 | Invoice PO reference matches the supplied PO number. |
| Product match | 20 | Each invoiced product matches an unambiguous PO and goods receipt line. |
| Quantity match | 15 | Invoiced, ordered and received quantities agree in compatible units. |
| Unit price match | 10 | Invoice and PO unit prices agree within 0.01 currency units. |
| Mathematical reconciliation | 15 | Verify quantity x price, line amounts, subtotal and subtotal + tax against the invoice total. |
| Image evidence | 10 | Every photo must show no visible damage and have adequate quality. Unverified product identity is non-blocking, but a clear product contradiction or substantial visual quantity difference requires review. Clear supplier, packaging, moisture or tampering failures also require review. See the [visual checklist](../app/vision/checklist.json). |
| **Total** | **100** | |

## Decision rules

| Decision | Condition |
|---|---|
| `ready_for_approval` | Extraction confidence passes and all mandatory checks pass. |
| `needs_review` | No document mismatch, but extraction confidence, missing or unclear evidence, or image issues prevent approval. |
| `reject` | Any failed header agreement, supplier, PO reference, unit price, quantity or arithmetic check, regardless of confidence. A clear [package capacity contradiction](../README.md) also rejects. Include all reasons and evidence. |

**Example:** If the PO lists copier paper but the invoice lists toner, the product check earns
0/20. Even if every other check passes, **80/100 still requires review**. If the mismatch
prevents price or quantity comparisons, mark those checks unavailable rather than passed.

**Implementation note:** The [current pipeline](../app/pipeline/run_case.py) matches products
within price and quantity checks, not as a separate check. It sends photos to Foundry Vision
only after all three-way business checks pass, independently of extraction confidence.
