# Accounts Payable Document & Image Review Agent

**Current scope:** per-case extraction (Content Understanding) + deterministic reconciliation +
standalone-image visual evidence (Azure AI Foundry vision-capable model) + a final
`ready_for_approval` / `needs_review` / `reject` decision with cited evidence. Upload/case
persistence (Blob Storage/DB), Search indexing, Content Understanding agentic mode, evaluation,
safety hardening, and operational hardening are still deferred — see
[docs/architecture.md](docs/architecture.md) for the design and the implemented flow. For setup and
run steps only, see [instructions.md](instructions.md).

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env   # then fill in the Azure credentials below
```

`.env` needs two separate Azure resources:

```
# Azure AI Content Understanding (structured document extraction)
CU_ENDPOINT=https://<your-resource-name>.cognitiveservices.azure.com
CU_API_KEY=<your-subscription-key>
CU_API_VERSION=2025-11-01

# Azure AI Foundry vision-capable chat model (standalone-image visual evidence only)
FOUNDRY_VISION_ENDPOINT=https://<your-foundry-resource-name>.openai.azure.com/openai/v1/responses
FOUNDRY_VISION_API_KEY=<your-foundry-api-key>
FOUNDRY_VISION_DEPLOYMENT=<your-vision-model-deployment-name>
```

Use the full Foundry Responses API URL, including any project path, without an `api-version` query parameter.
The client also accepts a resource root or an `/openai/v1` base URL.
The Foundry vision variables are only read for cases that include a standalone evidentiary image
(e.g. `clean_case/delivery_photo.png`); extraction-only runs don't need them.

## Sample cases

`data/samples/` holds one folder per case. Each folder bundles every file that belongs to that one
transaction (`case_id`), mirroring the Review Case concept in
[docs/architecture.md](docs/architecture.md). The cases are prepared by hand; there is no generator
script, and no case stores expected labels, so run `start_pipeline.py <case>` to see its decision.

| Case | Files |
|---|---|
| `clean_case` | `invoice.pdf`, `purchase_order.pdf`, `goods_receipt.pdf`, `delivery_photo.png` |
| `clear_case_images_based` | `invoice.pdf`, `purchase_order.pdf`, `goods_receipt.pdf`, `delivery_photo.png` |
| `image_mismatch` | `invoice.pdf`, `purchase_order.pdf`, `goods_receipt.pdf`, `delivery_photo.jpg` |
| `mismatch_case` | `invoice.pdf`, `purchase_order.pdf`, `goods_receipt.pdf`, `delivery_photo.png` |
| `noisy_case` | `invoice.pdf`, `purchase_order.pdf`, `goods_receipt.pdf`, `delivery_photo.png` |
| `noisy_case_complete` | `invoice.pdf`, `purchase_order.pdf`, `goods_receipt.pdf`, `delivery_photo.png` |
| `noisy_case_image` | `invoice.pdf`, `purchase_order.pdf`, `goods_receipt.pdf`, `delivery_photo.png` |

A case needs `invoice.pdf` (or an invoice photo named `invoice_noisy.jpg` / `invoice_photo.jpg`),
`purchase_order.pdf` and `goods_receipt.pdf`. Any other `.jpg`, `.jpeg` or `.png` is treated as a
standalone delivery photo. A case without an invoice ends as `needs_review`.

## Run extraction only, against the real Azure service

```powershell
.\.venv\Scripts\python.exe scripts\data_extraction.py
# or a single case:
.\.venv\Scripts\python.exe scripts\data_extraction.py clean_case
```

Calls the live Content Understanding resource and writes typed JSON results to
`data/extraction_results/<case>/` — useful for inspecting raw field extraction without running
reconciliation.

The JSON results include Markdown and normalized fields, including nested line items,
raw/normalized values, and service field confidence scores (`unavailable` when not supplied).
These results can contain the full document and sensitive data; control access to output files and
the console. Markdown and goods-receipt table cells do not have a score unless the service supplies
a corresponding field confidence.

## Run the full case pipeline (extraction → reconciliation → decision)

```powershell
.\.venv\Scripts\python.exe scripts\start_pipeline.py
# or a single case:
.\.venv\Scripts\python.exe scripts\start_pipeline.py clean_case
```

Calls `CustomInvoiceAnalyser` (Azure ID `procurementInvoiceFull20261218`) for the invoice,
`prebuilt-purchaseOrder` for the PO,
and `prebuilt-documentFields` for the goods receipt, then runs the deterministic reconciliation
checks. The custom invoice deployment must exist in the configured Content Understanding
resource. If all business checks pass, the standalone delivery photo is sent
to Foundry Vision even when extraction confidence is low. Each
successful case is saved to `output/<case>.json`, containing `documents` (only the fields
selected in `app/extraction/schema/extraction_profiles.json`, with values, original confidence,
cross-document validation where applicable, and line items), `decision`, `checks`, `review_reasons` and evidence. A missing
document appears as `null` in `documents`.

The terminal shows concise timestamped progress rather than JSON: invoice in purple, purchase
order in cyan, goods receipt in yellow, image analysis in blue, and extraction completion and
the saved filename in green. The decision is green for approval, yellow for review, or red for
rejection. Colors are only used on interactive terminals; set `NO_COLOR=1` to disable them.
After the summary, `Document check` lines list each of the six business checks and the
separate extraction confidence check, with reasons for failed or unavailable checks.
For each photo, `LLM checklist` lines show each model verdict (`CHECKED`, `FAIL`, `NEEDS REVIEW`
or `UNAVAILABLE`). Supplier and quantity reflect Python validation. Missing or invalid
verdicts are marked separately.
`FAIL` and `NEEDS REVIEW` lines include the model's observation or supporting evidence as a single-line reason.
Logs go to standard error. Failure reasons and service errors can contain document or image
details; protect captured logs as well as JSON results. Failures are logged and the command
exits nonzero. An existing result file from an earlier successful run is not updated when a
later run fails.

Each successful custom invoice response is also saved to
`output/Current Custom/<case>.json`, replacing that case's previous response. The regular
`output/<case>.json` contains the live pipeline result, including the custom analyzer ID and
confidence values. Logs are terminal output on standard error; they are not saved as a separate
log file. The custom response can contain full document text and sensitive values, so protect
it as well as the regular output.

For testing, append `--save-invoice-response` to also save the full final polling response
(including status and operation metadata) to `output/raw/<case>.<analyzer-id>.json`.
This is the same Azure request as the normal run.

## Cross-document confidence

Comparable headers include `matched_with`, `conflicting_with`, `validation_status` and
`eligible_for_corroborated_threshold`. Compare supplier names and PO numbers across the
three documents, invoice ID against the receipt's supplier invoice reference, and total
against the PO only with matching currencies. Text comparisons ignore case and extra
whitespace. A match is not a replacement confidence score or proof of correctness.

The five critical fields use 0.60 as the reference score. Below that score a field
can pass by corroboration only if a
different document agrees with confidence >= 0.60 and no comparable value conflicts.
The target must also have a valid format, source polygon and supporting text spans,
and complete OCR confidence coverage. `ocr_word_confidence_min` is the minimum word
score covering the non-space characters in those spans; it never replaces Azure's
`confidence`. Missing coverage or unsupported offsets produce `unavailable`.
Only the five critical fields require review for a numeric `ocr_word_confidence_min` below
0.70, even with high extraction confidence or corroboration. An unavailable OCR score
does not trigger this rule, but still cannot support below-threshold corroboration.
`source_grounded` checks source metadata and span text, not vendor-specific page layout.
`format_valid` checks identifier syntax, calendar dates, three-letter currency syntax
(not ISO registry membership), nonblank suppliers and finite totals where present.
Critical field `verdict` values are `passed`, `passed_by_corroboration` or `needs_review`.
Two weak readings cannot lower each other's thresholds. Missing values or scores still
require review. The confidence check's evidence lists the actual score and applied
threshold. These annotations do not replace the existing price, quantity, totals,
supplier, PO and image checks.

When the invoice lacks an explicit total tax, exactly one INR CGST and one INR SGST
component in `TaxDetails` can supply a derived total. `derived_from` records both
amounts; no field confidence is invented. Printed line amounts are checked against
quantity times price (with or without explicit line tax). Item matching prefers exact
descriptions, including full cells linked by span. It normalizes dash variants and spacing
around hyphens without changing the extracted values. A shorter description with a numeric
specification can also match a unique longer description that adds only repeated product
words or recognized packaging text. Product codes can disambiguate matches. Extra numbers,
unknown qualifiers and ambiguous matches do not qualify for this fallback. Receipts support
structured layout tables and Markdown pipe tables.

**Custom invoice analyzers:** [invoice_full_candidate.json](app/extraction/schema/invoice_full_candidate.json)
defines the live analyzer shown in logs as `CustomInvoiceAnalyser`. Its Azure deployment ID is
`procurementInvoiceFull20261218`; this exact deployment must exist in the configured Content
Understanding resource. It uses
`gpt-6-sol` and
`text-embedding-3-large`. Other resources need corresponding model deployments.
Its nested amounts, tax details and line items follow the invoice field mappings.
[invoice_candidate.json](app/extraction/schema/invoice_candidate.json) and the
`procurementInvoiceEval20261218` deployment remain available for experimental evaluation.

## Run the unit tests (no Azure calls)

```powershell
.\.venv\Scripts\python.exe -m pytest tests\ -v
```

All tests use fake/mocked HTTP clients — no real Azure resource or network access is required
to validate the extraction, reconciliation, vision-client, and decision-engine logic.

## Project layout (current scope)

```
app/
├── config.py                        # loads CU + Foundry vision config from .env
├── clients/
│   ├── content_understanding_client.py   # analyzeBinary + poll REST client
│   └── foundry_vision_client.py          # Responses API client (image input)
├── extraction/
│   ├── schema/
│   │   ├── field_schemas.json       # analyzer IDs and source-field mappings
│   │   └── extraction_profiles.json # fields included in application output
│   ├── field_schemas.py             # loads and validates extraction configuration
│   ├── common.py                    # evidence-record normalization shared by all pipelines
│   ├── invoice.py                   # CustomInvoiceAnalyser (Azure ID: procurementInvoiceFull20261218)
│   ├── purchase_order.py            # prebuilt-purchaseOrder
│   ├── goods_receipt.py             # prebuilt-documentFields + markdown table parsing
│   └── image_extractor.py           # routes standalone images to the above by hint
├── vision/
│   ├── checklist.json               # delivery-photo checklist questions and policies
│   └── image_evidence.py            # compares photos with reconciled products, quantities and supplier
├── reconciliation/
│   ├── checks.py                    # deterministic supplier/PO/quantity/price/totals/confidence checks
│   ├── confidence.py                # critical-field annotations and cross-document corroboration
│   └── decision_engine.py           # ready_for_approval / needs_review / reject
└── pipeline/
    └── run_case.py                  # orchestrates one case end-to-end
scripts/
├── data_extraction.py               # extraction only
└── start_pipeline.py                # full pipeline: extraction -> reconciliation -> decision
tests/                                # unit tests (mocked HTTP, no Azure access required)
data/samples/                         # one folder per case (invoice, PO, goods receipt, photo)
docs/                                 # requirements, architecture (incl. implemented-flow diagrams),
                                      # decision parameters, analyzer comparison, blob-storage-plan
```

## How the decision is made

1. **Extraction** (`app/extraction/`): every document in a case is sent to Content Understanding.
   Every field keeps a `source` (analyzer id/version + grounding region) and a `field_confidence` —
   never conflated with OCR word confidence or a "correctness" verdict, which only a deterministic
   check can set.
2. **Reconciliation** (`app/reconciliation/checks.py`): pure-Python, deterministic comparisons —
   supplier match, PO reference match, unit price match, quantity match (invoice vs. PO vs. goods
   receipt — this is what catches partial deliveries), totals recompute (line items × price vs.
   stated subtotal/tax/total), and an extraction-confidence check (catches the noisy-photo case
   even when the underlying numbers would otherwise reconcile).
3. **Delivery photo** (`app/vision/image_evidence.py`): after three-way business reconciliation,
   Foundry receives each photo with the [checklist](app/vision/checklist.json), supplier and
   reconciled line descriptions, quantities and units. It inspects visible evidence before
   comparing it with those expectations. Checks cover supplier, product, quantity, damage,
   packaging, moisture, tampering, label readability, courier and image quality.
   Absence of visible physical damage and adequate image quality must pass on every
   photo (`required`). The model must distinguish handheld objects, normal folds and wrap
   reflections from defects and cite visible evidence for each failure. Ambiguous physical
   damage requires review rather than a confirmed failure.
   Product identity is optional unless there is a clear contradiction;
   generic closed boxes and ambiguous packaging labels do not establish the contents.
   Supplier, quantity, packaging integrity, moisture and tampering
   block approval on clear failure (`on_failure`). Photo quantity is judged approximately
   against the invoice, without a fixed tolerance: small differences are ignored, clear
   substantial differences require review, and an unassessable view is unavailable.
   A separate `package_capacity` check compares visible parcel size with the expected load.
   A clear physical contradiction can reject a single-photo, single-line box/carton delivery
   when the outer package count is fully visible and below the expected count. Count alone
   is insufficient. Ambiguous scale, partial views or conflicting multi-view evidence require review.
   The visual judgment is not an exact count. A matching short supplier name is
   acceptable, missing branding is optional, and different supplier branding requires review.
   Labels and courier are informational.
   The model must answer each non-informational question, using `unavailable` for absent
   evidence. Missing or malformed required responses trigger review.
   Counts from different views are never added. Each photo's evidence retains the expected
   values, model observations and verdicts, validated comparisons and any validation issues.
4. **Decision** (`app/reconciliation/decision_engine.py`): `ready_for_approval` requires all
   business, critical-field and photo checks to pass. A failed document business check triggers
   `reject` even if extraction confidence fails. Otherwise unresolved checks mean `needs_review`.
   `review_reasons` and `decision_evidence` retain all reasons and evidence for both outcomes.

Every check and every decision carries its cited evidence (source file, field, extracted value,
analyzer id/version, and grounding region where available) in the final JSON — see
`output/<case>.json` after running the pipeline.

## Design notes / scope boundaries

- **Analyzer mappings** live in [app/extraction/schema/field_schemas.json](app/extraction/schema/field_schemas.json):
  analyzer IDs, source-field paths, and goods-receipt aliases.
- **Application output selections** live in [app/extraction/schema/extraction_profiles.json](app/extraction/schema/extraction_profiles.json).
  Edit its `fields` and `line_item_fields` lists to choose which mapped values appear in each document's
  `typed` output. The full analyzer result and normalized `fields` remain available for evidence and
  reconciliation. Profiles are checked against the analyzer mappings when the extraction modules load.
- There is no Content Understanding analyzer for warehouse goods receipts (`prebuilt-receipt` is
  for retail sales receipts). The goods-receipt pipeline combines `prebuilt-documentFields`
  (key-value discovery) with structured and Markdown table parsing, and is flagged as the pipeline most likely
  to need refinement against real documents.
- Standalone images that **are** the invoice (e.g. `invoice_noisy.jpg`) go through the same
  Content Understanding document pipeline as a PDF invoice — never Azure AI Vision, and never
  routed by handwritten-vs-printed. Only a standalone image that is *not* itself a document (e.g.
  a delivery photo) goes to the Foundry vision model, and only for visual observations — see
  [docs/architecture.md](docs/architecture.md) §3.1/§4.1 for why.
- Not yet implemented: case/file persistence (Blob Storage + DB; the Blob input/output design is in
  [docs/blob-storage-plan.md](docs/blob-storage-plan.md)),
  Azure AI Search indexing, Content Understanding agentic mode, the Foundry orchestration agent,
  the evaluation suite, and safety/operational hardening — see
  [docs/architecture.md](docs/architecture.md) §6-§10 for the planned design.
