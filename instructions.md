# Setup and run

## 1. Setup

Run these in PowerShell from the project folder.

```powershell
python -m venv .venv
```

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

```powershell
Copy-Item .env.example .env
```

Open `.env` and fill in your values:

```
CU_ENDPOINT=https://<your-resource-name>.cognitiveservices.azure.com
CU_API_KEY=<your-subscription-key>
CU_API_VERSION=2025-11-01

FOUNDRY_VISION_ENDPOINT=https://<your-foundry-resource-name>.openai.azure.com/openai/v1/responses
FOUNDRY_VISION_API_KEY=<your-foundry-api-key>
FOUNDRY_VISION_DEPLOYMENT=<your-vision-model-deployment-name>
```

- `CU_*` is the Azure Content Understanding resource. It is needed for every run.
- `FOUNDRY_VISION_*` is the vision model. It is only needed for cases that include a delivery photo.
- The analyzer `procurementInvoiceFull20261218` must exist in your Content Understanding resource.
- `.env` is git-ignored. Never commit it.

## 2. Run

Full pipeline (extraction, checks, photo review, decision) on every case in `data/samples/`:

```powershell
.\.venv\Scripts\python.exe scripts\start_pipeline.py
```

One case only:

```powershell
.\.venv\Scripts\python.exe scripts\start_pipeline.py clean_case
```

Each successful case is saved to `output/<case>.json`. Progress and the decision are printed in the terminal.

Optional: also save the raw invoice response to `output/raw/`:

```powershell
.\.venv\Scripts\python.exe scripts\start_pipeline.py clean_case --save-invoice-response
```

Extraction only (no checks, no decision). Results go to `data/extraction_results/<case>/`:

```powershell
.\.venv\Scripts\python.exe scripts\data_extraction.py clean_case
```

## 3. Test (no Azure needed)

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```

## 4. Add your own case

Create `data/samples/<case_name>/` with:

- `invoice.pdf`
- `purchase_order.pdf`
- `goods_receipt.pdf`
- a delivery photo (`.png`, `.jpg` or `.jpeg`), optional

Then run `scripts\start_pipeline.py <case_name>`.

## Notes

- Output files and logs can contain full document text. Keep them private.
- Set `NO_COLOR=1` to turn off terminal colors.
- Exit code is nonzero if any case fails.
