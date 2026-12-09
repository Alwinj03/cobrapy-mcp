"""Safe model and replay-script exporters strictly contained inside workspace root."""

from __future__ import annotations

import gzip
import hashlib
import os
from pathlib import Path
from typing import Optional

import cobra
from cobra.io import save_json_model, write_sbml_model

from cobra_mcp.errors import CobraMCPError, ErrorCode


def export_model_artifact(
    model: cobra.Model,
    target_path: Path,
    *,
    artifact_type: str,
    overwrite: bool = False,
    script_text: Optional[str] = None,
) -> tuple[int, str]:
    """Write SBML, gzipped SBML, COBRA JSON, or replay .py atomically; return (bytes, sha256)."""
    if target_path.exists() and not overwrite:
        raise CobraMCPError(
            ErrorCode.VALIDATION_FILE_EXISTS,
            f"Target file already exists and overwrite=false: {target_path.name}",
        )
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(f".{target_path.name}.tmp.{os.getpid()}")

    try:
        if artifact_type == "sbml":
            write_sbml_model(model, str(tmp_path))
        elif artifact_type == "sbml_gz":
            xml_tmp = target_path.with_name(f".{target_path.name}.xml.tmp.{os.getpid()}")
            try:
                write_sbml_model(model, str(xml_tmp))
                with xml_tmp.open("rb") as src, gzip.open(tmp_path, "wb") as dst:
                    while True:
                        buf = src.read(65_536)
                        if not buf:
                            break
                        dst.write(buf)
            finally:
                xml_tmp.unlink(missing_ok=True)
        elif artifact_type == "json":
            save_json_model(model, str(tmp_path), sort=True, pretty=True)
        elif artifact_type == "replay_py":
            if script_text is None:
                raise CobraMCPError(
                    ErrorCode.VALIDATION_SCHEMA_ERROR,
                    "script_text is required for artifact_type='replay_py'.",
                )
            tmp_path.write_text(script_text, encoding="utf-8")
        else:
            raise CobraMCPError(
                ErrorCode.VALIDATION_SCHEMA_ERROR,
                f"Unsupported artifact_type: {artifact_type!r}",
            )

        data = tmp_path.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        os.replace(tmp_path, target_path)
        return len(data), sha
    finally:
        tmp_path.unlink(missing_ok=True)
