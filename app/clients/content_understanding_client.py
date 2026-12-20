"""Thin REST client for Azure AI Content Understanding.

Implements the asynchronous analyzeBinary + poll pattern documented at
https://learn.microsoft.com/azure/ai-services/content-understanding/quickstart/use-rest-api
and
https://learn.microsoft.com/rest/api/contentunderstanding/content-analyzers/analyze-binary

We use analyzeBinary (not analyze-by-URL) because our inputs are local files
with no public URL, and it works for any analyzer (not just prebuilt-read/
prebuilt-layout's synchronous inline variants).
"""
from __future__ import annotations

import logging
import mimetypes
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from app.config import ContentUnderstandingConfig

logger = logging.getLogger(__name__)


class ContentUnderstandingError(RuntimeError):
    """Raised when the Content Understanding service returns an error or
    the analysis operation fails/times out."""


@dataclass
class AnalyzerVersionInfo:
    """Records which service/analyzer version produced a result, so every
    extraction can be traced back to the exact analyzer that ran — see
    docs/architecture.md Stage 3 ("record service/analyzer versions")."""

    analyzer_id: str
    api_version: str
    request_id: str | None = None


class ContentUnderstandingClient:
    def __init__(
        self, config: ContentUnderstandingConfig | None = None, session: requests.Session | None = None,
        *, on_invoice_response: Callable[[Path, dict[str, Any]], None] | None = None,
        invoice_analyzer_id: str = "prebuilt-invoice",
    ):
        self.config = config or ContentUnderstandingConfig.from_env()
        self._session = session or requests.Session()
        self._on_invoice_response = on_invoice_response
        self._invoice_analyzer_id = invoice_analyzer_id

    def analyze_file(self, analyzer_id: str, file_path: Path) -> dict[str, Any]:
        """Submit a local file to the given analyzer and block until the
        result is ready (or raise on failure/timeout).

        Returns the raw `result` object from the Content Understanding
        response (contains `analyzerId`, `apiVersion`, `contents[].markdown`,
        `contents[].fields`, etc.).
        """
        file_path = Path(file_path)
        started = time.monotonic()
        logger.info("Extraction started: file=%s analyzer=%s", file_path.name, analyzer_id)
        content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        operation_location = self._start_analysis(analyzer_id, file_path, content_type)
        result = self._poll_until_done(operation_location, analyzer_id, file_path)
        logger.info(
            "Extraction completed: file=%s analyzer=%s elapsed_seconds=%.2f",
            file_path.name, analyzer_id, time.monotonic() - started,
        )
        return result

    def _start_analysis(self, analyzer_id: str, file_path: Path, content_type: str) -> str:
        url = (
            f"{self.config.endpoint}/contentunderstanding/analyzers/{analyzer_id}:analyzeBinary"
            f"?api-version={self.config.api_version}"
        )
        headers = {
            "Ocp-Apim-Subscription-Key": self.config.api_key,
            "Content-Type": content_type,
        }
        with open(file_path, "rb") as fh:
            response = self._session.post(url, headers=headers, data=fh, timeout=60)

        logger.info("Analysis submitted: file=%s analyzer=%s http_status=%s", file_path.name, analyzer_id, response.status_code)
        if response.status_code != 202:
            raise ContentUnderstandingError(
                f"analyzeBinary for '{analyzer_id}' on {file_path.name} failed "
                f"with HTTP {response.status_code}: {response.text[:500]}"
            )

        operation_location = response.headers.get("Operation-Location")
        if not operation_location:
            raise ContentUnderstandingError(
                f"analyzeBinary for '{analyzer_id}' did not return an Operation-Location header"
            )
        return operation_location

    def _poll_until_done(self, operation_location: str, analyzer_id: str, file_path: Path) -> dict[str, Any]:
        headers = {"Ocp-Apim-Subscription-Key": self.config.api_key}
        deadline = time.monotonic() + self.config.timeout_seconds
        last_status = None

        while True:
            response = self._session.get(operation_location, headers=headers, timeout=30)
            if response.status_code != 200:
                raise ContentUnderstandingError(
                    f"Polling '{analyzer_id}' result failed with HTTP "
                    f"{response.status_code}: {response.text[:500]}"
                )

            body = response.json()
            status = body.get("status")
            if status != last_status:
                logger.info("Analysis status: analyzer=%s status=%s", analyzer_id, status)
                last_status = status

            if status in ("Succeeded", "Failed") and analyzer_id == self._invoice_analyzer_id and self._on_invoice_response:
                self._on_invoice_response(file_path, body)

            if status == "Succeeded":
                result = body.get("result")
                if result is None:
                    raise ContentUnderstandingError(
                        f"'{analyzer_id}' reported Succeeded but returned no result body"
                    )
                return result

            if status == "Failed":
                error = body.get("error", {})
                raise ContentUnderstandingError(
                    f"'{analyzer_id}' analysis failed: {error.get('message', body)}"
                )

            if time.monotonic() > deadline:
                raise ContentUnderstandingError(
                    f"Timed out after {self.config.timeout_seconds}s waiting for '{analyzer_id}' "
                    f"(last status: {status})"
                )

            time.sleep(self.config.poll_interval_seconds)
