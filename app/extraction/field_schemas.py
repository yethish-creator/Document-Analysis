"""Loads analyzer field mappings and application extraction profiles.

The analyzer mappings live in app/extraction/schema/field_schemas.json;
the application output selections live in
app/extraction/schema/extraction_profiles.json.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

SCHEMA_PATH = Path(__file__).parent / "schema" / "field_schemas.json"
PROFILE_PATH = Path(__file__).parent / "schema" / "extraction_profiles.json"


@lru_cache(maxsize=1)
def load_field_schemas() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text())


@lru_cache(maxsize=1)
def load_extraction_profiles() -> dict[str, Any]:
    return json.loads(PROFILE_PATH.read_text())


def get_document_schema(document_type: str) -> dict[str, Any]:
    schemas = load_field_schemas()
    if document_type not in schemas:
        raise KeyError(f"No field schema defined for document type '{document_type}' in {SCHEMA_PATH}")
    return schemas[document_type]


def get_extraction_profile(
    document_type: str,
    document_schema: dict[str, Any],
    line_item_schema: dict[str, Any] | None = None,
) -> dict[str, list[str]]:
    profiles = load_extraction_profiles()
    if document_type not in profiles:
        raise KeyError(f"No extraction profile defined for document type '{document_type}' in {PROFILE_PATH}")

    profile = profiles[document_type]
    available_fields = set(document_schema.get("fields", document_schema.get("header_field_synonyms", {})))
    available_line_item_fields = set(
        line_item_schema
        if line_item_schema is not None
        else document_schema.get("line_item_table", {}).get("column_aliases", {})
    )

    selected_fields = profile.get("fields")
    selected_line_item_fields = profile.get("line_item_fields")
    if (
        not isinstance(selected_fields, list)
        or not all(isinstance(field, str) for field in selected_fields)
        or not isinstance(selected_line_item_fields, list)
        or not all(isinstance(field, str) for field in selected_line_item_fields)
    ):
        raise ValueError(
            f"Extraction profile for '{document_type}' must define fields and line_item_fields as lists of strings"
        )

    unknown_fields = set(selected_fields) - available_fields
    unknown_line_item_fields = set(selected_line_item_fields) - available_line_item_fields
    if unknown_fields or unknown_line_item_fields:
        raise ValueError(
            f"Extraction profile for '{document_type}' contains unmapped fields: "
            f"fields={sorted(unknown_fields)}, line_item_fields={sorted(unknown_line_item_fields)}"
        )

    return {
        "fields": selected_fields,
        "line_item_fields": selected_line_item_fields,
    }


def get_line_item_schema(schema_name: str) -> dict[str, list[str]]:
    schemas = load_field_schemas()
    named = schemas.get("line_item_schemas", {})
    if schema_name not in named:
        raise KeyError(f"No line-item schema named '{schema_name}' in {SCHEMA_PATH}")
    return named[schema_name]
