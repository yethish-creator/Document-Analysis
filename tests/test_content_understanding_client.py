"""Unit tests for the Content Understanding REST client's analyze+poll
logic, using a fake HTTP session so no network calls are made.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.clients.content_understanding_client import (
    ContentUnderstandingClient,
    ContentUnderstandingError,
)
from app.config import ContentUnderstandingConfig
from app.extraction.invoice import ANALYZER_ID as INVOICE_ANALYZER_ID
from scripts import start_pipeline


class _FakeResponse:
    def __init__(self, status_code: int, json_body: dict | None = None, headers: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._json_body = json_body or {}
        self.headers = headers or {}
        self.text = text

    def json(self):
        return self._json_body


class _FakeSession:
    """Scripted fake: first POST returns 202 + Operation-Location, then each
    GET call pops the next response off a scripted queue."""

    def __init__(self, post_response: _FakeResponse, get_responses: list[_FakeResponse]):
        self.post_response = post_response
        self.get_responses = list(get_responses)
        self.posted_urls = []
        self.get_urls = []

    def post(self, url, headers=None, data=None, timeout=None):
        self.posted_urls.append((url, headers))
        return self.post_response

    def get(self, url, headers=None, timeout=None):
        self.get_urls.append(url)
        return self.get_responses.pop(0)


@pytest.fixture
def config():
    return ContentUnderstandingConfig(
        endpoint="https://example.cognitiveservices.azure.com",
        api_key="test-key",
        poll_interval_seconds=0,
        timeout_seconds=5,
    )


@pytest.fixture
def sample_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "sample.pdf"
    path.write_bytes(b"%PDF-1.4 fake content")
    return path


def test_analyze_file_posts_binary_and_polls_until_succeeded(config, sample_pdf):
    operation_location = "https://example.cognitiveservices.azure.com/contentunderstanding/analyzerResults/abc"
    session = _FakeSession(
        post_response=_FakeResponse(202, headers={"Operation-Location": operation_location}),
        get_responses=[
            _FakeResponse(200, {"status": "Running"}),
            _FakeResponse(200, {"status": "Succeeded", "result": {"analyzerId": "prebuilt-invoice", "contents": []}}),
        ],
    )
    client = ContentUnderstandingClient(config=config, session=session)

    result = client.analyze_file("prebuilt-invoice", sample_pdf)

    assert result == {"analyzerId": "prebuilt-invoice", "contents": []}
    assert len(session.get_urls) == 2
    posted_url, posted_headers = session.posted_urls[0]
    assert "prebuilt-invoice:analyzeBinary" in posted_url
    assert posted_headers["Ocp-Apim-Subscription-Key"] == "test-key"


def test_invoice_capture_preserves_full_terminal_body_only(config, sample_pdf, tmp_path, monkeypatch):
    monkeypatch.setattr(start_pipeline, "OUTPUT_DIR", tmp_path)
    result = {"analyzerId": INVOICE_ANALYZER_ID, "contents": [
        {"fields": {"InvoiceId": {"valueString": "INV-078", "confidence": 0.316}}, "markdown": "Invoice"}
    ]}
    body = {"status": "Succeeded", "id": "abc", "result": result}
    session = _FakeSession(
        _FakeResponse(202, headers={"Operation-Location": "https://example.com/ops/1"}),
        [_FakeResponse(200, {"status": "Running"}), _FakeResponse(200, body),
         _FakeResponse(200, {"status": "Succeeded", "result": {"contents": []}})],
    )
    def save_responses(path, response):
        start_pipeline.save_current_custom_response(path, response)
        start_pipeline.save_invoice_response(path, response)

    client = ContentUnderstandingClient(
        config, session, on_invoice_response=save_responses, invoice_analyzer_id=INVOICE_ANALYZER_ID
    )
    assert client.analyze_file(INVOICE_ANALYZER_ID, sample_pdf) == result
    client.analyze_file("prebuilt-purchaseOrder", sample_pdf)
    raw_path = tmp_path / "raw" / f"{tmp_path.name}.{INVOICE_ANALYZER_ID}.json"
    custom_path = tmp_path / "Current Custom" / f"{tmp_path.name}.json"
    assert json.loads(raw_path.read_text(encoding="utf-8")) == body
    assert json.loads(custom_path.read_text(encoding="utf-8")) == result


def test_analyze_file_raises_on_non_202_post(config, sample_pdf):
    session = _FakeSession(post_response=_FakeResponse(401, text="unauthorized"), get_responses=[])
    client = ContentUnderstandingClient(config=config, session=session)

    with pytest.raises(ContentUnderstandingError, match="HTTP 401"):
        client.analyze_file("prebuilt-invoice", sample_pdf)


def test_analyze_file_raises_when_operation_location_missing(config, sample_pdf):
    session = _FakeSession(post_response=_FakeResponse(202, headers={}), get_responses=[])
    client = ContentUnderstandingClient(config=config, session=session)

    with pytest.raises(ContentUnderstandingError, match="Operation-Location"):
        client.analyze_file("prebuilt-invoice", sample_pdf)


def test_analyze_file_raises_on_failed_status(config, sample_pdf):
    session = _FakeSession(
        post_response=_FakeResponse(202, headers={"Operation-Location": "https://x/ops/1"}),
        get_responses=[_FakeResponse(200, {"status": "Failed", "error": {"message": "bad file"}})],
    )
    client = ContentUnderstandingClient(config=config, session=session)

    with pytest.raises(ContentUnderstandingError, match="bad file"):
        client.analyze_file("prebuilt-invoice", sample_pdf)


def test_analyze_file_times_out_if_never_succeeds(config, sample_pdf):
    config = ContentUnderstandingConfig(
        endpoint=config.endpoint, api_key=config.api_key, poll_interval_seconds=0, timeout_seconds=0
    )
    session = _FakeSession(
        post_response=_FakeResponse(202, headers={"Operation-Location": "https://x/ops/1"}),
        get_responses=[_FakeResponse(200, {"status": "Running"})] * 5,
    )
    client = ContentUnderstandingClient(config=config, session=session)

    with pytest.raises(ContentUnderstandingError, match="Timed out"):
        client.analyze_file("prebuilt-invoice", sample_pdf)
