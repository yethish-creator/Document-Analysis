"""Unit tests for the Foundry vision Responses API client, using a fake
HTTP session (no network calls, no real Azure resource needed)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.clients.foundry_vision_client import FoundryVisionClient, FoundryVisionError
from app.config import FoundryVisionConfig


class _FakeResponse:
    def __init__(self, status_code: int, json_body: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._json_body = json_body or {}
        self.text = text

    def json(self):
        return self._json_body


class _FakeSession:
    def __init__(self, response: _FakeResponse):
        self.response = response
        self.posted = []

    def post(self, url, headers=None, json=None, timeout=None):
        self.posted.append((url, headers, json))
        return self.response


@pytest.fixture
def config():
    return FoundryVisionConfig(
        endpoint="https://example.services.ai.azure.com/api/projects/demo/openai/v1/responses",
        api_key="test-key",
        deployment_name="gpt-4o-vision",
    )


@pytest.fixture
def sample_image(tmp_path: Path) -> Path:
    path = tmp_path / "photo.jpg"
    path.write_bytes(b"\xff\xd8\xff\xe0fakejpegbytes")
    return path


def _vision_response(content_text: str) -> _FakeResponse:
    return _FakeResponse(200, {
        "status": "completed",
        "output": [
            {"type": "reasoning"},
            {"type": "message", "content": [{"type": "output_text", "text": content_text}]},
        ],
    })


def test_analyze_image_posts_data_uri_and_parses_json(config, sample_image):
    expected = {
        "company_name": "Acme Traders",
        "delivery_partner": None,
        "product_list": [{"description": "Laptop", "item_count": 10, "unit": "pcs"}],
        "quality_flag": "clear",
        "notes": "legible shipping label",
    }
    session = _FakeSession(_vision_response(json.dumps(expected)))
    client = FoundryVisionClient(config=config, session=session)

    result = client.analyze_image(sample_image, instruction="Describe the delivery evidence.")

    assert result == expected
    posted_url, headers, body = session.posted[0]
    assert posted_url == config.endpoint
    assert headers["api-key"] == "test-key"
    assert body["model"] == config.deployment_name
    assert body["store"] is False
    assert body["instructions"]
    prompt, image_content = body["input"][0]["content"]
    assert prompt == {"type": "input_text", "text": "Describe the delivery evidence."}
    assert image_content["type"] == "input_image"
    assert image_content["image_url"].startswith("data:image/jpeg;base64,")


@pytest.mark.parametrize("suffix", ["", "/openai/v1/"])
def test_analyze_image_accepts_base_endpoint(suffix, sample_image):
    root = "https://example.openai.azure.com"
    config = FoundryVisionConfig(root + suffix, "test-key", "vision")
    session = _FakeSession(_vision_response("{}"))
    FoundryVisionClient(config, session).analyze_image(sample_image, instruction="x")
    assert session.posted[0][0] == root + "/openai/v1/responses"


@pytest.mark.parametrize("status, content, error", [
    ("incomplete", [{"type": "output_text", "text": "{}"}], "not completed"),
    ("completed", [{"type": "refusal"}], "refused"),
    ("completed", [], "no output text"),
])
def test_unusable_response_is_not_an_observation(config, sample_image, status, content, error):
    payload = {"status": status, "output": [{"type": "message", "content": content}]}
    client = FoundryVisionClient(config, _FakeSession(_FakeResponse(200, payload)))
    with pytest.raises(FoundryVisionError, match=error):
        client.analyze_image(sample_image, instruction="x")


def test_analyze_image_strips_markdown_fences(config, sample_image):
    fenced = "```json\n" + json.dumps({"company_name": None, "delivery_partner": None, "product_list": [], "item_count": None, "quality_flag": "unreadable", "notes": "blurry"}) + "\n```"
    session = _FakeSession(_vision_response(fenced))
    client = FoundryVisionClient(config=config, session=session)

    result = client.analyze_image(sample_image, instruction="x")
    assert result["quality_flag"] == "unreadable"


def test_analyze_image_raises_on_non_200(config, sample_image):
    session = _FakeSession(_FakeResponse(500, text="server error"))
    client = FoundryVisionClient(config=config, session=session)

    with pytest.raises(FoundryVisionError, match="HTTP 500"):
        client.analyze_image(sample_image, instruction="x")


def test_analyze_image_raises_on_invalid_json_content(config, sample_image):
    session = _FakeSession(_vision_response("this is not json"))
    client = FoundryVisionClient(config=config, session=session)

    with pytest.raises(FoundryVisionError, match="did not return valid JSON"):
        client.analyze_image(sample_image, instruction="x")


def test_non_object_vision_response_is_not_a_delivery_observation(config, sample_image):
    client = FoundryVisionClient(config=config, session=_FakeSession(_vision_response("[]")))
    with pytest.raises(FoundryVisionError, match="JSON object"):
        client.analyze_image(sample_image, instruction="x")
