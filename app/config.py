"""Configuration for the Content Understanding extraction phase.

Scope note: this project is currently limited to the text/field extraction
pipelines (docs/implementation-plan.md Phase 4). Upload/case management,
reconciliation, search, agentic mode, evaluation, safety, and ops are
intentionally deferred — see docs/architecture.md for the full design.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class ContentUnderstandingConfig:
    endpoint: str
    api_key: str
    api_version: str = "2025-11-01"
    poll_interval_seconds: float = 2.0
    timeout_seconds: float = 120.0

    @classmethod
    def from_env(cls) -> "ContentUnderstandingConfig":
        endpoint = os.environ.get("CU_ENDPOINT", "").rstrip("/")
        api_key = os.environ.get("CU_API_KEY", "")
        if not endpoint or not api_key:
            raise RuntimeError(
                "CU_ENDPOINT and CU_API_KEY must be set (see .env.example). "
                "Create a .env file with your Content Understanding resource "
                "endpoint and key before running extraction."
            )
        api_version = os.environ.get("CU_API_VERSION", cls.api_version)
        return cls(endpoint=endpoint, api_key=api_key, api_version=api_version)


@dataclass(frozen=True)
class FoundryVisionConfig:
    """Azure AI Foundry (Azure OpenAI) vision-capable chat model deployment,
    used only for standalone-image *visual observations* (docs/architecture.md
    §4.1) — never for structured document field extraction, which stays on
    Content Understanding.
    """

    endpoint: str
    api_key: str
    deployment_name: str

    @classmethod
    def from_env(cls) -> "FoundryVisionConfig":
        endpoint = os.environ.get("FOUNDRY_VISION_ENDPOINT", "").rstrip("/")
        api_key = os.environ.get("FOUNDRY_VISION_API_KEY", "")
        deployment_name = os.environ.get("FOUNDRY_VISION_DEPLOYMENT", "")
        if not endpoint or not api_key or not deployment_name:
            raise RuntimeError(
                "FOUNDRY_VISION_ENDPOINT, FOUNDRY_VISION_API_KEY, and "
                "FOUNDRY_VISION_DEPLOYMENT must be set (see .env.example) "
                "before running standalone-image visual-evidence checks."
            )
        return cls(endpoint=endpoint, api_key=api_key, deployment_name=deployment_name)
