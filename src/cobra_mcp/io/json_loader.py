"""Bounded COBRA JSON model loader (files, bytes, and inline strings; zero pickle)."""

from __future__ import annotations

import json
from pathlib import Path

import cobra
from cobra.io import model_from_dict

from cobra_mcp.errors import CobraMCPError, ErrorCode


def _parse_and_validate_json_dict(raw_text: str, *, max_entities: int) -> cobra.Model:
    if not raw_text or not raw_text.strip():
        raise CobraMCPError(ErrorCode.SECURITY_XML_EMPTY_INPUT, "JSON model input is empty.")
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise CobraMCPError(
            ErrorCode.VALIDATION_INVALID_JSON_MODEL,
            f"Malformed JSON model: {exc}",
        ) from exc

    if not isinstance(data, dict) or "reactions" not in data or "metabolites" not in data:
        raise CobraMCPError(
            ErrorCode.VALIDATION_INVALID_JSON_MODEL,
            "COBRA JSON model must be an object containing 'reactions' and 'metabolites' arrays.",
        )
    rxns = data.get("reactions")
    mets = data.get("metabolites")
    if not isinstance(rxns, list) or not isinstance(mets, list):
        raise CobraMCPError(
            ErrorCode.VALIDATION_INVALID_JSON_MODEL,
            "'reactions' and 'metabolites' in COBRA JSON must be lists.",
        )
    if len(rxns) + len(mets) > max_entities:
        raise CobraMCPError(
            ErrorCode.MODEL_COMPLEXITY_CAP_EXCEEDED,
            f"JSON model complexity {len(rxns)} rxns + {len(mets)} mets exceeds cap {max_entities}.",
        )
    try:
        model = model_from_dict(data)
    except Exception as exc:
        raise CobraMCPError(
            ErrorCode.VALIDATION_INVALID_JSON_MODEL,
            f"Failed to hydrate COBRA JSON model: {exc}",
        ) from exc
    if len(model.reactions) + len(model.metabolites) > max_entities:
        raise CobraMCPError(
            ErrorCode.MODEL_COMPLEXITY_CAP_EXCEEDED,
            f"Model complexity exceeds cap {max_entities}.",
        )
    return model


def load_json_model_string(
    raw_text: str,
    *,
    max_bytes: int = 100 * 1024 * 1024,
    max_entities: int = 20_000,
) -> cobra.Model:
    encoded = raw_text.encode("utf-8")
    if len(encoded) > max_bytes:
        raise CobraMCPError(
            ErrorCode.SECURITY_XML_SIZE_CAP_EXCEEDED,
            f"JSON model string exceeded {max_bytes} bytes.",
        )
    return _parse_and_validate_json_dict(raw_text, max_entities=max_entities)


def load_json_model_bytes(
    raw_bytes: bytes,
    *,
    max_bytes: int = 100 * 1024 * 1024,
    max_entities: int = 20_000,
) -> cobra.Model:
    if len(raw_bytes) > max_bytes:
        raise CobraMCPError(
            ErrorCode.SECURITY_XML_SIZE_CAP_EXCEEDED,
            f"JSON model payload exceeded {max_bytes} bytes.",
        )
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CobraMCPError(
            ErrorCode.VALIDATION_INVALID_JSON_MODEL,
            f"JSON model is not valid UTF-8: {exc}",
        ) from exc
    return _parse_and_validate_json_dict(text, max_entities=max_entities)


def load_json_model_file(
    path: Path,
    *,
    max_bytes: int = 100 * 1024 * 1024,
    max_entities: int = 20_000,
) -> cobra.Model:
    size = path.stat().st_size
    if size > max_bytes:
        raise CobraMCPError(
            ErrorCode.SECURITY_XML_SIZE_CAP_EXCEEDED,
            f"JSON model file size {size} exceeds cap {max_bytes} bytes.",
        )
    return load_json_model_bytes(path.read_bytes(), max_bytes=max_bytes, max_entities=max_entities)
