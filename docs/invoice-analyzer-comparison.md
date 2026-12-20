# Invoice confidence: prebuilt vs. custom analysers

**18 Dec 2026 | Azure Content Understanding | API 2025-11-01**  
All three analysers extracted the correct invoice ID, vendor name and grand total from the
same [clean invoice](../data/samples/clean_case/invoice.pdf). At the 70% review threshold used for this comparison (the pipeline's critical-field reference score is
now 60%, which gives the same counts),
**0 of 3** critical invoice fields passed with the prebuilt analyser, **2 of 3** with the
Experimental Custom Analyser and **3 of 3** with the Current Custom Analyser.

## Azure field confidence

Delta = Current Custom Analyser minus prebuilt, in percentage points (pp). A dash means no comparable score.
These are extraction confidence scores, not OCR scores or measured accuracy.

| Field | Prebuilt | Experimental Custom Analyser | Current Custom Analyser | Delta (pp) |
|---|---:|---:|---:|---:|
| **Invoice ID** | 31.6% | 80.8% | 90.4% | +58.8 |
| **Vendor name** | 23.4% | 34.4% | 78.4% | +55.0 |
| **Grand total** | 35.7% | 95.2% | 97.3% | +61.6 |
| Invoice date | 31.8% | - | 97.1% | +65.3 |
| PO reference | 34.1% | - | 90.4% | +56.3 |
| Vendor address | 31.6% | - | 90.1% | +58.5 |
| Customer name | 31.1% | - | 94.9% | +63.8 |
| Customer address | 34.1% | - | 89.2% | +55.1 |
| Invoice currency | - | 52.8% | 96.8% | - |
| Subtotal | - | - | 97.3% | - |
| Item description | 42.4% | - | 85.6% | +43.2 |
| Quantity | 31.8% | - | 66.7% | +34.9 |
| Quantity unit | 47.3% | - | 89.2% | +41.9 |
| Unit price | 49.6% | - | 88.3% | +38.7 |
| Line currency | - | - | 53.3% | - |
| Line total | 42.2% | - | 81.4% | +39.2 |
| CGST amount | 41.8% | - | 87.9% | +46.1 |
| SGST amount | 41.8% | - | 89.2% | +47.4 |

## Findings

- **Schema:** The [Experimental Custom Analyser](../app/extraction/schema/invoice_candidate.json) targeted four fields. The [Current Custom Analyser](../app/extraction/schema/invoice_full_candidate.json) covered 13 headers and eight line-item fields with explicit descriptions and separate tax components. Vendor confidence rose **44.0 pp** between the two.
- **Reconciliation:** The Current Custom Analyser matched the saved PO and receipt on price and quantity. The arithmetic passed: 16 x INR 125 + INR 180 CGST + INR 180 SGST = INR 2,360. The pipeline derived INR 360 tax; Azure did not score that sum. The analyser left the unstated amount due blank rather than copying the grand total.
- **Decision:** The PO vendor score (60.4%) is only just above the pipeline's current 60% reference score, so it passes only narrowly. Quantity (66.7%) and line currency (53.3%) also warrant testing. One invoice does not establish higher accuracy; validate more layouts and noisy scans before switching defaults.

**Historical saved results (18 Dec 2026):** [Current Custom Analyser capture: procurementInvoiceFull20261218](../output/Current%20Custom/clean_case.json). The Experimental Custom Analyser capture (`procurementInvoiceEval20261218`) and the comparison file are no longer saved; `output/` is git-ignored and local. The live analyzer is displayed as `CustomInvoiceAnalyser` in logs; its Azure ID remains `procurementInvoiceFull20261218`.
