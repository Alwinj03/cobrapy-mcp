"""Normative 44-code structured error taxonomy and ErrorEnvelope builder."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Optional


class ErrorCode(StrEnum):
    """All 44 normative error codes from PHASE2_ARCHITECTURE.md §5.2."""

    # VALIDATION (8)
    VALIDATION_SCHEMA_ERROR = "VALIDATION_SCHEMA_ERROR"
    VALIDATION_INVALID_SBML = "VALIDATION_INVALID_SBML"
    VALIDATION_INVALID_JSON_MODEL = "VALIDATION_INVALID_JSON_MODEL"
    VALIDATION_UNKNOWN_ENTITY = "VALIDATION_UNKNOWN_ENTITY"
    VALIDATION_INVALID_BOUNDS = "VALIDATION_INVALID_BOUNDS"
    VALIDATION_INVALID_FORMULA = "VALIDATION_INVALID_FORMULA"
    VALIDATION_INCOMPATIBLE_RUNS = "VALIDATION_INCOMPATIBLE_RUNS"
    VALIDATION_FILE_EXISTS = "VALIDATION_FILE_EXISTS"

    # SECURITY (17)
    SECURITY_WORKSPACE_DISABLED = "SECURITY_WORKSPACE_DISABLED"
    SECURITY_PATH_TRAVERSAL = "SECURITY_PATH_TRAVERSAL"
    SECURITY_NETWORK_DISABLED = "SECURITY_NETWORK_DISABLED"
    SECURITY_NETWORK_HOST_FORBIDDEN = "SECURITY_NETWORK_HOST_FORBIDDEN"
    SECURITY_DNS_REBINDING_BLOCKED = "SECURITY_DNS_REBINDING_BLOCKED"
    SECURITY_HTTP_UNSAFE_BIND = "SECURITY_HTTP_UNSAFE_BIND"
    SECURITY_XML_COMPRESSED_CAP_EXCEEDED = "SECURITY_XML_COMPRESSED_CAP_EXCEEDED"
    SECURITY_XML_DECOMPRESSED_CAP_EXCEEDED = "SECURITY_XML_DECOMPRESSED_CAP_EXCEEDED"
    SECURITY_XML_SIZE_CAP_EXCEEDED = "SECURITY_XML_SIZE_CAP_EXCEEDED"
    SECURITY_XML_INVALID_GZIP = "SECURITY_XML_INVALID_GZIP"
    SECURITY_XML_TRUNCATED_GZIP = "SECURITY_XML_TRUNCATED_GZIP"
    SECURITY_XML_EMPTY_INPUT = "SECURITY_XML_EMPTY_INPUT"
    SECURITY_XML_ENCODING_ERROR = "SECURITY_XML_ENCODING_ERROR"
    SECURITY_XML_DTD_FORBIDDEN = "SECURITY_XML_DTD_FORBIDDEN"
    SECURITY_XML_PARAM_ENTITY_FORBIDDEN = "SECURITY_XML_PARAM_ENTITY_FORBIDDEN"
    SECURITY_XML_ENTITY_FORBIDDEN = "SECURITY_XML_ENTITY_FORBIDDEN"
    SECURITY_XML_SYNTAX_ERROR = "SECURITY_XML_SYNTAX_ERROR"

    # MODEL (5)
    MODEL_REVISION_NOT_FOUND = "MODEL_REVISION_NOT_FOUND"
    MODEL_COMPLEXITY_CAP_EXCEEDED = "MODEL_COMPLEXITY_CAP_EXCEEDED"
    MODEL_HASH_COLLISION = "MODEL_HASH_COLLISION"
    MODEL_NO_OBJECTIVE = "MODEL_NO_OBJECTIVE"
    MODEL_REPLAY_MISMATCH = "MODEL_REPLAY_MISMATCH"

    # SOLVER (7)
    SOLVER_INFEASIBLE = "SOLVER_INFEASIBLE"
    SOLVER_UNBOUNDED = "SOLVER_UNBOUNDED"
    SOLVER_TIMEOUT = "SOLVER_TIMEOUT"
    SOLVER_UNAVAILABLE = "SOLVER_UNAVAILABLE"
    SOLVER_QP_UNAVAILABLE = "SOLVER_QP_UNAVAILABLE"
    SOLVER_NUMERICAL_INSTABILITY = "SOLVER_NUMERICAL_INSTABILITY"
    SOLVER_ERROR = "SOLVER_ERROR"

    # EXECUTION (4)
    EXECUTION_CANCELLED = "EXECUTION_CANCELLED"
    EXECUTION_WORKER_KILLED = "EXECUTION_WORKER_KILLED"
    EXECUTION_WORKER_CRASHED = "EXECUTION_WORKER_CRASHED"
    EXECUTION_CONCURRENCY_LIMIT = "EXECUTION_CONCURRENCY_LIMIT"

    # RESOURCE (3)
    RESOURCE_RUN_NOT_FOUND = "RESOURCE_RUN_NOT_FOUND"
    RESOURCE_RUN_EXPIRED = "RESOURCE_RUN_EXPIRED"
    RESOURCE_OFFSET_OUT_OF_RANGE = "RESOURCE_OFFSET_OUT_OF_RANGE"


DEFAULT_HINTS: dict[ErrorCode, str] = {
    ErrorCode.VALIDATION_SCHEMA_ERROR: "Fix argument types or bounds per tool schema.",
    ErrorCode.VALIDATION_INVALID_SBML: "Validate SBML Level/Version schema before loading.",
    ErrorCode.VALIDATION_INVALID_JSON_MODEL: "Export model with cobra.io.save_json_model and retry.",
    ErrorCode.VALIDATION_UNKNOWN_ENTITY: "Query model://{revision_id}/reactions, metabolites, or genes first.",
    ErrorCode.VALIDATION_INVALID_BOUNDS: "Ensure finite lower_bound <= upper_bound.",
    ErrorCode.VALIDATION_INVALID_FORMULA: "Use 'A + 2 B -> C' / '<=>' syntax or explicit {met_id: coeff} stoichiometry.",
    ErrorCode.VALIDATION_INCOMPATIBLE_RUNS: "Pass two optimal run_ids produced by run_fba or run_moma_or_room.",
    ErrorCode.VALIDATION_FILE_EXISTS: "Pass overwrite=true or choose a new output filename.",
    ErrorCode.SECURITY_WORKSPACE_DISABLED: "Configure MCP client roots or --workspace-root, or use bundled models or load_model_from_string.",
    ErrorCode.SECURITY_PATH_TRAVERSAL: "Provide a relative or canonical path strictly inside the active workspace root.",
    ErrorCode.SECURITY_NETWORK_DISABLED: "Enable COBRA_MCP_ALLOW_NETWORK=1 (--allow-network) or load a local/bundled/inline model.",
    ErrorCode.SECURITY_NETWORK_HOST_FORBIDDEN: "Only https://bigg.ucsd.edu HTTPS endpoints are permitted.",
    ErrorCode.SECURITY_DNS_REBINDING_BLOCKED: "Connect via 127.0.0.1 / localhost with matching Host and Origin headers.",
    ErrorCode.SECURITY_HTTP_UNSAFE_BIND: "Bind to 127.0.0.1 or enable --allow-non-localhost-http with explicit allowlists behind TLS+auth.",
    ErrorCode.SECURITY_XML_COMPRESSED_CAP_EXCEEDED: "Provide a compressed SBML file <= 25 MiB.",
    ErrorCode.SECURITY_XML_DECOMPRESSED_CAP_EXCEEDED: "Reduce model/annotation size so decompressed XML is <= 100 MiB.",
    ErrorCode.SECURITY_XML_SIZE_CAP_EXCEEDED: "Compress or trim file below 100 MiB.",
    ErrorCode.SECURITY_XML_INVALID_GZIP: "Re-export valid .xml.gz or provide plain .xml.",
    ErrorCode.SECURITY_XML_TRUNCATED_GZIP: "Re-transfer or re-compress complete .xml.gz file.",
    ErrorCode.SECURITY_XML_EMPTY_INPUT: "Provide a non-empty SBML or JSON payload.",
    ErrorCode.SECURITY_XML_ENCODING_ERROR: "Save SBML as valid UTF-8 or UTF-16 with valid BOM/prolog.",
    ErrorCode.SECURITY_XML_DTD_FORBIDDEN: "Strip all DTD and ENTITY declarations from XML.",
    ErrorCode.SECURITY_XML_PARAM_ENTITY_FORBIDDEN: "Strip all parameter entities from XML prolog.",
    ErrorCode.SECURITY_XML_ENTITY_FORBIDDEN: "Remove all XML entity references.",
    ErrorCode.SECURITY_XML_SYNTAX_ERROR: "Fix malformed XML syntax before loading.",
    ErrorCode.MODEL_REVISION_NOT_FOUND: "Load a model or call manage_revisions(action='list') to see active revisions.",
    ErrorCode.MODEL_COMPLEXITY_CAP_EXCEEDED: "Use a model with <= 20,000 reactions + metabolites.",
    ErrorCode.MODEL_HASH_COLLISION: "Internal store anomaly detected; revision was not aliased.",
    ErrorCode.MODEL_NO_OBJECTIVE: "Set a non-empty objective reaction and direction via edit_model.",
    ErrorCode.MODEL_REPLAY_MISMATCH: "Inspect provenance op-log diff; do not trust unverified script.",
    ErrorCode.SOLVER_INFEASIBLE: "Run diagnose_and_verify_fixes on revision_id to find verified counterfactual repairs.",
    ErrorCode.SOLVER_UNBOUNDED: "Run diagnose_and_verify_fixes or clamp exchange bounds via edit_model.",
    ErrorCode.SOLVER_TIMEOUT: "Increase timeout_s, narrow the reaction/target subset, or install cobra-mcp[highs].",
    ErrorCode.SOLVER_UNAVAILABLE: "Use default glpk, or install cobra-mcp[highs] / cobra-mcp[qp] / commercial solver.",
    ErrorCode.SOLVER_QP_UNAVAILABLE: "Use linear=True (glpk) or install cobra-mcp[qp] (osqp + highspy).",
    ErrorCode.SOLVER_NUMERICAL_INSTABILITY: "Run run_model_qc to check blocked/unbounded reactions or try method='achr' / [highs].",
    ErrorCode.SOLVER_ERROR: "Retry with glpk or inspect model with run_model_qc / diagnose_and_verify_fixes.",
    ErrorCode.EXECUTION_CANCELLED: "Operation was cancelled by client request; re-submit if needed.",
    ErrorCode.EXECUTION_WORKER_KILLED: "Retry with higher timeout_s or smaller batch size.",
    ErrorCode.EXECUTION_WORKER_CRASHED: "Retry operation; worker pool automatically respawns a clean worker.",
    ErrorCode.EXECUTION_CONCURRENCY_LIMIT: "Increase timeout_s to allow more time for a worker slot to become available.",
    ErrorCode.RESOURCE_RUN_NOT_FOUND: "Re-run the analysis tool to obtain a fresh run_id.",
    ErrorCode.RESOURCE_RUN_EXPIRED: "Run artifact was evicted by FIFO/TTL policy; re-run the analysis tool.",
    ErrorCode.RESOURCE_OFFSET_OUT_OF_RANGE: "Request offset < total_count and a valid positive limit.",
}

RETRYABLE_CODES: frozenset[ErrorCode] = frozenset({
    ErrorCode.SOLVER_TIMEOUT,
    ErrorCode.SOLVER_NUMERICAL_INSTABILITY,
    ErrorCode.SOLVER_ERROR,
    ErrorCode.EXECUTION_CANCELLED,
    ErrorCode.EXECUTION_WORKER_KILLED,
    ErrorCode.EXECUTION_WORKER_CRASHED,
    ErrorCode.EXECUTION_CONCURRENCY_LIMIT,
})


class CobraMCPError(Exception):
    """Structured domain error carrying a normative ErrorCode and actionable hint."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        hint: Optional[str] = None,
        retryable: Optional[bool] = None,
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message[:512]
        self.hint = (hint or DEFAULT_HINTS.get(code, "Check inputs and retry."))[:512]
        self.retryable = retryable if retryable is not None else (code in RETRYABLE_CODES)
        self.details = details

    def to_envelope(self) -> dict[str, Any]:
        """Serialize into the canonical ErrorEnvelope dict."""
        err: dict[str, Any] = {
            "code": self.code.value,
            "message": self.message,
            "hint": self.hint,
            "retryable": self.retryable,
        }
        if self.details is not None:
            err["details"] = self.details
        return {"error": err}
