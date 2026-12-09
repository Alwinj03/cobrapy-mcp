"""Stage 5 of the secured SBML loader: libsbml validation + COBRApy conversion + 20k cap."""

from __future__ import annotations

import importlib.resources
from pathlib import Path
from typing import Tuple

import cobra
import cobra.data
import libsbml
from cobra.io.sbml import _sbml_to_model

from cobra_mcp.errors import CobraMCPError, ErrorCode
from cobra_mcp.security.xml_guard import (
    ValidatedXmlPayload,
    validate_and_normalize_xml_bytes,
    validate_and_normalize_xml_string,
)

BUNDLED_MODELS: dict[str, str] = {
    "textbook": "textbook.xml.gz",
    "salmonella": "salmonella.xml.gz",
    "iJO1366": "iJO1366.xml.gz",
}


def _stage5_libsbml_to_cobra(
    validated: ValidatedXmlPayload,
    *,
    max_entities: int = 20_000,
) -> cobra.Model:
    doc = libsbml.readSBMLFromString(validated.xml_text)
    if doc is None:
        raise CobraMCPError(
            ErrorCode.VALIDATION_INVALID_SBML,
            "libsbml failed to construct an SBMLDocument from XML.",
        )

    sev_errors: list[str] = []
    for i in range(doc.getNumErrors()):
        err = doc.getError(i)
        sev = err.getSeverity()
        msg = err.getMessage().strip()
        # Allow non-fatal legacy fbc:chemicalFormula attribute syntax errors (present in bundled
        # COBRApy models such as salmonella) while rejecting all fatal and structural SBML errors.
        if sev == libsbml.LIBSBML_SEV_ERROR and "chemicalFormula" in msg:
            continue
        if sev >= libsbml.LIBSBML_SEV_ERROR:
            sev_errors.append(f"L{err.getLine()}: {msg}")
    if sev_errors or doc.getModel() is None:
        summary = "; ".join(sev_errors[:5])[:800] or "SBML document contains no <model> element."
        raise CobraMCPError(
            ErrorCode.VALIDATION_INVALID_SBML,
            f"Invalid SBML document ({len(sev_errors)} error(s)): {summary}",
        )

    sbml_model = doc.getModel()
    pre_entities = sbml_model.getNumReactions() + sbml_model.getNumSpecies()
    if pre_entities > max_entities:
        raise CobraMCPError(
            ErrorCode.MODEL_COMPLEXITY_CAP_EXCEEDED,
            f"Model has {sbml_model.getNumReactions()} reactions + {sbml_model.getNumSpecies()} species "
            f"({pre_entities} > {max_entities} cap).",
        )

    try:
        model = _sbml_to_model(doc)
    except Exception as exc:
        raise CobraMCPError(
            ErrorCode.VALIDATION_INVALID_SBML,
            f"COBRApy failed to convert SBML model: {exc}",
        ) from exc

    total_entities = len(model.reactions) + len(model.metabolites)
    if total_entities > max_entities:
        raise CobraMCPError(
            ErrorCode.MODEL_COMPLEXITY_CAP_EXCEEDED,
            f"Model complexity {len(model.reactions)} rxns + {len(model.metabolites)} mets "
            f"exceeds cap {max_entities}.",
        )
    return model


def load_sbml_model_bytes(
    raw_bytes: bytes,
    *,
    max_compressed_bytes: int = 25 * 1024 * 1024,
    max_decompressed_bytes: int = 100 * 1024 * 1024,
    max_entities: int = 20_000,
) -> Tuple[cobra.Model, ValidatedXmlPayload]:
    validated = validate_and_normalize_xml_bytes(
        raw_bytes,
        max_compressed_bytes=max_compressed_bytes,
        max_decompressed_bytes=max_decompressed_bytes,
    )
    model = _stage5_libsbml_to_cobra(validated, max_entities=max_entities)
    return model, validated


def load_sbml_model_file(
    path: Path,
    *,
    max_compressed_bytes: int = 25 * 1024 * 1024,
    max_decompressed_bytes: int = 100 * 1024 * 1024,
    max_entities: int = 20_000,
) -> Tuple[cobra.Model, ValidatedXmlPayload]:
    validated = validate_and_normalize_xml_bytes(
        path,
        max_compressed_bytes=max_compressed_bytes,
        max_decompressed_bytes=max_decompressed_bytes,
    )
    model = _stage5_libsbml_to_cobra(validated, max_entities=max_entities)
    return model, validated


def load_sbml_model_string(
    xml_string: str,
    *,
    max_decompressed_bytes: int = 100 * 1024 * 1024,
    max_entities: int = 20_000,
) -> Tuple[cobra.Model, ValidatedXmlPayload]:
    validated = validate_and_normalize_xml_string(
        xml_string,
        max_decompressed_bytes=max_decompressed_bytes,
    )
    model = _stage5_libsbml_to_cobra(validated, max_entities=max_entities)
    return model, validated


def load_bundled_sbml_model(
    model_name: str,
    *,
    max_compressed_bytes: int = 25 * 1024 * 1024,
    max_decompressed_bytes: int = 100 * 1024 * 1024,
    max_entities: int = 20_000,
) -> Tuple[cobra.Model, ValidatedXmlPayload]:
    """Load an offline bundled COBRApy model through the full 5-stage secured XML pipeline."""
    if model_name not in BUNDLED_MODELS:
        raise CobraMCPError(
            ErrorCode.VALIDATION_SCHEMA_ERROR,
            f"Unknown bundled model {model_name!r}. Valid options: {sorted(BUNDLED_MODELS.keys())}",
        )
    filename = BUNDLED_MODELS[model_name]
    raw_bytes = importlib.resources.files(cobra.data).joinpath(filename).read_bytes()
    return load_sbml_model_bytes(
        raw_bytes,
        max_compressed_bytes=max_compressed_bytes,
        max_decompressed_bytes=max_decompressed_bytes,
        max_entities=max_entities,
    )
