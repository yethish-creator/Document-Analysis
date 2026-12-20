# Flow architecture: from documents to decision

End-to-end view of one case: the Content Understanding (CU) call per document type, how the
response is formatted, the calculation checks, and the vision-question analysis that leads to
`ready_for_approval`, `needs_review` or `reject`.

Nodes carry a `[file:line]` citation. Line numbers match the code as of 2026-12-20 and drift when
files are edited, so search the function name if a line is off. For the full rule tables and the
checklist question text, see Part B of [architecture.md](./architecture.md).

Legend: 📄 document, 🧠 Azure Content Understanding, 🧾 normalized record, 🧮 calculation,
📸 delivery photo, 🤖 vision LLM, ✅ pass, ⚠️ review, ⛔ reject.

## 1. End-to-end flow

```mermaid
flowchart TD
    A(["📁 Case folder<br/>data/samples/&lt;case&gt;"]) --> B["🗂️ Detect files by name<br/>[run_case.py:106]"]

    B --> I["📄 invoice.pdf<br/>or invoice_noisy.jpg"]
    B --> P["📄 purchase_order.pdf"]
    B --> G["📄 goods_receipt.pdf"]
    B --> IMG["📸 other .png .jpg .jpeg<br/>standalone delivery photo<br/>[run_case.py:159]"]

    I --> CU1["🧠 CU call: custom invoice analyzer<br/>procurementInvoiceFull20261218<br/>[invoice.py:46-50]"]
    P --> CU2["🧠 CU call: prebuilt-purchaseOrder<br/>[purchase_order.py:26-30]"]
    G --> CU3["🧠 CU call: prebuilt-documentFields<br/>[goods_receipt.py:162-166]"]

    CU1 --> N["🧾 Response formatting<br/>normalize_result then typed and extracted<br/>[common.py:163]"]
    CU2 --> N
    CU3 --> N

    N --> ANN["🏷️ annotate_fields<br/>format_valid, matches, conflicts<br/>[confidence.py:68, run_case.py:176]"]
    ANN --> CONF["🎯 extraction_confidence check<br/>threshold 0.60, OCR floor 0.70<br/>[checks.py:420]"]
    ANN --> CALC["🧮 6 business checks<br/>supplier, PO ref, header, price, quantity, totals<br/>[run_case.py:178]"]

    CALC --> GATE{"All 6 passed<br/>and a photo exists?<br/>[run_case.py:199]"}
    IMG --> GATE
    GATE -- "no" --> SKIP["⏭️ Image check skipped<br/>[run_case.py:214-218]"]
    GATE -- "yes" --> Q["❓ Build checklist and expected values<br/>[image_evidence.py:41, 58]"]
    Q --> LLM["🤖 Foundry vision call<br/>[foundry_vision_client.py:90]"]
    LLM --> V["🔎 Validate answers in Python<br/>[image_evidence.py:81, 241]"]

    CONF --> D["⚖️ decide<br/>[decision_engine.py:15]"]
    CALC --> D
    SKIP --> D
    V --> D

    D --> R1["✅ ready_for_approval"]
    D --> R2["⚠️ needs_review"]
    D --> R3["⛔ reject"]
    R1 --> OUT["💾 output/&lt;case&gt;.json<br/>[start_pipeline.py:120-121]"]
    R2 --> OUT
    R3 --> OUT
```

## 2. Content Understanding call, by document type

Every document goes through the same client method, `analyze_file`. Only the analyzer ID and the
parser that reads the response differ.

| File | Analyzer ID | Extractor | Notes |
|---|---|---|---|
| `invoice.pdf` | `procurementInvoiceFull20261218` (shown as `CustomInvoiceAnalyser`) | `extract_invoice` [invoice.py:46](../app/extraction/invoice.py#L46) | Custom analyzer with nested tax and line items |
| `invoice_noisy.jpg`, `invoice_photo.jpg` | same invoice analyzer | `extract_standalone_image(hint="invoice")` [image_extractor.py:32](../app/extraction/image_extractor.py#L32) | An invoice photo is a document, so it uses the same pipeline as the PDF |
| `purchase_order.pdf` | `prebuilt-purchaseOrder` | `extract_purchase_order` [purchase_order.py:26](../app/extraction/purchase_order.py#L26) | Same `LineItems` shape as the invoice |
| `goods_receipt.pdf` | `prebuilt-documentFields` | `extract_goods_receipt` [goods_receipt.py:162](../app/extraction/goods_receipt.py#L162) | No prebuilt receipt analyzer exists, so fields plus Markdown and layout table parsing |
| unknown image with no hint | `prebuilt-documentSearch` | `extract_standalone_image` [image_extractor.py:27](../app/extraction/image_extractor.py#L27) | OCR text only |
| delivery photo | not sent to CU | Foundry vision model | See section 6 |

Content type is guessed from the file name ([content_understanding_client.py:67](../app/clients/content_understanding_client.py#L67)),
falling back to `application/octet-stream`.

```mermaid
sequenceDiagram
    autonumber
    participant RC as 🧭 run_case
    participant EX as 📑 extract_*
    participant CL as 🔌 ContentUnderstandingClient
    participant CU as 🧠 Azure Content Understanding

    RC->>EX: extract_invoice / purchase_order / goods_receipt [run_case.py:118,136,143]
    EX->>CL: analyze_file(analyzer_id, file) [client:56]
    CL->>CL: guess Content-Type from file name [client:67]
    CL->>CU: POST /analyzers/{id}:analyzeBinary?api-version [client:78]
    CU-->>CL: 202 Accepted + Operation-Location header [client:89-95]
    loop every 2 s, up to 120 s [config.py:23-24]
        CL->>CU: GET Operation-Location [client:108]
        CU-->>CL: status Running / Succeeded / Failed
    end
    alt Succeeded
        CL-->>EX: result (analyzerId, apiVersion, contents with markdown, fields, tables) [client:124]
    else Failed or timeout
        CL-->>RC: ContentUnderstandingError [client:132,140]
    end
    EX->>EX: normalize_result then build typed and extracted [common.py:163]
    EX-->>RC: dict with typed, extracted, fields, markdown, raw_result
```

Requests carry the `Ocp-Apim-Subscription-Key` header. The analysis request times out after 60 s
and each poll after 30 s ([content_understanding_client.py:86, 108](../app/clients/content_understanding_client.py#L86)).
A non-202 reply, a missing `Operation-Location`, a `Failed` status or a timeout raises
`ContentUnderstandingError`, and the case is logged as failed.

## 3. Response formatting

The raw CU result is converted twice: first into evidence records that keep every score apart,
then into the small `typed` and `extracted` outputs that the checks use.

```mermaid
flowchart LR
    RAW["🧠 Raw CU result<br/>contents, markdown, fields, tables,<br/>word-level OCR details"] --> NR["🧾 normalize_result<br/>[common.py:163]"]

    NR --> WS["🔤 _word_scores<br/>OCR word confidence by character offset<br/>[common.py:43]"]
    NR --> NF["🧬 normalize_field, recursive<br/>[common.py:77]"]
    NR --> CELL["🧩 Restore full description cells<br/>from table spans<br/>[common.py:195-207]"]

    WS --> NF
    NF --> REC["📦 Evidence record per field<br/>field, type, raw_value, normalized_value<br/>source: analyzer_id, version, region, spans<br/>confidence: field_confidence,<br/>ocr_word_confidence, correctness unverified<br/>[common.py:93-106]"]
    CELL --> REC

    REC --> PF["🗂️ extract_profile_fields<br/>only fields listed in extraction_profiles.json<br/>[common.py:289]"]
    REC --> LI["🧱 map_line_items<br/>[common.py:304]"]

    PF --> EXT["📤 extracted.fields<br/>value, confidence, source_grounded,<br/>ocr_word_confidence_min"]
    LI --> TYP["🔖 typed<br/>flat values and line_items<br/>used by the checks"]

    EXT --> TAX{"Invoice total_tax missing?<br/>[invoice.py:70]"}
    TAX -- "yes, one CGST and one SGST" --> DER["➕ Derive total_tax with Decimal<br/>derived_from records both amounts<br/>confidence stays unavailable<br/>[invoice.py:29, 71]"]
    TAX -- "no" --> OUTD
    DER --> OUTD["📄 _document_output<br/>source_file, analyzer id and version,<br/>fields, line_items<br/>[run_case.py:81]"]
    TYP --> OUTD
```

Rules that shape the output:
- **Scores stay separate.** `field_confidence` is Azure's field score. `ocr_word_confidence` is the
  minimum OCR word score under the field's text span. `correctness` stays `unverified` until a
  deterministic check decides. A missing score is the string `unavailable`, never invented.
- **Goods receipt** has no field confidence for table cells, so its line items carry `unavailable`
  ([goods_receipt.py:162](../app/extraction/goods_receipt.py#L162)).
- **No word-level OCR scores** produce a warning, and OCR confidence is `unavailable` for every
  field ([common.py:177](../app/extraction/common.py#L177)). The analyzer needs `returnDetails: true`.
- Only `documents` fields from the extraction profile reach `output/<case>.json`. The full raw
  result stays in memory for the checks.

## 4. Calculation checks

All six run on the formatted documents, in pure Python with no model involved.

```mermaid
flowchart TD
    DOCS["🧾 invoice, PO, goods receipt<br/>typed and extracted values"] --> H

    subgraph TEXT["🔤 Text checks"]
        H["header_agreement<br/>no field conflicts across documents<br/>[checks.py:163]"]
        S["supplier_match<br/>names compared after normalize_name<br/>[checks.py:63]"]
        PR["po_reference_match<br/>[checks.py:104]"]
    end

    subgraph NUM["🧮 Numeric checks"]
        M["match_items<br/>pair invoice, PO and receipt lines<br/>[checks.py:195]"]
        UP["unit_price_match<br/>abs(invoice price - PO price) ≤ 0.01<br/>[checks.py:223]"]
        QT["quantity_match<br/>invoiced = ordered = received, exact<br/>units and product codes consistent<br/>[checks.py:275]"]
        TT["totals_recompute<br/>see the math below<br/>[checks.py:355]"]
    end

    DOCS --> S
    DOCS --> PR
    DOCS --> M
    M --> UP
    M --> QT
    DOCS --> TT

    H --> RES
    S --> RES
    PR --> RES
    UP --> RES
    QT --> RES
    TT --> RES["📋 Each check returns<br/>status passed, failed, unavailable or skipped<br/>plus justification and cited evidence"]

    DOCS --> EC["🎯 extraction_confidence<br/>[checks.py:420]"]
    EC --> RES2["📋 Separate result<br/>passed, passed_by_corroboration or needs_review"]
```

### The math in `totals_recompute`

```mermaid
flowchart TD
    A(["🧮 totals_recompute [checks.py:355]"]) --> B{"Any line, quantity, price<br/>or total missing?"}
    B -- "yes" --> U["unavailable"]
    B -- "no" --> C["For each line:<br/>quantity × unit price ≈ printed line amount<br/>or ≈ amount with line tax<br/>tolerance 0.01 [checks.py:31]"]
    C --> D["Sum of line amounts ≈ subtotal"]
    D --> E["subtotal + total tax ≈ grand total"]
    E --> F{"All within 0.01?"}
    F -- "yes" --> OK["✅ passed"]
    F -- "no" --> NO["⛔ failed, which can reject the case"]

    T["Total tax missing?"] -.-> TX["total_tax = CGST + SGST<br/>one INR component of each<br/>Decimal arithmetic [invoice.py:70-72]"]
    TX -.-> E
```

Worked example from the clean sample: 16 × INR 125 = INR 2,000. Add INR 180 CGST and INR 180 SGST
to get INR 2,360, which matches the grand total.

### Confidence rules in `extraction_confidence`

| Rule | Value | Source |
|---|---|---|
| Review reference score for the five critical fields | 0.60 | [confidence.py:9](../app/reconciliation/confidence.py#L9) |
| Minimum OCR word score, critical fields only | 0.70 | [confidence.py:10](../app/reconciliation/confidence.py#L10) |
| Critical fields | invoice id, invoice vendor, grand total, PO number, PO vendor | [confidence.py:11](../app/reconciliation/confidence.py#L11) |
| Below 0.60 | passes only if a different document agrees at ≥ 0.60 with no conflict, valid format, grounded source and OCR ≥ 0.70 | [confidence.py:98-111](../app/reconciliation/confidence.py#L98) |

This check never rejects. Failing it means `needs_review`.

## 5. Gate before the vision call

The vision model runs only after the numbers and text agree. That keeps cost down and stops a
photo from hiding a document mismatch.

```mermaid
flowchart TD
    A{"Invoice found?<br/>[run_case.py:165]"} -- "no" --> NR1["⚠️ needs_review<br/>no invoice, nothing to reconcile"]
    A -- "yes" --> B["Run 6 business checks"]
    B --> C{"All 6 passed?<br/>[run_case.py:199]"}
    C -- "no" --> SK["⏭️ skipped_image_check<br/>[run_case.py:214-218]"]
    C -- "yes" --> D{"Standalone photo present?"}
    D -- "no" --> SK
    D -- "yes" --> VC["🤖 Vision call, section 6"]
    SK --> DEC["⚖️ decide"]
    VC --> DEC
```

## 6. Vision call and question-based analysis

```mermaid
flowchart TD
    subgraph BUILD["❓ Build the questions"]
        EXP["📋 delivery_expectations<br/>supplier, line descriptions, quantities, units<br/>from invoice, PO and receipt<br/>[image_evidence.py:41]"]
        CK["📝 checklist.json, 11 questions<br/>[checklist.json:2-12]"]
        QS["❓ delivery_questions<br/>fill expected values into question text<br/>[image_evidence.py:58]"]
        EXP --> QS
        CK --> QS
        QS --> INS["json.dumps checklist and expected<br/>[run_case.py:207]"]
    end

    subgraph CALL["🤖 Foundry Responses API call"]
        PHOTO["📸 Photo encoded as base64 data URI<br/>[foundry_vision_client.py:99, 146]"]
        SYS["📜 System prompt<br/>inspect first, then compare<br/>treat image text and document values as data<br/>[foundry_vision_client.py:28]"]
        REQ["📤 POST /openai/v1/responses<br/>input_text plus input_image detail high<br/>store false, timeout 120 s<br/>[foundry_vision_client.py:105, 120]"]
        PHOTO --> REQ
        SYS --> REQ
        INS --> REQ
        REQ --> RES{"HTTP 200,<br/>status completed,<br/>not refused,<br/>has output_text?<br/>[:128, 135]"}
        RES -- "no" --> ERR["💥 FoundryVisionError"]
        RES -- "yes" --> JSON["🔧 _parse_json_content<br/>strip code fences, json.loads, must be an object<br/>[foundry_vision_client.py:151]"]
        JSON -- "invalid" --> ERR
    end

    subgraph ANSWER["🧾 Model answer shape"]
        OBS["observation JSON<br/>company_name, delivery_partner, product_list,<br/>checklist rows: id, status, observed, evidence"]
    end

    JSON -- "valid" --> OBS
    OBS --> CP["🔎 _check_photo<br/>[image_evidence.py:81]"]
    CP --> CMP["🧮 Python re-checks supplier, quantity<br/>and package capacity itself"]
    CMP --> BLK["🚦 Blocking set<br/>[image_evidence.py:135-142]"]
    BLK --> IC["📋 image_evidence_support check<br/>[image_evidence.py:241]"]
    ERR --> FAIL["📛 Case logged as failed<br/>[start_pipeline.py:123]"]
```

### The checklist questions

The model must answer every non-informational question with `passed`, `failed`, `needs_review` or
`unavailable`. The policy says how an answer is used. The full question text is in
[checklist.json](../app/vision/checklist.json) and in
[architecture.md](./architecture.md) Part B, section B.6.

| # | id | Policy | Meaning | Source |
|---|---|---|---|---|
| 1 | `image_quality` | required | Is the photo clear enough to judge | [checklist.json:2](../app/vision/checklist.json#L2) |
| 2 | `physical_damage` | required | No visible damage to goods or packaging | [checklist.json:3](../app/vision/checklist.json#L3) |
| 3 | `product` | on_failure | Does the visible product contradict the invoice | [checklist.json:4](../app/vision/checklist.json#L4) |
| 4 | `quantity` | on_failure | Does the visible amount roughly match the invoice | [checklist.json:5](../app/vision/checklist.json#L5) |
| 5 | `supplier` | on_failure | Does visible branding match the supplier | [checklist.json:6](../app/vision/checklist.json#L6) |
| 6 | `package_capacity` | on_failure | Could the parcel hold the expected load | [checklist.json:7](../app/vision/checklist.json#L7) |
| 7 | `packaging_integrity` | on_failure | Are there visible tears, crushing or open seams | [checklist.json:8](../app/vision/checklist.json#L8) |
| 8 | `moisture` | on_failure | Are there visible stains or wet patches | [checklist.json:9](../app/vision/checklist.json#L9) |
| 9 | `tampering` | on_failure | Are there visible signs of opening or resealing | [checklist.json:10](../app/vision/checklist.json#L10) |
| 10 | `label_readability` | informational | Is the label legible | [checklist.json:11](../app/vision/checklist.json#L11) |
| 11 | `delivery_partner` | informational | Which courier is visible | [checklist.json:12](../app/vision/checklist.json#L12) |

How the policies are applied ([image_evidence.py:135](../app/vision/image_evidence.py#L135)):
- `required`: always counts, so a missing or malformed answer sends the case to review.
- `on_failure`: counts only when the answer is `failed`.
- `informational`: never blocks.
- A `needs_review` answer also blocks for `quantity`, `package_capacity`, `packaging_integrity`,
  `moisture` and `tampering` ([image_evidence.py:20](../app/vision/image_evidence.py#L20)).
- Only `package_capacity` failed can lead to `reject`, and only with strict proof: one photo, one
  line, boxes or cartons, a fully visible count, and a count below the invoiced quantity.

## 7. Final decision

```mermaid
flowchart TD
    IN["📋 All check results<br/>extraction_confidence, 6 business checks,<br/>image check<br/>[run_case.py:221]"] --> A{"Any check not passed?"}
    A -- "no" --> OK["✅ ready_for_approval"]
    A -- "yes" --> B{"Any failed check among<br/>header, supplier, PO ref,<br/>unit price, quantity, totals?<br/>[decision_engine.py:9, 19-23]"}
    B -- "yes" --> RJ["⛔ reject"]
    B -- "no" --> C{"Image check failed on<br/>package_capacity?"}
    C -- "yes" --> RJ
    C -- "no" --> NR["⚠️ needs_review<br/>low confidence, missing evidence,<br/>image issues, skipped checks"]

    OK --> OUT["📄 Result: decision, checks, evidence,<br/>review_reasons, decision_evidence, documents"]
    RJ --> OUT
    NR --> OUT
```

| Decision | Condition |
|---|---|
| ✅ `ready_for_approval` | Every check passed |
| ⛔ `reject` | A document check failed (confirmed mismatch), or the strict package-capacity proof held. This applies even if extraction confidence is also low |
| ⚠️ `needs_review` | Anything else: low confidence, missing or unclear evidence, photo problems, or no invoice |

## 8. Where each step lives

| Step | Code |
|---|---|
| Case orchestration | [run_case.py:96](../app/pipeline/run_case.py#L96) |
| CU client: submit and poll | [content_understanding_client.py:56](../app/clients/content_understanding_client.py#L56) |
| Extractors | [invoice.py:46](../app/extraction/invoice.py#L46), [purchase_order.py:26](../app/extraction/purchase_order.py#L26), [goods_receipt.py:162](../app/extraction/goods_receipt.py#L162), [image_extractor.py:32](../app/extraction/image_extractor.py#L32) |
| Response normalization | [common.py:163](../app/extraction/common.py#L163), [common.py:77](../app/extraction/common.py#L77) |
| Field annotation and corroboration | [confidence.py:68](../app/reconciliation/confidence.py#L68) |
| Business checks | [checks.py:63](../app/reconciliation/checks.py#L63) to [checks.py:355](../app/reconciliation/checks.py#L355) |
| Confidence check | [checks.py:420](../app/reconciliation/checks.py#L420) |
| Vision client | [foundry_vision_client.py:90](../app/clients/foundry_vision_client.py#L90) |
| Photo validation | [image_evidence.py:81](../app/vision/image_evidence.py#L81), [image_evidence.py:241](../app/vision/image_evidence.py#L241) |
| Decision | [decision_engine.py:15](../app/reconciliation/decision_engine.py#L15) |
| CLI runner and output file | [start_pipeline.py](../scripts/start_pipeline.py) |
