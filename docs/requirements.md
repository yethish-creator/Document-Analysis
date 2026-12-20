# Requirements Specification — Accounts Payable Document & Image Review Agent

Source: `requirement-file.pdf` (AI Engineer Assessment). This document restates the PDF as a
structured, implementable checklist. It is the authoritative scope reference for
[architecture.md](./architecture.md).

## 0. Prerequisites

- [ ] Submit the Microsoft Visual Studio Enterprise (MSDN) licence request for Azure access.
- [ ] After approval, sign in to the Azure portal with the IBM account.

## 1. Mission

Build a **Python service** that reconciles **invoices, purchase orders (POs), goods receipts, and
standalone images**, and returns one of three decisions — `ready_for_approval`, `needs_review`,
`reject` — with **cited evidence**. Uses **Azure AI Foundry, Content Understanding, and Azure AI
Search**. Payment/posting actions are **simulated locally** (no real financial system integration).

## 2. Required Inputs (synthetic test data)

Three labeled scenarios, each with expected fields and expected review decision:

1. **Clean digital invoice** (born-digital PDF).
2. **Noisy invoice photo** (scanned/photographed, degraded quality).
3. **Invoice-PO-receipt mismatch** (a reconciliation discrepancy case).

Required file mix:
- PDFs
- Standalone JPEG/PNG invoice photos
- Standalone JPEG/PNG delivery/receipt photos

All data must be **synthetic**.

## 3. Multimodal Processing & Retrieval Workflow

### 3.1 Content Understanding
- Use OCR/layout/tables; build fields via **extract / classify / generate** methods.
- Contextualize with **grounding** (source regions) and **confidence**.
- Return **Markdown** and **typed invoice JSON** (supplier, IDs, dates, currency, line items, tax,
  totals).
- Retain **raw and normalized values** and **source regions** for every field.

### 3.2 Analyzer selection
- Use the deployed custom invoice analyzer and the appropriate PO / layout / receipt analyzers.
- **Classify/route** each file; unknown/unclassifiable types go to review.
- **Record service/analyzer versions** used for each extraction.
- **Explain schema choices** (why a given analyzer/schema was chosen per document type).

### 3.3 Image understanding
- Analyze delivery/receipt photos with a vision-capable model or image analyzer.
- **Cite image regions** for claims.
- **Distinguish OCR text from visual observations** (e.g. "label reads X" vs "photo shows N
  boxes on a pallet").
- **Flag unreadable or conflicting evidence** explicitly.

### 3.4 Confidence & thresholds
- Keep **OCR word confidence**, **field confidence**, and **correctness** as three distinct
  concepts; never conflate them.
- **Report unavailable scores** as such (not as 0 or omitted).
- **Justify review thresholds** using the scenario labels (i.e., thresholds must be empirically
  defensible, not arbitrary).
- **Reconcile totals deterministically** (Python arithmetic, not LLM judgment).
- **Annotate uncertain or mismatched fields** for review.

### 3.5 Blob-to-Search indexing pipeline
- Build an indexer/skillset pipeline: extraction → chunking → embeddings → **parent-child
  records**.
- Index: image references, OCR text, visual descriptions, source IDs/versions, invoice metadata,
  **access filters**.
- **Explain where extraction occurs** in the pipeline to avoid **duplicate OCR** (i.e., Content
  Understanding extracts once; the skillset reuses that output rather than re-running OCR).

### 3.6 Hybrid search
- Implement **hybrid search** (vector + keyword) over document text and image OCR/descriptions.
- Return **relevant source images/regions or page citations**.
- **Enforce access filters** at query time.
- **Demonstrate one source update without stale evidence** (re-index a changed source and prove
  the old evidence is no longer returned).

### 3.7 Extensions (discuss only, not required to implement)
- Azure AI Language / Translator
- Speech / Video Indexer
- Analyzer customization
- Knowledge-store audit projections

## 4. Agentic Review, Evaluation, and Delivery

### 4.1 Content Understanding agentic mode (preview)
- Reconcile **one bundled invoice/PO/receipt** document and derive `totalsMatch` and
  `discrepancyReasons`.
- Explain the **escalation** from standard extraction to agentic mode.
- Respect the **one-file / document-only limits** and **unsupported extract-method fields** of
  this preview capability.
- **If unavailable**, demonstrate a **Foundry tool-based fallback** and explain the difference
  vs. the native agentic mode.

> ⚠️ This is an explicitly-labeled **preview** capability. Its exact API surface must be
> re-verified against the Microsoft Learn docs / Azure AI Foundry portal at implementation time
> (a preview-API risk) — preview features in
> Content Understanding change frequently.

### 4.2 Foundry agent / Responses API tools
- Tools for: retrieval, deterministic reconciliation, local review-case creation.
- **Cite document/image evidence** in every tool output.
- Enforce: **access control, human confirmation, argument checks, bounded steps, audit state**.
- **Replay one request** to prove **duplicate prevention** (idempotency).

## 5. Demonstrate and Measure

### 5.1 Eight representative checks (mandatory test matrix)
1. A clear PDF (clean extraction path).
2. A noisy invoice image (degraded OCR path).
3. Visual delivery/receipt evidence (image-understanding path).
4. An amount mismatch or insufficient evidence (reconciliation → `needs_review`/`reject`).
5. Denied access (access-control enforcement).
6. A document prompt injection (safety).
7. A repeated tool request (duplicate prevention).
8. A simulated timeout or rate limit (resilience).

### 5.2 Extraction/review evaluation
- Report **critical-field accuracy** and review decisions against ground-truth labels.
- Show **annotated source regions**, OCR/field confidence, deterministic checks, and **the reason
  for each decision**.
- **A model-generated confidence claim cannot authorize approval** — approval must be gated by
  deterministic checks.

### 5.3 Quality/RAG evaluation
- Assess **correctness, grounding, citation validity, retrieval relevance**.
- Use suitable **Azure AI Evaluation** evaluators for groundedness/relevance where available.
- State **inputs/thresholds** and check results **against labeled financial facts**.

### 5.4 Agent evaluation
- Check **intent resolution, tool-call accuracy, task adherence** using the recorded run + tool
  results.
- Demonstrate **access isolation, human confirmation, duplicate prevention**.
- **Diagnose one failure**, explain the fix, and show corrected behavior + **response latency**.

## 6. Safety and Operational Proof

### 6.1 Safety
- Demonstrate protection against: **document prompt injection**, **unauthorized evidence
  access**, **sensitive information in output/logs**.
- Explain applicable Foundry safety controls: **content-filter severity settings, protected
  material, PII, grounding/task adherence, blocklists**, and **preview constraints**.
- **Financial validation and human approval remain application responsibilities** (not delegated
  to the model).

### 6.2 Operational
- Implement a **request deadline**, **bounded retries**, **request-correlated logs**.
- **Demonstrate one simulated dependency failure.**
- Briefly explain: **managed identity/RBAC, secret handling, monitoring, deployment, source
  re-indexing, rollback** choices.

## 7. Delivery

- Push code to **IBM GitHub** with setup/run steps.
- Submit **repository link** and **video recording link**, both accessible to evaluators.
- Video must: explain architecture/approach; demonstrate a **PDF** and a **standalone image**
  end-to-end; show key decisions, annotated evidence, exceptions, and **one issue with its fix**.

## 8. Traceability

Every checkbox above must map to a concrete artifact (code module, test case, doc section, or
video timestamp) before the assessment is considered complete.
