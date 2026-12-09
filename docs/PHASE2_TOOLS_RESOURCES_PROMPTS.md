# `cobra-mcp` — Phase 2 Tool, Resource, and Prompt Specifications

**Status:** Phase 2 Specification (Revised Pre-Implementation Gate)  
**PyPI Distribution / Import Package:** `cobra-mcp` / `cobra_mcp` (Workspace directory: `c:\Users\Alwin\Downloads\New folder\cobrapy-mcp`; CLI entrypoint: `cobra-mcp`)  
**Normative Companion:** `docs/PHASE2_ARCHITECTURE.md` (Error Taxonomy §5, Hybrid Executor/Progress/Cancellation/Locking/Persistence §4, `mcp==2.3.0` Wire & HTTP Security Surface §2.2 & §7.2–§7.3)  
**Epistemic Legend:**
- `VERIFIED`: Empirically verified against installed packages/probes (`probe_1_glpk_timeout.py`, `probe_2_osqp_moma.py`, `probe_3_secured_xml.py`).
- `ASSUMED`: Phase 3 interface/runtime specification designed over the verified `mcp==2.3.0` + `cobra==0.32.1` substrate.
- `UNKNOWN`: Unverified external behavior (e.g., commercial solver performance or future eval scores).

---

## 1. Architecture Justification: Tools vs. Resources vs. Prompts

MCP separates capabilities into **Tools**, **Resources**, and **Prompts**. `cobra-mcp` assigns every capability strictly by side-effect profile, compute cost, payload size, and client control:

| Criterion | MCP **Tools** (`@srv.tool`) | MCP **Resources** (`@srv.resource`) | MCP **Prompts** (`@srv.prompt`) |
|---|---|---|---|
| **Primary Role** | Execute bounded computation, fork immutable revisions, validate I/O, or verify provenance | Read-only, deterministic inspection of large collections, run tables, diffs, and runnable replay scripts | Reusable, parameterized scientific orchestration workflows guiding multi-step LLM reasoning |
| **State Mutation** | Allowed *only* via copy-on-write fork creating a new `revision_id` (plus ephemeral `run_id` persistence) | Strictly side-effect-free (`read_only`), deterministic for a given `revision_id` or `run_id` | Pure prompt message templates; zero server-side state mutation |
| **Compute Cost** | `instant`, `seconds`, or `minutes` (routed through hybrid in-process / worker pool with timeouts) | `instant` (reads pre-computed `RunStore` artifacts or slices immutable `RevisionStore` snapshots) | `instant` (string/template rendering only) |
| **Payload Size Strategy** | **Hard cap `<= 32,768` UTF-8 bytes** across the entire serialized `CallToolResult` wire envelope (`content` + `structuredContent`). Returns `summary + top_n + run_id + resource_uri` | Paginated (`offset`/`limit`) or bounded-chunk retrieval (`<= 32,768` B per read) for multi-thousand-row GEM tables, flux vectors, diffs, and Python scripts | Compact step-by-step instructions referencing Tool names and Resource URIs |
| **Why Not Tools for Bulk Data?** | Genome-scale models (`iJO1366`: 2,583 rxns, `salmonella`: 3,357 rxns) exceed 32 KiB wire limits when serialized as full flux maps or reaction tables; `mcp==2.3.0` `CallToolResult` also duplicates JSON in `content` + `structuredContent` (`VERIFIED`, Probe 2) | Resources bypass duplicate tool-call JSON wrappers and enable on-demand offset/limit paging without re-running solvers | Prompts avoid embedding rigid pipeline logic in hidden server tools while ensuring LLMs follow scientific invariants (baseline QC, counterfactual verification, replay check) |

---

## 2. Shared Wire Contracts & Reusable Schema Primitives

### 2.1 Dual-Payload Wire Cap (`VERIFIED` in Probe 2 + `ASSUMED` Budgeter)

In `mcp==2.3.0` (`VERIFIED` in `probe_2_osqp_moma.py`), returning a Pydantic model from `MCPServer.call_tool()` emits **both** `content: [TextContent(type="text", text=...)]` and `structuredContent: {...}` inside `CallToolResult`. Because the payload appears twice on the wire:
- **Hard Invariant:** `len(call_result.model_dump_json(by_alias=True, exclude_none=True).encode("utf-8")) <= 32_768` for **every** tool response (both success and error).
- **Budgeting Algorithm (`transport/budget.py`):**
  1. Full tables/flux vectors/diagnostics are written to `RunStore` first (`run://{run_id}/...`).
  2. Preview arrays (`items`, `top_fluxes`, `rows`, `verified_fixes`, `diffs`, etc.) are iteratively halved (`N -> N // 2 -> ... -> 0`) with `truncated = True` until the full serialized `CallToolResult` is `<= 32,768` UTF-8 bytes.
  3. Metadata fields (`revision_id`, `run_id`, `status`, `truncated`, `total_count`, `resource_uri`) are always preserved.

### 2.2 Workspace Security Gate (`SECURITY_WORKSPACE_DISABLED`)

- Local filesystem tools (`load_model_from_file`, `export_model_or_script`) require either an MCP client `roots` entry (via `ServerSession.list_roots()`, `VERIFIED` in `mcp==2.3.0`) or an explicit server `workspace_root` config.
- If **neither** is configured, local file-path tools immediately fail with `SECURITY_WORKSPACE_DISABLED`.
- Bundled offline COBRApy models (`textbook`, `salmonella`, `iJO1366`), inline string loading (`load_model_from_string`), and all in-memory revision/optimization/QC/diagnostic/provenance tools remain **100% operational** when workspace I/O is disabled.

### 2.3 Canonical Error Envelope (`PHASE2_ARCHITECTURE.md` §5.1)

Every tool error returns the normative envelope below (all error codes strictly match `PHASE2_ARCHITECTURE.md` §5.2). If `details` would push the serialized `CallToolResult` above `32,768` UTF-8 bytes, `details` keys/lists are pruned with `{"details_truncated": true}`.

```json
{
  "$defs": {
    "ErrorEnvelope": {
      "type": "object",
      "additionalProperties": false,
      "required": ["error"],
      "properties": {
        "error": {
          "type": "object",
          "additionalProperties": false,
          "required": ["code", "message", "hint", "retryable"],
          "properties": {
            "code": { "type": "string", "pattern": "^[A-Z0-9_]+$" },
            "message": { "type": "string", "maxLength": 512 },
            "hint": { "type": "string", "maxLength": 512 },
            "retryable": { "type": "boolean" },
            "details": { "type": ["object", "null"] }
          }
        }
      }
    }
  }
}
```

*Schema Convention:* Every tool's **Output JSON Schema** below specifies its success object schema (`SuccessPayload`), and its full wire contract is `{"oneOf": [<SuccessPayload>, <ErrorEnvelope>]}`. In Phase 3, `tools/` handlers return `types.CallToolResult(is_error=True, ...)` directly on tool errors so `MCPServer` keeps a flat `outputSchema` on each tool while setting `isError=True` on the wire.

---

## 3. Grouped Tool Surface (20 Tools; Zero Gap-Filling in v1)

Gap-filling (`cobra.flux_analysis.gapfill`) is **explicitly excluded from v1** (`PHASE2_ARCHITECTURE.md` §6.4).

### Summary Index

| # | Group | Tool Name | Cost Class | Execution Lane | `readOnly` / `destructive` / `idempotent` / `openWorld` |
|---|---|---|---|---|---|
| 1 | 1. Lifecycle & I/O | `load_bundled_model` | `seconds` | `in-process` (`textbook`) / `worker_pool` | `false` / `false` / `true` / `false` |
| 2 | 1. Lifecycle & I/O | `load_model_from_file` | `seconds` | `worker_pool` | `false` / `false` / `true` / `false` |
| 3 | 1. Lifecycle & I/O | `load_model_from_string` | `seconds` | `worker_pool` | `false` / `false` / `true` / `false` |
| 4 | 1. Lifecycle & I/O | `load_model_from_bigg` | `seconds` | `worker_pool` | `false` / `false` / `true` / `true` |
| 5 | 1. Lifecycle & I/O | `manage_revisions` | `instant` | `in-process` | `false` / `true` / `true` / `false` |
| 6 | 2. Inspection & Query | `get_model_summary` | `instant` | `in-process` | `true` / `false` / `true` / `false` |
| 7 | 2. Inspection & Query | `query_model_entities` | `instant` | `in-process` | `true` / `false` / `true` / `false` |
| 8 | 2. Inspection & Query | `diff_revisions` | `instant` | `in-process` | `true` / `false` / `true` / `false` |
| 9 | 3. Transactional Batch Edit | `edit_model` | `instant` | `in-process` | `false` / `false` / `true` / `false` |
| 10 | 4. Optimization & Flux | `run_fba` | `instant`–`seconds` | `hybrid` (`<=5k` & `timeout_s<=5` & `solver!="scipy"` in-proc; else `worker_pool`) | `true` / `false` / `true` / `false` |
| 11 | 4. Optimization & Flux | `run_fva` | `seconds`–`minutes` | `worker_pool` (progress + cancel) | `true` / `false` / `true` / `false` |
| 12 | 4. Optimization & Flux | `run_production_envelope` | `seconds` | `worker_pool` | `true` / `false` / `true` / `false` |
| 13 | 4. Optimization & Flux | `run_flux_sampling` | `seconds`–`minutes` | `worker_pool` (progress + cancel) | `true` / `false` / `true` / `false` |
| 14 | 5. Perturbation & Screen | `run_moma_or_room` | `seconds` | `worker_pool` | `true` / `false` / `true` / `false` |
| 15 | 5. Perturbation & Screen | `run_deletion_screen` | `seconds`–`minutes` | `worker_pool` (progress + cancel on `order=2`) | `true` / `false` / `true` / `false` |
| 16 | 6. QC, Comparison, & Diag | `run_model_qc` | `seconds` | `worker_pool` | `true` / `false` / `true` / `false` |
| 17 | 6. QC, Comparison, & Diag | `compare_flux_runs` | `instant` | `in-process` | `true` / `false` / `true` / `false` |
| 18 | 6. QC, Comparison, & Diag | `diagnose_and_verify_fixes` | `seconds`–`minutes` | `worker_pool` | `false` / `false` / `true` / `false` |
| 19 | 7. Provenance & Export | `verify_replay` | `seconds` | `worker_pool` (isolated child) | `true` / `false` / `true` / `false` |
| 20 | 7. Provenance & Export | `export_model_or_script` | `instant`–`seconds` | `in-process` | `false` / `false` / `true` / `false` |

---

### Group 1: Model Lifecycle & I/O

#### 1. `load_bundled_model`
- **Group:** `1. Model Lifecycle & I/O`
- **Purpose:** Load one of COBRApy's offline bundled models (`textbook`, `salmonella`, `iJO1366`) through the 5-stage secured XML pipeline (`probe_3`) and register an immutable root revision in `RevisionStore`. Usable even when `SECURITY_WORKSPACE_DISABLED` is active.
- **MCP `ToolAnnotations`:** `readOnlyHint: false`, `destructiveHint: false`, `idempotentHint: true` (content-addressed SHA-256 deduplicates identical root loads after collision check), `openWorldHint: false`.
- **Cost Class & Lane:** `seconds` (`in-process` for `textbook` ~`0.094s`; `worker_pool` for `iJO1366` ~`2.67s` / `salmonella`, `VERIFIED` in Probe 3).
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["model_name"],
  "properties": {
    "model_name": {
      "type": "string",
      "enum": ["textbook", "salmonella", "iJO1366"],
      "description": "Bundled offline COBRApy model identifier."
    }
  }
}
```
- **Output JSON Schema (`oneOf` `SuccessPayload` | `ErrorEnvelope`):**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "model_id", "sha256", "reactions_count", "metabolites_count", "genes_count", "medium_count", "objective_expression", "objective_direction", "truncated", "total_count", "resource_uri"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "model_id": { "type": "string" },
    "sha256": { "type": "string", "pattern": "^[0-9a-f]{64}$" },
    "reactions_count": { "type": "integer", "minimum": 0 },
    "metabolites_count": { "type": "integer", "minimum": 0 },
    "genes_count": { "type": "integer", "minimum": 0 },
    "medium_count": { "type": "integer", "minimum": 0 },
    "objective_expression": { "type": "string" },
    "objective_direction": { "type": "string", "enum": ["max", "min"] },
    "truncated": { "type": "boolean", "const": false },
    "total_count": { "type": "integer", "minimum": 0 },
    "resource_uri": { "type": "string", "pattern": "^model://rev_[0-9a-f]{12}/summary$" }
  }
}
```
- **Size Policy:** Fixed compact scalar summary (`< 2 KiB` serialized `CallToolResult`); `truncated` is always `false`, `total_count = reactions_count + metabolites_count`, `resource_uri = model://{revision_id}/summary`.
- **Error Cases:** `VALIDATION_SCHEMA_ERROR`, `VALIDATION_INVALID_SBML`, `MODEL_COMPLEXITY_CAP_EXCEEDED`, `MODEL_HASH_COLLISION`, `EXECUTION_WORKER_CRASHED`, `EXECUTION_CONCURRENCY_LIMIT`.

---

#### 2. `load_model_from_file`
- **Group:** `1. Model Lifecycle & I/O`
- **Purpose:** Load a local SBML (`.xml`, `.sbml`, `.xml.gz`, `.gz`) or COBRA JSON (`.json`) model from inside the active workspace root using canonical path containment (`path_guard`), the 5-stage secured XML pipeline (`25 MiB` compressed / `100 MiB` decompressed / `20,000` `rxns + mets` cap), and SHA-256 + structural collision verification.
- **MCP `ToolAnnotations`:** `readOnlyHint: false`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false`.
- **Cost Class & Lane:** `seconds` (`worker_pool`).
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["path"],
  "properties": {
    "path": {
      "type": "string",
      "minLength": 1,
      "maxLength": 1024,
      "description": "Relative or canonical path within the active workspace root."
    },
    "format": {
      "type": "string",
      "enum": ["auto", "sbml", "json"],
      "default": "auto",
      "description": "File format; 'auto' infers from extension/magic bytes."
    }
  }
}
```
- **Output JSON Schema (`oneOf` `SuccessPayload` | `ErrorEnvelope`):**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "model_id", "source_format", "sha256", "reactions_count", "metabolites_count", "genes_count", "detected_encoding", "truncated", "total_count", "resource_uri"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "model_id": { "type": "string" },
    "source_format": { "type": "string", "enum": ["sbml", "sbml_gz", "json"] },
    "sha256": { "type": "string", "pattern": "^[0-9a-f]{64}$" },
    "reactions_count": { "type": "integer", "minimum": 0 },
    "metabolites_count": { "type": "integer", "minimum": 0 },
    "genes_count": { "type": "integer", "minimum": 0 },
    "detected_encoding": { "type": "string" },
    "truncated": { "type": "boolean", "const": false },
    "total_count": { "type": "integer", "minimum": 0 },
    "resource_uri": { "type": "string", "pattern": "^model://rev_[0-9a-f]{12}/summary$" }
  }
}
```
- **Size Policy:** Scalar summary only (`< 2 KiB` serialized `CallToolResult`); `truncated: false`, `total_count = reactions_count + metabolites_count`. Long `libsbml` error logs in `ErrorEnvelope.details` are capped at `<= 1,000` chars + wire budget check `<= 32,768` B.
- **Error Cases:** `SECURITY_WORKSPACE_DISABLED` (when neither MCP `roots` nor `workspace_root` is set), `SECURITY_PATH_TRAVERSAL`, `SECURITY_XML_COMPRESSED_CAP_EXCEEDED`, `SECURITY_XML_DECOMPRESSED_CAP_EXCEEDED`, `SECURITY_XML_SIZE_CAP_EXCEEDED`, `SECURITY_XML_INVALID_GZIP`, `SECURITY_XML_TRUNCATED_GZIP`, `SECURITY_XML_EMPTY_INPUT`, `SECURITY_XML_ENCODING_ERROR`, `SECURITY_XML_DTD_FORBIDDEN`, `SECURITY_XML_PARAM_ENTITY_FORBIDDEN`, `SECURITY_XML_ENTITY_FORBIDDEN`, `SECURITY_XML_SYNTAX_ERROR`, `VALIDATION_SCHEMA_ERROR`, `VALIDATION_INVALID_SBML`, `VALIDATION_INVALID_JSON_MODEL`, `MODEL_COMPLEXITY_CAP_EXCEEDED`, `MODEL_HASH_COLLISION`, `EXECUTION_WORKER_CRASHED`.

---

#### 3. `load_model_from_string`
- **Group:** `1. Model Lifecycle & I/O`
- **Purpose:** Load an inline SBML XML string (or COBRA JSON string) directly into an immutable root revision without requiring a configured `workspace_root`. Enforces the **exact same** size limits (`<= 100 MiB` decoded UTF-8 bytes; note HTTP transport `max_request_body_size` also caps HTTP payloads), 5-stage secured XML pipeline (`<!DOCTYPE`/`<!ENTITY` rejection, encoding/prolog normalization, safe `lxml` parse with `recover=False`, `libsbml` validation), and `<= 20,000` `reactions + metabolites` model-complexity cap as `load_model_from_file`.
- **MCP `ToolAnnotations`:** `readOnlyHint: false`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false`.
- **Cost Class & Lane:** `seconds` (`worker_pool`).
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["content"],
  "properties": {
    "content": { "type": "string", "minLength": 1, "description": "Raw SBML XML string or COBRA JSON string." },
    "format": { "type": "string", "enum": ["sbml", "json"], "default": "sbml" },
    "label": { "type": "string", "maxLength": 128, "default": "inline_model" },
    "solver": { "type": "string", "enum": ["glpk", "highs", "gurobi", "cplex", "scipy"], "default": "glpk" }
  }
}
```
- **Output JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "sha256", "model_id", "format", "reactions_count", "metabolites_count", "genes_count", "truncated", "total_count", "resource_uri"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "sha256": { "type": "string", "pattern": "^[0-9a-f]{64}$" },
    "model_id": { "type": "string" },
    "format": { "type": "string", "enum": ["sbml", "json"] },
    "reactions_count": { "type": "integer", "minimum": 0 },
    "metabolites_count": { "type": "integer", "minimum": 0 },
    "genes_count": { "type": "integer", "minimum": 0 },
    "truncated": { "type": "boolean", "const": false },
    "total_count": { "type": "integer", "minimum": 0 },
    "resource_uri": { "type": "string", "pattern": "^model://rev_[0-9a-f]{12}/summary$" }
  }
}
```
- **Size Policy:** Scalar summary only (`< 2 KiB` serialized `CallToolResult`); `truncated: false`, `total_count = reactions_count + metabolites_count`.
- **Error Cases:** `SECURITY_XML_SIZE_CAP_EXCEEDED`, `SECURITY_XML_EMPTY_INPUT`, `SECURITY_XML_ENCODING_ERROR`, `SECURITY_XML_DTD_FORBIDDEN`, `SECURITY_XML_PARAM_ENTITY_FORBIDDEN`, `SECURITY_XML_ENTITY_FORBIDDEN`, `SECURITY_XML_SYNTAX_ERROR`, `VALIDATION_SCHEMA_ERROR`, `VALIDATION_INVALID_SBML`, `VALIDATION_INVALID_JSON_MODEL`, `MODEL_COMPLEXITY_CAP_EXCEEDED`, `MODEL_HASH_COLLISION`, `EXECUTION_WORKER_CRASHED`.

---

#### 4. `load_model_from_bigg`
- **Group:** `1. Model Lifecycle & I/O`
- **Purpose:** Opt-in fetch of a public GEM from the BiGG Models database (`https://bigg.ucsd.edu/api/v2/models/{bigg_id}/download`), disabled by default unless `allow_bigg_network=true`. Downloaded bytes pass through the exact same bounded-stream and 5-stage secured XML/JSON validators before registering an immutable revision.
- **MCP `ToolAnnotations`:** `readOnlyHint: false`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: true` (external HTTPS call to `bigg.ucsd.edu` when opted in).
- **Cost Class & Lane:** `seconds` (`worker_pool`).
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["bigg_id"],
  "properties": {
    "bigg_id": {
      "type": "string",
      "pattern": "^[A-Za-z0-9_.-]{1,64}$",
      "description": "BiGG model identifier (e.g., 'e_coli_core', 'iJO1366')."
    },
    "format": {
      "type": "string",
      "enum": ["xml.gz", "xml", "json"],
      "default": "xml.gz"
    },
    "timeout_s": {
      "type": "integer",
      "minimum": 1,
      "maximum": 60,
      "default": 20
    }
  }
}
```
- **Output JSON Schema (`oneOf` `SuccessPayload` | `ErrorEnvelope`):**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "model_id", "source_url", "sha256", "reactions_count", "metabolites_count", "genes_count", "truncated", "total_count", "resource_uri"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "model_id": { "type": "string" },
    "source_url": { "type": "string", "pattern": "^https://bigg\\.ucsd\\.edu/" },
    "sha256": { "type": "string", "pattern": "^[0-9a-f]{64}$" },
    "reactions_count": { "type": "integer", "minimum": 0 },
    "metabolites_count": { "type": "integer", "minimum": 0 },
    "genes_count": { "type": "integer", "minimum": 0 },
    "truncated": { "type": "boolean", "const": false },
    "total_count": { "type": "integer", "minimum": 0 },
    "resource_uri": { "type": "string", "pattern": "^model://rev_[0-9a-f]{12}/summary$" }
  }
}
```
- **Size Policy:** Scalar summary (`< 2 KiB` serialized `CallToolResult`); `truncated: false`.
- **Error Cases:** `SECURITY_NETWORK_DISABLED` (default when opt-in flag is off), `SECURITY_NETWORK_HOST_FORBIDDEN`, `SECURITY_XML_COMPRESSED_CAP_EXCEEDED`, `SECURITY_XML_DECOMPRESSED_CAP_EXCEEDED`, `SECURITY_XML_SIZE_CAP_EXCEEDED`, `SECURITY_XML_DTD_FORBIDDEN`, `SECURITY_XML_SYNTAX_ERROR`, `VALIDATION_SCHEMA_ERROR`, `VALIDATION_INVALID_SBML`, `VALIDATION_INVALID_JSON_MODEL`, `MODEL_COMPLEXITY_CAP_EXCEEDED`, `MODEL_HASH_COLLISION`.

---

#### 5. `manage_revisions`
- **Group:** `1. Model Lifecycle & I/O`
- **Purpose:** List active revisions in `RevisionStore`, inspect parent/child lineage and provenance op count for a `revision_id`, or explicitly release a revision branch (`action="release"`). Note: `release` is the only destructive store action; model edits never mutate existing revisions.
- **MCP `ToolAnnotations`:** `readOnlyHint: false` (because `action="release"` frees revision entries), `destructiveHint: true` (when `action="release"`), `idempotentHint: true`, `openWorldHint: false`.
- **Cost Class & Lane:** `instant` (`in-process`).
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["action"],
  "properties": {
    "action": {
      "type": "string",
      "enum": ["list", "info", "release"]
    },
    "revision_id": {
      "type": "string",
      "pattern": "^rev_[0-9a-f]{12}$",
      "description": "Required for 'info' and 'release'."
    },
    "limit": {
      "type": "integer",
      "minimum": 1,
      "maximum": 50,
      "default": 25
    }
  }
}
```
- **Output JSON Schema (`oneOf` `SuccessPayload` | `ErrorEnvelope`):**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["action", "revisions", "truncated", "total_count", "resource_uri"],
  "properties": {
    "action": { "type": "string", "enum": ["list", "info", "release"] },
    "revision_id": { "type": ["string", "null"], "pattern": "^rev_[0-9a-f]{12}$" },
    "released": { "type": ["boolean", "null"] },
    "revisions": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["revision_id", "parent_id", "model_id", "op_count", "sha256"],
        "properties": {
          "revision_id": { "type": "string" },
          "parent_id": { "type": ["string", "null"] },
          "model_id": { "type": "string" },
          "op_count": { "type": "integer", "minimum": 0 },
          "sha256": { "type": "string" }
        }
      }
    },
    "truncated": { "type": "boolean" },
    "total_count": { "type": "integer", "minimum": 0 },
    "resource_uri": { "type": ["string", "null"] }
  }
}
```
- **Size Policy:** `revisions` capped at `limit <= 50` and iteratively halved if `CallToolResult` exceeds `32,768` UTF-8 bytes (`truncated=true`, `total_count` exact). `resource_uri` points to `model://{revision_id}/summary` for `info` (or `null` for `list`/`release`).
- **Error Cases:** `VALIDATION_SCHEMA_ERROR`, `MODEL_REVISION_NOT_FOUND`.

---

### Group 2: Inspection & Query

#### 6. `get_model_summary`
- **Group:** `2. Inspection & Query`
- **Purpose:** Return high-level structural metrics, compartments, active objective, solver readiness (`glpk`, optional `[highs]`/`[qp]`), and exchange-medium overview for `revision_id`.
- **MCP `ToolAnnotations`:** `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false`.
- **Cost Class & Lane:** `instant` (`in-process`).
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" }
  }
}
```
- **Output JSON Schema (`oneOf` `SuccessPayload` | `ErrorEnvelope`):**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "parent_id", "model_id", "sha256", "reactions_count", "metabolites_count", "genes_count", "compartments", "medium_preview", "objective_expression", "objective_direction", "available_solvers", "truncated", "total_count", "resource_uri"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "parent_id": { "type": ["string", "null"] },
    "model_id": { "type": "string" },
    "sha256": { "type": "string" },
    "reactions_count": { "type": "integer", "minimum": 0 },
    "metabolites_count": { "type": "integer", "minimum": 0 },
    "genes_count": { "type": "integer", "minimum": 0 },
    "compartments": { "type": "object", "additionalProperties": { "type": "string" } },
    "medium_preview": { "type": "object", "additionalProperties": { "type": "number" } },
    "objective_expression": { "type": "string" },
    "objective_direction": { "type": "string", "enum": ["max", "min"] },
    "available_solvers": { "type": "array", "items": { "type": "string" } },
    "truncated": { "type": "boolean" },
    "total_count": { "type": "integer", "minimum": 0 },
    "resource_uri": { "type": "string", "pattern": "^model://rev_[0-9a-f]{12}/summary$" }
  }
}
```
- **Size Policy:** `medium_preview` is bounded to top `<= 25` active exchanges (`truncated=true` if `len(medium) > 25`); `objective_expression` is truncated at `1,024` chars if huge; full `CallToolResult` enforced `<= 32,768` UTF-8 bytes.
- **Error Cases:** `VALIDATION_SCHEMA_ERROR`, `MODEL_REVISION_NOT_FOUND`.

---

#### 7. `query_model_entities`
- **Group:** `2. Inspection & Query`
- **Purpose:** Search and filter reactions, metabolites, or genes in `revision_id` by substring, subsystem, compartment, or exchange/blocked flags, returning bounded top-N records + paginated `model://` resource link.
- **MCP `ToolAnnotations`:** `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false`.
- **Cost Class & Lane:** `instant` (`in-process`).
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "entity_type"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "entity_type": { "type": "string", "enum": ["reactions", "metabolites", "genes"] },
    "query": { "type": ["string", "null"], "maxLength": 128, "default": null, "description": "Case-insensitive substring match on id or name." },
    "subsystem": { "type": ["string", "null"], "maxLength": 128, "default": null },
    "compartment": { "type": ["string", "null"], "maxLength": 32, "default": null },
    "only_exchanges": { "type": "boolean", "default": false },
    "offset": { "type": "integer", "minimum": 0, "default": 0 },
    "limit": { "type": "integer", "minimum": 1, "maximum": 50, "default": 20 }
  }
}
```
- **Output JSON Schema (`oneOf` `SuccessPayload` | `ErrorEnvelope`):**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "entity_type", "offset", "items", "truncated", "total_count", "resource_uri"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "entity_type": { "type": "string", "enum": ["reactions", "metabolites", "genes"] },
    "offset": { "type": "integer", "minimum": 0 },
    "items": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["id", "name"],
        "properties": {
          "id": { "type": "string" },
          "name": { "type": "string" },
          "compartment": { "type": ["string", "null"] },
          "formula": { "type": ["string", "null"] },
          "charge": { "type": ["integer", "null"] },
          "lower_bound": { "type": ["number", "null"] },
          "upper_bound": { "type": ["number", "null"] },
          "subsystem": { "type": ["string", "null"] },
          "gene_reaction_rule": { "type": ["string", "null"] },
          "reaction_ids": { "type": ["array", "null"], "items": { "type": "string" } }
        }
      }
    },
    "truncated": { "type": "boolean" },
    "total_count": { "type": "integer", "minimum": 0 },
    "resource_uri": { "type": "string" }
  }
}
```
- **Size Policy:** Maximum `50` items requested; `items` is halved dynamically if serialized `CallToolResult` exceeds `32,768` UTF-8 bytes. `truncated = (offset + len(items)) < total_count`. `resource_uri = model://{revision_id}/{entity_type}`.
- **Error Cases:** `VALIDATION_SCHEMA_ERROR`, `MODEL_REVISION_NOT_FOUND`, `RESOURCE_OFFSET_OUT_OF_RANGE`.

---

#### 8. `diff_revisions`
- **Group:** `2. Inspection & Query`
- **Purpose:** Compute deterministic structural difference (added/removed/modified reactions, bounds, medium, objective, genes) between `base_revision_id` and `target_revision_id`.
- **MCP `ToolAnnotations`:** `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false`.
- **Cost Class & Lane:** `instant` (`in-process`).
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["base_revision_id", "target_revision_id"],
  "properties": {
    "base_revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "target_revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "top_n": { "type": "integer", "minimum": 1, "maximum": 50, "default": 25 }
  }
}
```
- **Output JSON Schema (`oneOf` `SuccessPayload` | `ErrorEnvelope`):**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "base_revision_id", "target_revision_id", "identical", "summary_counts", "changes_preview", "truncated", "total_count", "resource_uri"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$", "description": "Equal to target_revision_id." },
    "base_revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "target_revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "identical": { "type": "boolean" },
    "summary_counts": {
      "type": "object",
      "additionalProperties": false,
      "required": ["reactions_added", "reactions_removed", "bounds_changed", "medium_changed", "objective_changed"],
      "properties": {
        "reactions_added": { "type": "integer", "minimum": 0 },
        "reactions_removed": { "type": "integer", "minimum": 0 },
        "bounds_changed": { "type": "integer", "minimum": 0 },
        "medium_changed": { "type": "integer", "minimum": 0 },
        "objective_changed": { "type": "boolean" }
      }
    },
    "changes_preview": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["entity_type", "entity_id", "field", "before", "after"],
        "properties": {
          "entity_type": { "type": "string", "enum": ["reaction", "metabolite", "gene", "medium", "objective"] },
          "entity_id": { "type": "string" },
          "field": { "type": "string" },
          "before": { "type": ["string", "number", "boolean", "null"] },
          "after": { "type": ["string", "number", "boolean", "null"] }
        }
      }
    },
    "truncated": { "type": "boolean" },
    "total_count": { "type": "integer", "minimum": 0 },
    "resource_uri": { "type": "string" }
  }
}
```
- **Size Policy:** `changes_preview` bounded by `top_n <= 50` and iteratively halved to keep serialized `CallToolResult <= 32,768` UTF-8 bytes; full diff readable via `model://{base_revision_id}/diff/{target_revision_id}`.
- **Error Cases:** `VALIDATION_SCHEMA_ERROR`, `MODEL_REVISION_NOT_FOUND`.

---

### Group 3: Transactional Batch Editing (Single Atomic Tool)

Group 3 exposes **one** copy-on-write transactional batch-edit tool (`edit_model`) that replaces separate bounds, medium, knockout, and structural-edit tools. It **validates the entire batch upfront** before committing any change; on any validation or complexity error, the parent `revision_id` remains untouched and no child revision is created. On success, it returns the new content-addressed child `revision_id`, a complete structured edit `diff`, and `script://{revision_id}/replay.py`.

#### 9. `edit_model`
- **Group:** `3. Transactional Batch Editing`
- **Purpose:** Atomically apply a batch of edits—reaction bounds, objective expression/direction, medium uptake limits (`patch` or `replace`, strictly positive uptake magnitudes), gene knockouts (via COBRApy GPR boolean rules), reaction knockouts, reaction additions (via either a clear reaction `formula` string such as `"atp_c + glc__D_c -> adp_c + g6p_c + h_c"` / `"<=>"` OR an unambiguous `stoichiometry` dict `{met_id: coeff}`), and reaction removals—to a forked copy of `revision_id`. All edits are validated as a unit before committing; any failure aborts atomically leaving the parent revision unchanged. Strictly manual/explicit edits (zero gap-filling).
- **MCP `ToolAnnotations`:** `readOnlyHint: false`, `destructiveHint: false` (parent revision is immutable), `idempotentHint: true` (deterministic content-addressed child SHA-256 for identical parent + batch), `openWorldHint: false`.
- **Cost Class & Lane:** `instant` (`in-process`; copy-on-write fork, no mutation of parent).
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id"],
  "minProperties": 2,
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "bounds": {
      "type": "array",
      "maxItems": 200,
      "default": [],
      "description": "Reaction flux bound updates (must satisfy finite lower_bound <= upper_bound).",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["reaction_id"],
        "properties": {
          "reaction_id": { "type": "string", "minLength": 1 },
          "lower_bound": { "type": ["number", "null"] },
          "upper_bound": { "type": ["number", "null"] }
        }
      }
    },
    "objective": {
      "type": ["object", "null"],
      "additionalProperties": false,
      "default": null,
      "description": "Set linear objective coefficients and optimization direction.",
      "properties": {
        "coefficients": {
          "type": "object",
          "minProperties": 1,
          "additionalProperties": { "type": "number" }
        },
        "direction": { "type": "string", "enum": ["max", "min"], "default": "max" }
      }
    },
    "medium": {
      "type": ["object", "null"],
      "additionalProperties": false,
      "default": null,
      "description": "Update model.medium using positive uptake magnitudes (COBRApy convention: EX_* lower_bound = -uptake).",
      "required": ["exchanges"],
      "properties": {
        "mode": { "type": "string", "enum": ["patch", "replace"], "default": "patch" },
        "exchanges": {
          "type": "object",
          "minProperties": 1,
          "maxProperties": 200,
          "additionalProperties": { "type": "number", "minimum": 0.0 }
        }
      }
    },
    "knockout_genes": {
      "type": "array",
      "maxItems": 200,
      "default": [],
      "description": "Gene IDs to knock out via COBRApy GPR boolean evaluation.",
      "items": { "type": "string", "minLength": 1 }
    },
    "knockout_reactions": {
      "type": "array",
      "maxItems": 200,
      "default": [],
      "description": "Reaction IDs to knock out (sets bounds to [0.0, 0.0]).",
      "items": { "type": "string", "minLength": 1 }
    },
    "add_reactions": {
      "type": "array",
      "maxItems": 50,
      "default": [],
      "description": "Reactions to add. Each item MUST supply either 'formula' OR 'stoichiometry' (mutually exclusive).",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["id"],
        "oneOf": [
          { "required": ["formula"] },
          { "required": ["stoichiometry"] }
        ],
        "properties": {
          "id": { "type": "string", "minLength": 1 },
          "name": { "type": "string", "default": "" },
          "formula": {
            "type": "string",
            "minLength": 3,
            "description": "Reaction formula string (e.g. 'atp_c + glc__D_c -> adp_c + g6p_c + h_c' or '<=>' for reversible)."
          },
          "stoichiometry": {
            "type": "object",
            "minProperties": 1,
            "description": "Unambiguous metabolite_id -> stoichiometric coefficient map (negative=reactant, positive=product).",
            "additionalProperties": { "type": "number" }
          },
          "lower_bound": { "type": ["number", "null"], "default": null },
          "upper_bound": { "type": ["number", "null"], "default": null },
          "gene_reaction_rule": { "type": "string", "default": "" },
          "subsystem": { "type": "string", "default": "" }
        }
      }
    },
    "remove_reactions": {
      "type": "array",
      "maxItems": 100,
      "default": [],
      "description": "Reaction IDs to remove from the model.",
      "items": { "type": "string", "minLength": 1 }
    },
    "comment": {
      "type": "string",
      "maxLength": 256,
      "default": "",
      "description": "Optional provenance annotation emitted as a comment in script://{revision_id}/replay.py."
    }
  }
}
```
- **Output JSON Schema (`oneOf` `SuccessPayload` | `ErrorEnvelope`):**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "parent_revision_id", "sha256", "reactions_count", "metabolites_count", "genes_count", "objective_expression", "objective_direction", "diff", "truncated", "total_count", "resource_uri", "replay_script_uri"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "parent_revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "sha256": { "type": "string", "pattern": "^[0-9a-f]{64}$" },
    "reactions_count": { "type": "integer", "minimum": 0 },
    "metabolites_count": { "type": "integer", "minimum": 0 },
    "genes_count": { "type": "integer", "minimum": 0 },
    "objective_expression": { "type": "string" },
    "objective_direction": { "type": "string", "enum": ["max", "min"] },
    "diff": {
      "type": "object",
      "additionalProperties": false,
      "required": ["bounds_changed", "medium_changed", "genes_knocked_out", "reactions_disabled_by_ko", "reactions_added", "reactions_removed", "objective_changed"],
      "properties": {
        "bounds_changed": {
          "type": "array",
          "items": {
            "type": "object",
            "additionalProperties": false,
            "required": ["reaction_id", "old_bounds", "new_bounds"],
            "properties": {
              "reaction_id": { "type": "string" },
              "old_bounds": { "type": "array", "items": { "type": "number" }, "minItems": 2, "maxItems": 2 },
              "new_bounds": { "type": "array", "items": { "type": "number" }, "minItems": 2, "maxItems": 2 }
            }
          }
        },
        "medium_changed": {
          "type": "array",
          "items": {
            "type": "object",
            "additionalProperties": false,
            "required": ["exchange_id", "old_uptake", "new_uptake"],
            "properties": {
              "exchange_id": { "type": "string" },
              "old_uptake": { "type": ["number", "null"] },
              "new_uptake": { "type": ["number", "null"] }
            }
          }
        },
        "genes_knocked_out": { "type": "array", "items": { "type": "string" } },
        "reactions_disabled_by_ko": { "type": "array", "items": { "type": "string" } },
        "reactions_added": { "type": "array", "items": { "type": "string" } },
        "reactions_removed": { "type": "array", "items": { "type": "string" } },
        "objective_changed": { "type": "boolean" }
      }
    },
    "truncated": { "type": "boolean" },
    "total_count": { "type": "integer", "minimum": 0 },
    "resource_uri": { "type": "string", "pattern": "^model://rev_[0-9a-f]{12}/diff/rev_[0-9a-f]{12}$" },
    "replay_script_uri": { "type": "string", "pattern": "^script://rev_[0-9a-f]{12}/replay\\.py$" }
  }
}
```
- **Size Policy:** Diff arrays are bounded and iteratively halved if serialized `CallToolResult > 32,768` UTF-8 bytes (`truncated=true`, `total_count` = total individual diff entries). Complete diff is always readable via `model://{parent_revision_id}/diff/{revision_id}`. Rejects batches whose resulting `reactions_count + metabolites_count > 20,000`.
- **Error Cases:** `VALIDATION_SCHEMA_ERROR`, `VALIDATION_UNKNOWN_ENTITY`, `VALIDATION_INVALID_BOUNDS`, `VALIDATION_INVALID_FORMULA`, `MODEL_REVISION_NOT_FOUND`, `MODEL_COMPLEXITY_CAP_EXCEEDED`, `MODEL_HASH_COLLISION`.

---

### Group 4: Core Optimization & Flux Analysis

#### 10. `run_fba`
- **Group:** `4. Core Optimization & Flux Analysis`
- **Purpose:** Run Flux Balance Analysis (`fba`) or Parsimonious FBA (`pfba`) on `revision_id` with `glpk` default (`scipy` never default), returning objective value, solver status, top-N largest fluxes, and `run_id` / `run://{run_id}/fluxes`.
- **MCP `ToolAnnotations`:** `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false`.
- **Cost Class & Lane:** `instant` (`in-process` ONLY when `reactions + metabolites <= 5,000`, `timeout_s <= 5`, and `solver != "scipy"`); `seconds` (`worker_pool` otherwise; `scipy` always routes to `worker_pool` per `PHASE2_ARCHITECTURE.md` §4.2/§6.2).
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "method": { "type": "string", "enum": ["fba", "pfba"], "default": "fba" },
    "fraction_of_optimum": { "type": "number", "exclusiveMinimum": 0.0, "maximum": 1.0, "default": 1.0 },
    "objective_sense": { "type": ["string", "null"], "enum": ["max", "min", null], "default": null },
    "solver": { "type": "string", "enum": ["glpk", "highs", "gurobi", "cplex", "scipy"], "default": "glpk" },
    "timeout_s": { "type": "integer", "minimum": 1, "maximum": 120, "default": 10 },
    "top_n": { "type": "integer", "minimum": 0, "maximum": 50, "default": 20 }
  }
}
```
- **Output JSON Schema (`oneOf` `SuccessPayload` | `ErrorEnvelope`):**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "run_id", "method", "solver", "status", "objective_value", "elapsed_s", "top_fluxes", "truncated", "total_count", "resource_uri"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "run_id": { "type": "string", "pattern": "^run_[0-9a-f]{12}$" },
    "method": { "type": "string", "enum": ["fba", "pfba"] },
    "solver": { "type": "string" },
    "status": { "type": "string", "enum": ["optimal"] },
    "objective_value": { "type": "number" },
    "elapsed_s": { "type": "number", "minimum": 0.0 },
    "top_fluxes": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["reaction_id", "flux"],
        "properties": {
          "reaction_id": { "type": "string" },
          "flux": { "type": "number" }
        }
      }
    },
    "truncated": { "type": "boolean" },
    "total_count": { "type": "integer", "minimum": 0 },
    "resource_uri": { "type": "string", "pattern": "^run://run_[0-9a-f]{12}/fluxes$" }
  }
}
```
- **Size Policy:** Full flux vector stored in `RunStore` (`run://{run_id}/fluxes`); `top_fluxes` sorted by `abs(flux)` descending, capped at `top_n <= 50` and iteratively halved to enforce `CallToolResult <= 32,768` UTF-8 bytes (`truncated = len(top_fluxes) < total_count`).
- **Error Cases:** `VALIDATION_SCHEMA_ERROR`, `MODEL_REVISION_NOT_FOUND`, `MODEL_NO_OBJECTIVE`, `SOLVER_INFEASIBLE`, `SOLVER_UNBOUNDED`, `SOLVER_TIMEOUT`, `SOLVER_UNAVAILABLE`, `SOLVER_ERROR`, `EXECUTION_WORKER_KILLED`, `EXECUTION_WORKER_CRASHED`, `EXECUTION_CONCURRENCY_LIMIT`.

---

#### 11. `run_fva`
- **Group:** `4. Core Optimization & Flux Analysis`
- **Purpose:** Run Flux Variability Analysis (`cobra.flux_analysis.flux_variability_analysis`) across selected reactions (or all reactions inside worker pool) with optional loopless modes (`null`, `'fastSNP'`, `'cycleFreeFlux'`), persisting full `[minimum, maximum]` table to `run://{run_id}/table`. Emits MCP `notifications/progress` per reaction batch (`PHASE2_ARCHITECTURE.md` §4.5) and supports immediate worker cancellation (`EXECUTION_CANCELLED`). Non-optimal solver statuses are rejected (never returned as valid flux intervals).
- **MCP `ToolAnnotations`:** `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false`.
- **Cost Class & Lane:** `seconds` (reaction subset) or `minutes` (genome-scale all reactions / loopless `'fastSNP'` or `'cycleFreeFlux'`) — always `worker_pool` with MCP progress notifications, cancellation, and two-stage timeout -> Windows `TerminateProcess` / POSIX `SIGKILL` protection.
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "reaction_ids": {
      "type": ["array", "null"],
      "maxItems": 2000,
      "items": { "type": "string", "minLength": 1 },
      "default": null,
      "description": "Null runs all reactions; recommended subset for large GEMs."
    },
    "fraction_of_optimum": { "type": "number", "minimum": 0.0, "maximum": 1.0, "default": 1.0 },
    "loopless": { "type": ["string", "null"], "enum": [null, "fastSNP", "cycleFreeFlux"], "default": null, "description": "COBRApy 0.32.1 non-deprecated loopless mode (boolean loopless is deprecated)." },
    "pfba_factor": { "type": ["number", "null"], "minimum": 1.0, "default": null },
    "solver": { "type": "string", "enum": ["glpk", "highs", "gurobi", "cplex"], "default": "glpk" },
    "timeout_s": { "type": "integer", "minimum": 1, "maximum": 300, "default": 30 },
    "top_n": { "type": "integer", "minimum": 0, "maximum": 50, "default": 20 }
  }
}
```
- **Output JSON Schema (`oneOf` `SuccessPayload` | `ErrorEnvelope`):**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "run_id", "solver", "elapsed_s", "blocked_count", "fixed_count", "flexible_count", "top_flexible", "truncated", "total_count", "resource_uri"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "run_id": { "type": "string", "pattern": "^run_[0-9a-f]{12}$" },
    "solver": { "type": "string" },
    "elapsed_s": { "type": "number", "minimum": 0.0 },
    "blocked_count": { "type": "integer", "minimum": 0 },
    "fixed_count": { "type": "integer", "minimum": 0 },
    "flexible_count": { "type": "integer", "minimum": 0 },
    "top_flexible": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["reaction_id", "minimum", "maximum", "span"],
        "properties": {
          "reaction_id": { "type": "string" },
          "minimum": { "type": "number" },
          "maximum": { "type": "number" },
          "span": { "type": "number", "minimum": 0.0 }
        }
      }
    },
    "truncated": { "type": "boolean" },
    "total_count": { "type": "integer", "minimum": 0 },
    "resource_uri": { "type": "string", "pattern": "^run://run_[0-9a-f]{12}/table$" }
  }
}
```
- **Size Policy:** Full FVA table written to `run://{run_id}/table`; `top_flexible` sorted by `span` descending (`top_n <= 50`, iteratively halved to enforce `CallToolResult <= 32,768` UTF-8 bytes).
- **Error Cases:** `VALIDATION_SCHEMA_ERROR`, `VALIDATION_UNKNOWN_ENTITY`, `MODEL_REVISION_NOT_FOUND`, `MODEL_NO_OBJECTIVE`, `SOLVER_INFEASIBLE`, `SOLVER_UNBOUNDED`, `SOLVER_TIMEOUT`, `SOLVER_UNAVAILABLE`, `SOLVER_ERROR`, `EXECUTION_CANCELLED`, `EXECUTION_WORKER_KILLED`, `EXECUTION_WORKER_CRASHED`, `EXECUTION_CONCURRENCY_LIMIT`.

---

#### 12. `run_production_envelope`
- **Group:** `4. Core Optimization & Flux Analysis`
- **Purpose:** Compute a 1D or 2D production envelope (`cobra.flux_analysis.production_envelope`) over 1–2 reactions with bounded grid points (`<= 50`), persisting the full coordinate table to `run://{run_id}/table`.
- **MCP `ToolAnnotations`:** `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false`.
- **Cost Class & Lane:** `seconds` (`worker_pool`).
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "reactions"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "reactions": {
      "type": "array",
      "minItems": 1,
      "maxItems": 2,
      "items": { "type": "string", "minLength": 1 }
    },
    "objective": { "type": ["string", "null"], "default": null },
    "points": { "type": "integer", "minimum": 5, "maximum": 50, "default": 20 },
    "solver": { "type": "string", "enum": ["glpk", "highs", "gurobi", "cplex"], "default": "glpk" },
    "timeout_s": { "type": "integer", "minimum": 1, "maximum": 120, "default": 20 }
  }
}
```
- **Output JSON Schema (`oneOf` `SuccessPayload` | `ErrorEnvelope`):**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "run_id", "reactions", "elapsed_s", "rows_preview", "truncated", "total_count", "resource_uri"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "run_id": { "type": "string", "pattern": "^run_[0-9a-f]{12}$" },
    "reactions": { "type": "array", "items": { "type": "string" } },
    "elapsed_s": { "type": "number", "minimum": 0.0 },
    "rows_preview": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["carbon_flux", "minimum", "maximum", "status"],
        "properties": {
          "carbon_flux": { "type": "number" },
          "secondary_flux": { "type": ["number", "null"] },
          "minimum": { "type": "number" },
          "maximum": { "type": "number" },
          "status": { "type": "string" }
        }
      }
    },
    "truncated": { "type": "boolean" },
    "total_count": { "type": "integer", "minimum": 0 },
    "resource_uri": { "type": "string", "pattern": "^run://run_[0-9a-f]{12}/table$" }
  }
}
```
- **Size Policy:** Full envelope persisted at `run://{run_id}/table`; `rows_preview` halved dynamically if serialized `CallToolResult > 32,768` B (`total_count` exact, up to `2,500` rows for 2D `50x50`).
- **Error Cases:** `VALIDATION_SCHEMA_ERROR`, `VALIDATION_UNKNOWN_ENTITY`, `MODEL_REVISION_NOT_FOUND`, `SOLVER_INFEASIBLE`, `SOLVER_TIMEOUT`, `SOLVER_UNAVAILABLE`, `SOLVER_ERROR`, `EXECUTION_WORKER_KILLED`, `EXECUTION_WORKER_CRASHED`.

---

#### 13. `run_flux_sampling`
- **Group:** `4. Core Optimization & Flux Analysis`
- **Purpose:** Sample the feasible steady-state flux space of `revision_id` using `cobra.sampling.sample` (`method="optgp"` or `"achr"`, `processes=1` inside worker to prevent nested multiprocessing deadlocks on Windows) with an explicit RNG `seed` for reproducibility (pinned `numpy` + `cobra` + OS). Emits MCP `notifications/progress` per sample batch (`PHASE2_ARCHITECTURE.md` §4.5) and supports worker cancellation (`EXECUTION_CANCELLED`). Catches `numpy.linalg.LinAlgError` (empirically observed `SVD did not converge` on un-reduced `iYS1720`, `VERIFIED` in Phase 1) and returns `SOLVER_NUMERICAL_INSTABILITY` with actionable hints rather than an unhandled crash.
- **MCP `ToolAnnotations`:** `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true` (deterministic for fixed `seed` on pinned runtime), `openWorldHint: false`.
- **Cost Class & Lane:** `seconds`–`minutes` (`worker_pool` with progress notifications & cancellation).
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "n_samples": { "type": "integer", "minimum": 10, "maximum": 10000, "default": 200 },
    "method": { "type": "string", "enum": ["optgp", "achr"], "default": "optgp" },
    "thinning": { "type": "integer", "minimum": 1, "maximum": 1000, "default": 100 },
    "seed": { "type": "integer", "minimum": 0, "maximum": 2147483647, "default": 42 },
    "reaction_ids": {
      "type": ["array", "null"],
      "maxItems": 200,
      "default": null,
      "description": "Optional subset of reactions to include in top-N summary preview (full matrix still persisted in RunStore).",
      "items": { "type": "string", "minLength": 1 }
    },
    "solver": { "type": "string", "enum": ["glpk", "highs", "gurobi", "cplex", "scipy"], "default": "glpk" },
    "timeout_s": { "type": "number", "exclusiveMinimum": 0, "maximum": 600, "default": 300 },
    "top_n": { "type": "integer", "minimum": 0, "maximum": 50, "default": 20 }
  }
}
```
- **Output JSON Schema (`oneOf` `SuccessPayload` | `ErrorEnvelope`):**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["run_id", "revision_id", "method", "n_samples", "thinning", "seed", "solver", "elapsed_s", "reaction_stats_preview", "truncated", "total_count", "resource_uri"],
  "properties": {
    "run_id": { "type": "string", "pattern": "^run_[0-9a-f]{12}$" },
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "method": { "type": "string", "enum": ["optgp", "achr"] },
    "n_samples": { "type": "integer", "minimum": 10 },
    "thinning": { "type": "integer", "minimum": 1 },
    "seed": { "type": "integer" },
    "solver": { "type": "string" },
    "elapsed_s": { "type": "number" },
    "reaction_stats_preview": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["reaction_id", "mean", "std", "min", "q25", "median", "q75", "max"],
        "properties": {
          "reaction_id": { "type": "string" },
          "mean": { "type": "number" },
          "std": { "type": "number" },
          "min": { "type": "number" },
          "q25": { "type": "number" },
          "median": { "type": "number" },
          "q75": { "type": "number" },
          "max": { "type": "number" }
        }
      }
    },
    "truncated": { "type": "boolean" },
    "total_count": { "type": "integer", "minimum": 0 },
    "resource_uri": { "type": "string", "pattern": "^run://run_[0-9a-f]{12}/samples$" }
  }
}
```
- **Size Policy:** Full sample summary and raw draws persisted in `RunStore` at `run://{run_id}/samples`; `reaction_stats_preview` ranked by highest `std` (or filtered by `reaction_ids`) and halved if serialized `CallToolResult > 32,768` UTF-8 bytes (`truncated`, `total_count` exact).
- **Error Cases:** `VALIDATION_SCHEMA_ERROR`, `VALIDATION_UNKNOWN_ENTITY`, `MODEL_REVISION_NOT_FOUND`, `SOLVER_INFEASIBLE`, `SOLVER_UNBOUNDED`, `SOLVER_NUMERICAL_INSTABILITY`, `SOLVER_TIMEOUT`, `SOLVER_UNAVAILABLE`, `SOLVER_ERROR`, `EXECUTION_CANCELLED`, `EXECUTION_WORKER_KILLED`, `EXECUTION_WORKER_CRASHED`, `EXECUTION_CONCURRENCY_LIMIT`.

---

### Group 5: Perturbation & Screening

#### 14. `run_moma_or_room`
- **Group:** `5. Perturbation & Screening`
- **Purpose:** Compute metabolic response of a perturbed `revision_id` relative to a wild-type `reference_revision_id` (or `reference_run_id`) using:
  - **Linear MOMA (`method="moma", linear=True`, default):** runs on `glpk` (`VERIFIED` in Probe 2: `textbook` `PFK` KO solves to `optimal`, `obj=288.040984`).
  - **Quadratic MOMA (`method="moma", linear=False`):** requires `[qp]` (`osqp` + `highspy` `optlang.hybrid_interface`, `VERIFIED` in Probe 2: `obj=2633.840793`, `Biomass_Ecoli_core=0.208027`) or `gurobi`/`cplex`; raises **`SOLVER_QP_UNAVAILABLE`** when `highspy` or `osqp` is absent (`VERIFIED` in Probe 2 Phase A).
  - **ROOM (`method="room"`):** MILP minimal-flux-change perturbation on `glpk`/`highs`.
- **MCP `ToolAnnotations`:** `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false`.
- **Cost Class & Lane:** `seconds` (`worker_pool`; guarantees solver context isolation so temporary `hybrid` solver switch never leaks).
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$", "description": "Perturbed/mutant revision." },
    "reference_revision_id": { "type": ["string", "null"], "pattern": "^rev_[0-9a-f]{12}$", "default": null, "description": "Wild-type revision; defaults to parent/root if omitted." },
    "reference_run_id": { "type": ["string", "null"], "pattern": "^run_[0-9a-f]{12}$", "default": null, "description": "Optional existing FBA/pFBA run_id for reference fluxes." },
    "method": { "type": "string", "enum": ["moma", "room"], "default": "moma" },
    "linear": { "type": "boolean", "default": true, "description": "For MOMA: true=linear LP (glpk default); false=quadratic QP (requires [qp] = osqp + highspy)." },
    "delta": { "type": "number", "minimum": 0.0, "default": 0.03, "description": "ROOM relative tolerance." },
    "epsilon": { "type": "number", "minimum": 0.0, "default": 0.001, "description": "ROOM absolute tolerance." },
    "solver": { "type": "string", "enum": ["glpk", "highs", "hybrid", "gurobi", "cplex"], "default": "glpk" },
    "timeout_s": { "type": "integer", "minimum": 1, "maximum": 180, "default": 20 },
    "top_n": { "type": "integer", "minimum": 0, "maximum": 50, "default": 20 }
  }
}
```
- **Output JSON Schema (`oneOf` `SuccessPayload` | `ErrorEnvelope`):**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "run_id", "method", "linear", "active_solver", "status", "objective_value", "elapsed_s", "top_flux_deltas", "truncated", "total_count", "resource_uri"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "run_id": { "type": "string", "pattern": "^run_[0-9a-f]{12}$" },
    "method": { "type": "string", "enum": ["moma", "room"] },
    "linear": { "type": "boolean" },
    "active_solver": { "type": "string" },
    "status": { "type": "string", "enum": ["optimal"] },
    "objective_value": { "type": "number" },
    "elapsed_s": { "type": "number", "minimum": 0.0 },
    "top_flux_deltas": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["reaction_id", "flux", "ref_flux", "delta"],
        "properties": {
          "reaction_id": { "type": "string" },
          "flux": { "type": "number" },
          "ref_flux": { "type": "number" },
          "delta": { "type": "number" }
        }
      }
    },
    "truncated": { "type": "boolean" },
    "total_count": { "type": "integer", "minimum": 0 },
    "resource_uri": { "type": "string", "pattern": "^run://run_[0-9a-f]{12}/fluxes$" }
  }
}
```
- **Size Policy:** Full flux map stored in `run://{run_id}/fluxes`; `top_flux_deltas` sorted by `abs(delta)` descending and iteratively halved to guarantee `CallToolResult <= 32,768` UTF-8 bytes.
- **Error Cases:** `VALIDATION_SCHEMA_ERROR`, `MODEL_REVISION_NOT_FOUND`, `RESOURCE_RUN_NOT_FOUND`, `RESOURCE_RUN_EXPIRED`, `SOLVER_QP_UNAVAILABLE` (`linear=False` without `osqp`+`highspy` or commercial QP), `SOLVER_UNAVAILABLE`, `SOLVER_INFEASIBLE`, `SOLVER_TIMEOUT`, `SOLVER_ERROR`, `EXECUTION_WORKER_KILLED`, `EXECUTION_WORKER_CRASHED`.

---

#### 15. `run_deletion_screen`
- **Group:** `5. Perturbation & Screening`
- **Purpose:** Run single (`order=1`) or double (`order=2`, bounded `target_ids <= 50`) gene or reaction knockout screen using `fba`, `linear_moma`, `moma` (requires `[qp]`), or `room`, persisting the full phenotype table to `run://{run_id}/table`. Emits MCP `notifications/progress` per target chunk on long screens (especially `order=2` double knockouts, `PHASE2_ARCHITECTURE.md` §4.5) and supports immediate worker cancellation (`EXECUTION_CANCELLED`).
- **Outcome Classification & Solver-Status Rules (`ASSUMED`):**
  1. **Wild-type baseline prerequisite:** Baseline `revision_id` MUST solve to `solver_status == "optimal"` with `wildtype_growth > 0` before screening; otherwise the entire call fails with `SOLVER_INFEASIBLE`, `SOLVER_UNBOUNDED`, or `MODEL_NO_OBJECTIVE`.
  2. **Per-target raw `solver_status` preservation:** Every knockout record preserves its exact `solver_status` from `["optimal", "infeasible", "unbounded", "time_limit", "numeric", "worker_error", "unknown"]` alongside its scientific `outcome` from `["lethal", "impaired", "neutral", "solver_failure"]`.
  3. **`optimal` targets:** `growth` is the optimal objective (`float`), `growth_ratio = growth / wildtype_growth`. Classified as `"lethal"` iff `growth <= growth_threshold` (default `1e-6`, counted in both `lethal_count` and `lethal_zero_growth_count`); `"impaired"` iff `growth > growth_threshold` and `growth_ratio < impaired_ratio` (default `0.95`); `"neutral"` iff `growth_ratio >= impaired_ratio`.
  4. **`infeasible` targets:** `growth = null` and `growth_ratio = null` (never fabricate `0.0`). Because the wild-type model was verified `optimal` and a knockout strictly tightens affected reaction bounds to `[0, 0]`, infeasibility establishes that mandatory non-zero constraints (e.g., `ATPM`) cannot be met without the target. When `treat_infeasible_as_lethal=true` (default), `outcome = "lethal"` (counted in both `lethal_count` and `lethal_infeasible_count` so callers can distinguish zero-growth optimal from infeasible-lethal); when `treat_infeasible_as_lethal=false`, `outcome = "solver_failure"` (inconclusive, counted in `solver_failure_count`).
  5. **All other non-optimal statuses (`time_limit`, `unbounded`, `numeric`, `worker_error`, `unknown`):** `growth = null`, `growth_ratio = null`, `outcome = "solver_failure"`, counted **ONLY** in `solver_failure_count`. **Never** classify a timeout, unbounded result, numerical failure, worker crash, or unknown solver status as `lethal`, `impaired`, or `neutral`.
  6. **Overall run behavior on solver failures:** When `0 < solver_failure_count < total_count`, the run succeeds with `run_status = "completed_with_solver_failures"` and `has_solver_failures = true` (vs `run_status = "completed"` when `solver_failure_count == 0`). When **all** targets fail (`solver_failure_count == total_count`) or the overall screen times out / is cancelled, the tool returns an error (`SOLVER_ERROR`, `SOLVER_TIMEOUT`, `EXECUTION_CANCELLED`, or `EXECUTION_WORKER_KILLED`) rather than a success payload.
- **MCP `ToolAnnotations`:** `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false`.
- **Cost Class & Lane:** `seconds` (single KO on core/subset) or `minutes` (genome-scale / double KO) — always `worker_pool` with progress notifications and cancellation.
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "target_type"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "target_type": { "type": "string", "enum": ["gene", "reaction"] },
    "order": { "type": "integer", "enum": [1, 2], "default": 1 },
    "target_ids": {
      "type": ["array", "null"],
      "maxItems": 500,
      "items": { "type": "string", "minLength": 1 },
      "default": null,
      "description": "Null screens all targets for order=1; required (<= 50 items) when order=2."
    },
    "method": { "type": "string", "enum": ["fba", "linear_moma", "moma", "room"], "default": "fba" },
    "growth_threshold": { "type": "number", "minimum": 0.0, "default": 1e-6, "description": "Optimal knockouts with growth <= growth_threshold are classified as lethal (zero-growth)." },
    "impaired_ratio": { "type": "number", "exclusiveMinimum": 0.0, "maximum": 1.0, "default": 0.95, "description": "Optimal knockouts with growth > growth_threshold and growth_ratio < impaired_ratio are classified as impaired." },
    "treat_infeasible_as_lethal": { "type": "boolean", "default": true, "description": "When true, infeasible knockouts on a feasible wild-type baseline are classified as lethal (tracked separately in lethal_infeasible_count); when false, classified as solver_failure." },
    "solver": { "type": "string", "enum": ["glpk", "highs", "gurobi", "cplex"], "default": "glpk" },
    "timeout_s": { "type": "integer", "minimum": 1, "maximum": 300, "default": 60 },
    "top_n": { "type": "integer", "minimum": 0, "maximum": 50, "default": 20 }
  }
}
```
- **Output JSON Schema (`oneOf` `SuccessPayload` | `ErrorEnvelope`):**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "run_id", "target_type", "order", "method", "run_status", "has_solver_failures", "wildtype_growth", "growth_threshold", "impaired_ratio", "treat_infeasible_as_lethal", "lethal_count", "lethal_zero_growth_count", "lethal_infeasible_count", "impaired_count", "neutral_count", "solver_failure_count", "elapsed_s", "top_impactful", "truncated", "total_count", "resource_uri"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "run_id": { "type": "string", "pattern": "^run_[0-9a-f]{12}$" },
    "target_type": { "type": "string", "enum": ["gene", "reaction"] },
    "order": { "type": "integer", "enum": [1, 2] },
    "method": { "type": "string", "enum": ["fba", "linear_moma", "moma", "room"] },
    "run_status": { "type": "string", "enum": ["completed", "completed_with_solver_failures"] },
    "has_solver_failures": { "type": "boolean" },
    "wildtype_growth": { "type": "number", "exclusiveMinimum": 0.0 },
    "growth_threshold": { "type": "number", "minimum": 0.0 },
    "impaired_ratio": { "type": "number", "exclusiveMinimum": 0.0, "maximum": 1.0 },
    "treat_infeasible_as_lethal": { "type": "boolean" },
    "lethal_count": { "type": "integer", "minimum": 0 },
    "lethal_zero_growth_count": { "type": "integer", "minimum": 0 },
    "lethal_infeasible_count": { "type": "integer", "minimum": 0 },
    "impaired_count": { "type": "integer", "minimum": 0 },
    "neutral_count": { "type": "integer", "minimum": 0 },
    "solver_failure_count": { "type": "integer", "minimum": 0 },
    "elapsed_s": { "type": "number", "minimum": 0.0 },
    "top_impactful": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["ids", "solver_status", "outcome", "growth", "growth_ratio"],
        "properties": {
          "ids": { "type": "array", "items": { "type": "string" } },
          "solver_status": { "type": "string", "enum": ["optimal", "infeasible", "unbounded", "time_limit", "numeric", "worker_error", "unknown"] },
          "outcome": { "type": "string", "enum": ["lethal", "impaired", "neutral", "solver_failure"] },
          "growth": { "type": ["number", "null"] },
          "growth_ratio": { "type": ["number", "null"] }
        }
      }
    },
    "truncated": { "type": "boolean" },
    "total_count": { "type": "integer", "minimum": 0 },
    "resource_uri": { "type": "string", "pattern": "^run://run_[0-9a-f]{12}/table$" }
  }
}
```
- **Size Policy:** Full deletion matrix saved to `run://{run_id}/table` (preserving `solver_status` and `outcome` for every target); `top_impactful` prioritizes `lethal` then lowest `growth_ratio` `impaired` (excluding `solver_failure` from lethal counts; failed targets are visible via `run://{run_id}/table`), capped at `<= 50` and iteratively halved to guarantee `CallToolResult <= 32,768` UTF-8 bytes.
- **Error Cases:** `VALIDATION_SCHEMA_ERROR`, `VALIDATION_UNKNOWN_ENTITY`, `MODEL_REVISION_NOT_FOUND`, `MODEL_NO_OBJECTIVE`, `SOLVER_INFEASIBLE` (if wild-type baseline is infeasible), `SOLVER_UNBOUNDED` (if wild-type baseline is unbounded), `SOLVER_QP_UNAVAILABLE`, `SOLVER_UNAVAILABLE`, `SOLVER_TIMEOUT`, `SOLVER_ERROR` (if all targets fail with `solver_failure`), `EXECUTION_CANCELLED`, `EXECUTION_WORKER_KILLED`, `EXECUTION_WORKER_CRASHED`, `EXECUTION_CONCURRENCY_LIMIT`.

---

### Group 6: Quality Control, Run Comparison, & Counterfactual Diagnostics

#### 16. `run_model_qc`
- **Group:** `6. Quality Control, Run Comparison, & Counterfactual Diagnostics`
- **Purpose:** Produce a comprehensive structural and stoichiometric quality-control report on `revision_id` covering all four required checks:
  1. **Mass & charge balance:** Runs `reaction.check_mass_balance()` across internal non-boundary reactions, explicitly separating biomass/pseudo-reactions from true enzymatic imbalances (`VERIFIED` COBRApy pitfall in Phase 0: `Biomass_Ecoli_core` intentionally fails mass balance).
  2. **Blocked reactions:** Identifies reactions unable to carry non-zero flux (`cobra.flux_analysis.find_blocked_reactions`).
  3. **Dead-end metabolites:** Identifies metabolites that are only produced or only consumed (no balancing consumer/producer reaction in the stoichiometric matrix).
  4. **Unbounded flux without objective:** Closes all uptake exchanges (or zeros objective coefficients) and checks for thermodynamically infeasible internal cycles / unbounded fluxes carrying flux without nutrient input.
- **MCP `ToolAnnotations`:** `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false`.
- **Cost Class & Lane:** `seconds` (`worker_pool`).
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "check_mass_charge_balance": { "type": "boolean", "default": true },
    "check_blocked_reactions": { "type": "boolean", "default": true },
    "check_dead_end_metabolites": { "type": "boolean", "default": true },
    "check_unbounded_without_objective": { "type": "boolean", "default": true },
    "zero_cutoff": { "type": "number", "exclusiveMinimum": 0, "default": 1e-7 },
    "solver": { "type": "string", "enum": ["glpk", "highs", "gurobi", "cplex", "scipy"], "default": "glpk" },
    "timeout_s": { "type": "number", "exclusiveMinimum": 0, "maximum": 300, "default": 120 },
    "top_n": { "type": "integer", "minimum": 0, "maximum": 50, "default": 20 }
  }
}
```
- **Output JSON Schema (`oneOf` `SuccessPayload` | `ErrorEnvelope`):**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["run_id", "revision_id", "solver", "elapsed_s", "summary_counts", "mass_charge_imbalanced_preview", "blocked_reactions_preview", "dead_end_metabolites_preview", "unbounded_without_objective_preview", "truncated", "total_count", "resource_uri"],
  "properties": {
    "run_id": { "type": "string", "pattern": "^run_[0-9a-f]{12}$" },
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "solver": { "type": "string" },
    "elapsed_s": { "type": "number" },
    "summary_counts": {
      "type": "object",
      "additionalProperties": false,
      "required": ["mass_imbalanced_internal", "charge_imbalanced_internal", "pseudo_reactions_excluded", "blocked_reactions", "dead_end_metabolites", "unbounded_without_objective"],
      "properties": {
        "mass_imbalanced_internal": { "type": "integer", "minimum": 0 },
        "charge_imbalanced_internal": { "type": "integer", "minimum": 0 },
        "pseudo_reactions_excluded": { "type": "integer", "minimum": 0 },
        "blocked_reactions": { "type": "integer", "minimum": 0 },
        "dead_end_metabolites": { "type": "integer", "minimum": 0 },
        "unbounded_without_objective": { "type": "integer", "minimum": 0 }
      }
    },
    "mass_charge_imbalanced_preview": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["reaction_id", "imbalance"],
        "properties": {
          "reaction_id": { "type": "string" },
          "imbalance": { "type": "object", "additionalProperties": { "type": "number" } }
        }
      }
    },
    "blocked_reactions_preview": { "type": "array", "items": { "type": "string" } },
    "dead_end_metabolites_preview": { "type": "array", "items": { "type": "string" } },
    "unbounded_without_objective_preview": { "type": "array", "items": { "type": "string" } },
    "truncated": { "type": "boolean" },
    "total_count": { "type": "integer", "minimum": 0 },
    "resource_uri": { "type": "string", "pattern": "^run://run_[0-9a-f]{12}/qc$" }
  }
}
```
- **Size Policy:** Full QC lists persisted in `RunStore` at `run://{run_id}/qc`; all 4 preview arrays capped at `top_n` and iteratively halved if serialized `CallToolResult > 32,768` UTF-8 bytes (`truncated`, `total_count` = sum of all QC issue counts).
- **Error Cases:** `VALIDATION_SCHEMA_ERROR`, `MODEL_REVISION_NOT_FOUND`, `SOLVER_TIMEOUT`, `SOLVER_UNAVAILABLE`, `SOLVER_ERROR`, `EXECUTION_CANCELLED`, `EXECUTION_WORKER_KILLED`, `EXECUTION_WORKER_CRASHED`, `EXECUTION_CONCURRENCY_LIMIT`.

---

#### 17. `compare_flux_runs`
- **Group:** `6. Quality Control, Run Comparison, & Counterfactual Diagnostics`
- **Purpose:** Quantitatively compare **two flux-solution runs** (`base_run_id` vs `target_run_id`, produced by `run_fba` or `run_moma_or_room`) stored in `RunStore`. Computes objective delta, L1/L2 flux distance, cosine similarity, counts of activated/deactivated/sign-flipped reactions, and top-N reactions ranked by `|target_flux - base_flux|`. Unlike `diff_revisions` (which diffs static model structure/bounds), `compare_flux_runs` diffs actual optimal flux distributions.
- **MCP `ToolAnnotations`:** `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false`.
- **Cost Class & Lane:** `instant` (`in-process`; reads pre-computed flux vectors from `RunStore`).
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["base_run_id", "target_run_id"],
  "properties": {
    "base_run_id": { "type": "string", "pattern": "^run_[0-9a-f]{12}$" },
    "target_run_id": { "type": "string", "pattern": "^run_[0-9a-f]{12}$" },
    "min_abs_delta": { "type": "number", "minimum": 0, "default": 1e-6 },
    "top_n": { "type": "integer", "minimum": 0, "maximum": 50, "default": 25 }
  }
}
```
- **Output JSON Schema (`oneOf` `SuccessPayload` | `ErrorEnvelope`):**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["run_id", "base_run_id", "target_run_id", "base_revision_id", "target_revision_id", "objective_delta", "l1_distance", "l2_distance", "cosine_similarity", "activated_count", "deactivated_count", "sign_flipped_count", "top_deltas", "truncated", "total_count", "resource_uri"],
  "properties": {
    "run_id": { "type": "string", "pattern": "^run_[0-9a-f]{12}$" },
    "base_run_id": { "type": "string", "pattern": "^run_[0-9a-f]{12}$" },
    "target_run_id": { "type": "string", "pattern": "^run_[0-9a-f]{12}$" },
    "base_revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "target_revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "objective_delta": { "type": "number" },
    "l1_distance": { "type": "number", "minimum": 0 },
    "l2_distance": { "type": "number", "minimum": 0 },
    "cosine_similarity": { "type": ["number", "null"] },
    "activated_count": { "type": "integer", "minimum": 0 },
    "deactivated_count": { "type": "integer", "minimum": 0 },
    "sign_flipped_count": { "type": "integer", "minimum": 0 },
    "top_deltas": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["reaction_id", "base_flux", "target_flux", "delta_flux", "abs_delta", "status_change"],
        "properties": {
          "reaction_id": { "type": "string" },
          "base_flux": { "type": ["number", "null"] },
          "target_flux": { "type": ["number", "null"] },
          "delta_flux": { "type": "number" },
          "abs_delta": { "type": "number", "minimum": 0 },
          "status_change": { "type": "string", "enum": ["changed", "activated", "deactivated", "sign_flipped", "added_in_target", "removed_in_target"] }
        }
      }
    },
    "truncated": { "type": "boolean" },
    "total_count": { "type": "integer", "minimum": 0 },
    "resource_uri": { "type": "string", "pattern": "^run://run_[0-9a-f]{12}/table$" }
  }
}
```
- **Size Policy:** Full reaction-level flux diff table persisted in `RunStore` at `run://{run_id}/table`; `top_deltas` ranked by descending `abs_delta` (`<= 50`, iteratively halved if serialized `CallToolResult > 32,768` UTF-8 bytes).
- **Error Cases:** `VALIDATION_SCHEMA_ERROR`, `VALIDATION_INCOMPATIBLE_RUNS` (if either run lacks an optimal flux vector), `RESOURCE_RUN_NOT_FOUND`, `RESOURCE_RUN_EXPIRED`.

---

#### 18. `diagnose_and_verify_fixes`
- **Group:** `6. Quality Control, Run Comparison, & Counterfactual Diagnostics`
- **Purpose:** Diagnose `infeasible`, `unbounded`, or `zero_growth` states on `revision_id` (`PHASE2_ARCHITECTURE.md` §3.4). For every candidate fix (relax blocking/zeroed exchanges, restore minimal medium uptake, clamp unbounded loop bounds, etc., up to `max_candidates <= 15`), **apply the fix in a forked child revision and re-solve to verify restoration**. Only empirically verified fixes are returned as `verified_fixes`. Optionally retains top verified child revisions in `RevisionStore` (`commit_top_fix=true`).
- **MCP `ToolAnnotations`:** `readOnlyHint: false` (may register verified child revision when `commit_top_fix=true`, plus `run_id`), `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false`.
- **Cost Class & Lane:** `seconds`–`minutes` (`worker_pool`).
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "diagnosis_mode": { "type": "string", "enum": ["auto", "infeasible", "unbounded", "zero_growth"], "default": "auto" },
    "min_restored_objective": { "type": "number", "exclusiveMinimum": 0.0, "default": 1e-6 },
    "max_candidates": { "type": "integer", "minimum": 1, "maximum": 15, "default": 10 },
    "commit_top_fix": { "type": "boolean", "default": true, "description": "If true, commits the highest-ranked verified child revision in RevisionStore." },
    "solver": { "type": "string", "enum": ["glpk", "highs", "gurobi", "cplex"], "default": "glpk" },
    "timeout_s": { "type": "integer", "minimum": 1, "maximum": 180, "default": 30 }
  }
}
```
- **Output JSON Schema (`oneOf` `SuccessPayload` | `ErrorEnvelope`):**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "run_id", "baseline_state", "baseline_objective", "candidates_tested", "verified_fixes", "best_verified_revision_id", "elapsed_s", "truncated", "total_count", "resource_uri"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "run_id": { "type": "string", "pattern": "^run_[0-9a-f]{12}$" },
    "baseline_state": { "type": "string", "enum": ["healthy", "infeasible", "unbounded", "zero_growth"] },
    "baseline_objective": { "type": ["number", "null"] },
    "candidates_tested": { "type": "integer", "minimum": 0 },
    "verified_fixes": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["rank", "description", "patch_ops", "restored_status", "restored_objective", "perturbation_cost", "verified"],
        "properties": {
          "rank": { "type": "integer", "minimum": 1 },
          "description": { "type": "string" },
          "patch_ops": {
            "type": "array",
            "items": {
              "type": "object",
              "additionalProperties": false,
              "required": ["op", "target_id", "params"],
              "properties": {
                "op": { "type": "string" },
                "target_id": { "type": "string" },
                "params": { "type": "object" }
              }
            }
          },
          "restored_status": { "type": "string", "const": "optimal" },
          "restored_objective": { "type": "number" },
          "perturbation_cost": { "type": "number" },
          "verified": { "type": "boolean", "const": true }
        }
      }
    },
    "best_verified_revision_id": { "type": ["string", "null"], "pattern": "^rev_[0-9a-f]{12}$" },
    "elapsed_s": { "type": "number", "minimum": 0.0 },
    "truncated": { "type": "boolean" },
    "total_count": { "type": "integer", "minimum": 0 },
    "resource_uri": { "type": "string", "pattern": "^run://run_[0-9a-f]{12}/diagnostics$" }
  }
}
```
- **Size Policy:** Full candidate trial log (including rejected/unverified candidates) persisted at `run://{run_id}/diagnostics`; `verified_fixes` capped at `<= 15` and halved dynamically if serialized `CallToolResult > 32,768` B (`total_count = len(all_verified_fixes)`).
- **Error Cases:** `VALIDATION_SCHEMA_ERROR`, `MODEL_REVISION_NOT_FOUND`, `MODEL_NO_OBJECTIVE`, `SOLVER_UNAVAILABLE`, `SOLVER_TIMEOUT`, `SOLVER_ERROR`, `EXECUTION_WORKER_KILLED`, `EXECUTION_WORKER_CRASHED`.

---

### Group 7: Provenance & Export

#### 19. `verify_replay`
- **Group:** `7. Provenance & Export`
- **Purpose:** Synthesize a standalone, commented, runnable COBRApy Python replay script (`script://{revision_id}/replay.py`, or `script://{run_id}/replay.py` when `run_id` is supplied), execute it in a clean isolated child subprocess (zero `pickle`), and verify provenance invariants (`PHASE2_ARCHITECTURE.md` §4.4) across **all 6 deterministic structural invariants** plus (when `run_id` is provided) **run-type-specific replay checks** covering all 9 supported run types (`run_fba`, `run_fva`, `run_production_envelope`, `run_flux_sampling`, `run_moma_or_room`, `run_deletion_screen`, `run_model_qc`, `compare_flux_runs`, `diagnose_and_verify_fixes`). Clearly separates **Tier A deterministic structural & solver-invariant checks** from **Tier B solver-, seed-, or platform-sensitive outputs** (which are reported transparently rather than falsely asserting bitwise equality across solvers/platforms).
- **MCP `ToolAnnotations`:** `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false`.
- **Cost Class & Lane:** `seconds`–`minutes` (`worker_pool` / isolated child subprocess).
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "run_id": { "type": ["string", "null"], "pattern": "^run_[0-9a-f]{12}$", "default": null, "description": "Optional run_id (any of the 9 supported analysis/QC/comparison/diagnostic run types) to verify script://{run_id}/replay.py in addition to revision structural invariants." },
    "abs_tol": { "type": "number", "exclusiveMinimum": 0.0, "default": 1e-6 },
    "rel_tol": { "type": "number", "exclusiveMinimum": 0.0, "default": 1e-5 },
    "timeout_s": { "type": "integer", "minimum": 1, "maximum": 300, "default": 60 }
  }
}
```
- **Output JSON Schema (`oneOf` `SuccessPayload` | `ErrorEnvelope`):**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "run_id", "run_type", "verified", "target_sha256", "replayed_sha256", "structural_equal", "structural_invariants", "run_invariants", "variability_notes", "elapsed_s", "truncated", "total_count", "resource_uri"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "run_id": { "type": ["string", "null"], "pattern": "^run_[0-9a-f]{12}$" },
    "run_type": {
      "type": ["string", "null"],
      "enum": [null, "run_fba", "run_fva", "run_production_envelope", "run_flux_sampling", "run_moma_or_room", "run_deletion_screen", "run_model_qc", "compare_flux_runs", "diagnose_and_verify_fixes"]
    },
    "verified": { "type": "boolean", "const": true },
    "target_sha256": { "type": "string", "pattern": "^[0-9a-f]{64}$" },
    "replayed_sha256": { "type": "string", "pattern": "^[0-9a-f]{64}$" },
    "structural_equal": { "type": "boolean", "const": true },
    "structural_invariants": {
      "type": "object",
      "additionalProperties": false,
      "required": ["counts_match", "bounds_and_stoich_match", "metabolites_and_gprs_match", "objective_match", "medium_match", "sha256_and_equality_match"],
      "properties": {
        "counts_match": { "type": "boolean" },
        "bounds_and_stoich_match": { "type": "boolean" },
        "metabolites_and_gprs_match": { "type": "boolean" },
        "objective_match": { "type": "boolean" },
        "medium_match": { "type": "boolean" },
        "sha256_and_equality_match": { "type": "boolean" }
      }
    },
    "run_invariants": {
      "type": ["object", "null"],
      "additionalProperties": false,
      "required": ["tier_a_passed", "checked_invariants", "tier_b_sensitive_fields"],
      "properties": {
        "tier_a_passed": { "type": "boolean" },
        "checked_invariants": { "type": "array", "items": { "type": "string" } },
        "tier_b_sensitive_fields": { "type": "array", "items": { "type": "string" } }
      }
    },
    "variability_notes": { "type": "array", "items": { "type": "string" } },
    "elapsed_s": { "type": "number", "minimum": 0.0 },
    "truncated": { "type": "boolean", "const": false },
    "total_count": { "type": "integer", "minimum": 6 },
    "resource_uri": { "type": "string", "pattern": "^script://(rev|run)_[0-9a-f]{12}/replay\\.py$" }
  }
}
```
- **Size Policy:** Compact scalar invariant checklist (`< 3 KiB` serialized `CallToolResult`); full commented Python script is retrieved via `script://{revision_id}/replay.py` or `script://{run_id}/replay.py` (never inlined in tool output).
- **Error Cases:** `VALIDATION_SCHEMA_ERROR`, `MODEL_REVISION_NOT_FOUND`, `RESOURCE_RUN_NOT_FOUND`, `RESOURCE_RUN_EXPIRED`, `MODEL_REPLAY_MISMATCH`, `SOLVER_TIMEOUT`, `EXECUTION_CANCELLED`, `EXECUTION_WORKER_KILLED`, `EXECUTION_WORKER_CRASHED`.

---

#### 20. `export_model_or_script`
- **Group:** `7. Provenance & Export`
- **Purpose:** Export a revision as SBML (`.xml` / `.xml.gz`), COBRA JSON (`.json`), or a runnable, commented, verified replay script (`.py`, for either `revision_id` or an optional `run_id`) to a validated path strictly inside the active workspace root.
- **MCP `ToolAnnotations`:** `readOnlyHint: false`, `destructiveHint: false` (unless `overwrite=true`, default `false` fail-closed), `idempotentHint: true`, `openWorldHint: false`.
- **Cost Class & Lane:** `instant`–`seconds` (`in-process` with `path_guard`).
- **Input JSON Schema:**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "path", "artifact_type"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "run_id": { "type": ["string", "null"], "pattern": "^run_[0-9a-f]{12}$", "default": null, "description": "Optional run_id when artifact_type='replay_py' to export script://{run_id}/replay.py instead of script://{revision_id}/replay.py." },
    "path": { "type": "string", "minLength": 1, "maxLength": 1024 },
    "artifact_type": { "type": "string", "enum": ["sbml", "sbml_gz", "json", "replay_py"] },
    "overwrite": { "type": "boolean", "default": false }
  }
}
```
- **Output JSON Schema (`oneOf` `SuccessPayload` | `ErrorEnvelope`):**
```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["revision_id", "written_path", "artifact_type", "bytes_written", "sha256", "truncated", "total_count", "resource_uri"],
  "properties": {
    "revision_id": { "type": "string", "pattern": "^rev_[0-9a-f]{12}$" },
    "written_path": { "type": "string" },
    "artifact_type": { "type": "string", "enum": ["sbml", "sbml_gz", "json", "replay_py"] },
    "bytes_written": { "type": "integer", "minimum": 0 },
    "sha256": { "type": "string", "pattern": "^[0-9a-f]{64}$" },
    "truncated": { "type": "boolean", "const": false },
    "total_count": { "type": "integer", "const": 1 },
    "resource_uri": { "type": "string" }
  }
}
```
- **Size Policy:** Scalar metadata receipt (`< 2 KiB` serialized `CallToolResult`); `resource_uri` points to `script://{run_id}/replay.py` or `script://{revision_id}/replay.py` (for `replay_py`) or `model://{revision_id}/summary`.
- **Error Cases:** `SECURITY_WORKSPACE_DISABLED`, `SECURITY_PATH_TRAVERSAL`, `VALIDATION_SCHEMA_ERROR`, `VALIDATION_FILE_EXISTS` (when `overwrite=false` and target exists), `MODEL_REVISION_NOT_FOUND`, `RESOURCE_RUN_NOT_FOUND`, `RESOURCE_RUN_EXPIRED`, `MODEL_REPLAY_MISMATCH` (when `artifact_type="replay_py"` fails invariant verification).

---

## 4. MCP Resources (`model://`, `run://`, `script://`)

All resources are registered via `@srv.resource(...)` on `mcp.server.mcpserver.MCPServer` (`VERIFIED` in Probe 2), inheriting `ResourceSecurity(reject_path_traversal=True, reject_absolute_paths=True, reject_null_bytes=True)` (`VERIFIED` default in `mcp==2.3.0`).

### 4.1 URI Catalog, MIME Types, & Pagination

| URI Template | MIME Type | Content & Pagination / Chunking Contract |
|---|---|---|
| `model://{revision_id}/summary` | `application/json` | Full revision metadata, compartments, objective, provenance op chain summary, SHA-256. Bounded `<= 32,768` B. |
| `model://{revision_id}/reactions` *(and `?offset={offset}&limit={limit}`)* | `application/json` | Paginated reaction objects (`id`, `name`, `stoichiometry`, `lower_bound`, `upper_bound`, `gpr`, `subsystem`). Default `offset=0, limit=50`; max page size dynamically shrunk so response `<= 32,768` UTF-8 bytes; includes `total_count`, `next_uri`. |
| `model://{revision_id}/metabolites` *(and `?offset={offset}&limit={limit}`)* | `application/json` | Paginated metabolite objects (`id`, `name`, `compartment`, `formula`, `charge`). Default `offset=0, limit=100`; bounded `<= 32,768` B with `next_uri`. |
| `model://{revision_id}/genes` *(and `?offset={offset}&limit={limit}`)* | `application/json` | Paginated gene objects (`id`, `name`, `reaction_ids`). Default `offset=0, limit=100`; bounded `<= 32,768` B with `next_uri`. |
| `model://{revision_id}/media` | `application/json` | Complete active `model.medium` dictionary + exchange reaction bounds; paginated if `> 32,768` B. |
| `model://{revision_id}/diff/{other_revision_id}` *(and `?offset={offset}&limit={limit}`)* | `application/json` | Paginated structural diff entries between `revision_id` and `other_revision_id` (`<= 32,768` B per page). |
| `run://{run_id}/summary` | `application/json` | Solver metadata, status, objective value, timing, solver lane, and linked `revision_id`. |
| `run://{run_id}/fluxes` *(and `?offset={offset}&limit={limit}`)* | `application/json` | Paginated flux vector entries sorted by `abs(flux)` descending (`offset=0, limit=100` default; halved if `> 32,768` B). |
| `run://{run_id}/table` *(and `?offset={offset}&limit={limit}`)* | `application/json` | Paginated tabular results for FVA, production envelopes, deletion screens, or `compare_flux_runs` diffs (`offset=0, limit=50` default; halved if `> 32,768` B). |
| `run://{run_id}/samples` *(and `?offset={offset}&limit={limit}`)* | `application/json` | Paginated flux sampling summary statistics and raw draws from `run_flux_sampling` (`offset=0, limit=50` default; halved if `> 32,768` B). |
| `run://{run_id}/qc` *(and `?offset={offset}&limit={limit}`)* | `application/json` | Paginated model QC report lists (mass/charge imbalanced internal reactions, blocked reactions, dead-end metabolites, unbounded-without-objective reactions) from `run_model_qc` (`<= 32,768` B per page). |
| `run://{run_id}/diagnostics` | `application/json` | Full counterfactual diagnostic report: baseline status, all tested candidate fixes (both verified and rejected), perturbation costs, and restored objectives (`<= 32,768` B; paginated if needed). |
| `script://{revision_id}/replay.py` *(and `?part={part}`)* | `text/x-python` | Standalone, runnable, commented COBRApy Python script reconstructing the model from root load through all provenance `edit_model` ops to `revision_id` (zero `pickle`), with explanatory comments for model setup, edits, solver configuration, and output verification. Chunked into `<= 28 KiB` parts (`part=0, 1, ...`) with header pointer if total script exceeds `32,768` B. |
| `script://{run_id}/replay.py` *(and `?part={part}`)* | `text/x-python` | Standalone, runnable, commented COBRApy Python script reproducing **every** supported run type (`run_fba`, `run_fva`, `run_production_envelope`, `run_flux_sampling`, `run_moma_or_room`, `run_deletion_screen`, `run_model_qc`, `compare_flux_runs`, and `diagnose_and_verify_fixes`). For `compare_flux_runs`, reconstructs both source revisions (`base_revision_id`, `target_revision_id`), both source runs, and the diff calculation; for `diagnose_and_verify_fixes`, reconstructs the failing revision, baseline solve, every counterfactual fork-and-re-solve trial, and fix ranking. Includes explanatory comments for model setup, edits, analysis parameters/seeds, explicit solver/status checks, and output handling. Chunked `<= 28 KiB` per read if needed. |

### 4.2 Resource Security, Size Guards, & Retention Policy (`ASSUMED`)

1. **`ResourceSecurity` + Parameter Validation:**
   - Every `{revision_id}` and `{run_id}` must match `^(rev|run)_[0-9a-f]{12}$`. Any path separator, `..`, or null byte is rejected by `mcp==2.3.0`'s `ResourceSecurity` (`VERIFIED`) plus explicit regex check.
   - `offset < 0` or `offset >= total_count` (when `total_count > 0`) raises `RESOURCE_OFFSET_OUT_OF_RANGE`.
2. **Per-Read Size Guard (`<= 32,768` UTF-8 bytes):**
   - Resource handlers cap each read at `<= 32,768` UTF-8 bytes (`page_items` halved or `text/x-python` sliced by lines into `part` chunks), returning `truncated`, `total_count`, and `next_uri` when additional pages/parts remain.
3. **Retention, Eviction, & Optional On-Disk Persistence:**
   - **`RevisionStore`:** Root revisions and user-created branches persist in memory for the server session until explicitly released via `manage_revisions(action="release")` or LRU eviction if global revision entity budget (`max_total_revisions = 64` or `max_total_entities = 200_000`) is exceeded. Temporary counterfactual trial revisions not retained by `commit_top_fix=true` are discarded immediately after `diagnose_and_verify_fixes` completes.
   - **`RunStore`:** Bounded FIFO + TTL store (`max_runs = 256`, `max_run_bytes = 256 MiB`, `TTL = 3600s`). Accessing an evicted `run_id` returns `RESOURCE_RUN_EXPIRED` (`RESOURCE_RUN_NOT_FOUND` if never existed).
   - **Optional On-Disk Store (`--store-dir` / `COBRA_MCP_STORE_DIR`):** When enabled (`PHASE2_ARCHITECTURE.md` §4.6), revisions and runs are persisted atomically as canonical JSON (zero `pickle`) and recovered with SHA-256 hash verification on startup.

---

## 5. MCP Prompts (Guided Scientific Workflows)

All prompts are registered via `@srv.prompt(...)` on `MCPServer` (`VERIFIED` in Probe 2). Each prompt enforces immutable revision forking via `edit_model`, 32 KiB resource-backed inspection, counterfactual verification, and provenance replay.

### 1. `knockout_screen`
- **Description:** Guide an end-to-end single or double gene/reaction knockout screen with MOMA/FBA comparison and provenance verification.
- **Arguments:**
  - `revision_id` (`string`, `required: true`): Baseline model revision to screen.
  - `target_type` (`string`, `required: false`, default `"gene"`): `"gene"` or `"reaction"`.
  - `focus_targets` (`string`, `required: false`, default `""`): Comma-separated target IDs (empty = full screen).
- **Step-by-Step Orchestration:**
  1. Call `get_model_summary(revision_id)` and `run_fba(revision_id, method="pfba")` to establish baseline wild-type growth (`wt_run_id`).
  2. If `focus_targets` is provided, inspect matching entities via `query_model_entities`.
  3. Run `run_deletion_screen(revision_id, target_type=target_type, order=1, target_ids=..., method="fba")`. Check `run_status`, `solver_failure_count`, `lethal_zero_growth_count`, and `lethal_infeasible_count`; never treat `outcome="solver_failure"` targets (`time_limit`, `unbounded`, `numeric`, `worker_error`, `unknown`) as lethal.
  4. For top lethal/impaired hits, optionally fork a child revision via `edit_model(revision_id, knockout_genes=[...])` (or `knockout_reactions=[...]`), run `run_moma_or_room(child_rev, reference_run_id=wt_run_id, method="moma", linear=True)` (`ko_run_id`), and diff the flux redistribution with `compare_flux_runs(base_run_id=wt_run_id, target_run_id=ko_run_id)` (`cmp_run_id`).
  5. Paginate full hits via `run://{screen_run_id}/table` and verify reproducibility of the screen and any retained mutant revision with `verify_replay(revision_id, run_id=screen_run_id)` and `script://{screen_run_id}/replay.py`.
- **Verification Invariants:** Wild-type baseline `status == "optimal"` before screening; zero `solver_failure` entries misclassified as lethal; verified replay via `verify_replay`.

### 2. `media_optimization`
- **Description:** Systematically adjust exchange uptake bounds on forked revisions to maximize target growth or product secretion while checking tradeoffs.
- **Arguments:**
  - `revision_id` (`string`, `required: true`): Starting model revision.
  - `target_reaction_id` (`string`, `required: true`): Biomass or target exchange reaction ID.
  - `candidate_nutrients` (`string`, `required: false`, default `""`): Comma-separated exchange IDs to vary.
- **Step-by-Step Orchestration:**
  1. Inspect current exchanges via `model://{revision_id}/media` and baseline objective via `run_fba(revision_id)` (`base_run_id`).
  2. If baseline is infeasible or zero-growth, run `diagnose_and_verify_fixes(revision_id)` first before tuning bounds.
  3. Fork candidate media revisions via `edit_model(revision_id, medium={"mode": "patch", "exchanges": {...}})` (never mutating parent).
  4. Evaluate growth and product envelope via `run_fba(child_rev)` (`child_run_id`) and `run_production_envelope(child_rev, reactions=[target_reaction_id])`.
  5. Compare the best medium revision against baseline using `diff_revisions(revision_id, best_rev)` and `compare_flux_runs(base_run_id=base_run_id, target_run_id=best_run_id)`, then verify replay with `verify_replay(best_rev)`.
- **Verification Invariants:** Parent `revision_id` remains untouched; final recommended medium revision passes `diff_revisions` + `verify_replay`.

### 3. `infeasibility_diagnosis`
- **Description:** Diagnose an infeasible, unbounded, or zero-growth model revision using counterfactual fork-and-re-solve verification.
- **Arguments:**
  - `revision_id` (`string`, `required: true`): Failing or suspected broken model revision.
- **Step-by-Step Orchestration:**
  1. Call `get_model_summary(revision_id)` and read `model://{revision_id}/media` to verify objective and active uptake exchanges.
  2. Run `run_fba(revision_id)` to confirm exact solver status (`SOLVER_INFEASIBLE`, `SOLVER_UNBOUNDED`, or `optimal` with `objective_value <= 1e-6`).
  3. Call `diagnose_and_verify_fixes(revision_id, diagnosis_mode="auto", commit_top_fix=true)` so every candidate repair is tested inside an isolated child fork and re-solved.
  4. Inspect all candidate trials via `run://{diag_run_id}/diagnostics`.
  5. Only report fixes marked `verified: true`; if `best_verified_revision_id` is non-null, run `diff_revisions(revision_id, best_verified_revision_id)` and `verify_replay(best_verified_revision_id)`.
- **Verification Invariants:** Zero unverified fixes presented as confirmed repairs; every accepted fix restores `status == "optimal"` and `objective_value >= min_restored_objective`.

### 4. `model_baseline_qc`
- **Description:** Run comprehensive baseline quality control on a newly loaded model revision (counts, mass/charge balance, blocked reactions, dead-end metabolites, unbounded-without-objective check, baseline FBA, and replay verification).
- **Arguments:**
  - `revision_id` (`string`, `required: true`): Newly loaded root revision.
- **Step-by-Step Orchestration:**
  1. Call `get_model_summary(revision_id)` and check `reactions_count + metabolites_count <= 20000` and `available_solvers`.
  2. Run `run_model_qc(revision_id)` and paginate detailed findings via `run://{qc_run_id}/qc` (mass/charge imbalances, blocked reactions, dead-end metabolites, unbounded-without-objective cycles).
  3. Inspect active media (`model://{revision_id}/media`) and run `run_fba(revision_id, method="pfba")`; if infeasible/unbounded/zero-growth, branch to `diagnose_and_verify_fixes`.
  4. Run `run_fva(revision_id, reaction_ids=...)` on key exchange/core reactions to inspect flux flexibility.
  5. Run `verify_replay(revision_id)` and inspect `script://{revision_id}/replay.py` to confirm deterministic provenance.
- **Verification Invariants:** Clean `run_model_qc` + baseline `run_fba` + `verify_replay(verified=true)` before downstream experimental forks.

### 5. `flux_variability_comparison`
- **Description:** Compare flux distributions, flux variability (FVA spans), and optional sampled flux distributions between two model revisions (e.g., aerobic vs. anaerobic, wild-type vs. mutant).
- **Arguments:**
  - `base_revision_id` (`string`, `required: true`): Baseline revision.
  - `target_revision_id` (`string`, `required: true`): Condition/mutant revision.
  - `fraction_of_optimum` (`string`, `required: false`, default `"0.95"`): FVA optimality threshold.
- **Step-by-Step Orchestration:**
  1. Call `diff_revisions(base_revision_id, target_revision_id)` to verify exact structural/media differences.
  2. Run `run_fba(base_revision_id, method="pfba")` (`base_fba_run_id`) and `run_fba(target_revision_id, method="pfba")` (`target_fba_run_id`), then compare flux vectors with `compare_flux_runs(base_run_id=base_fba_run_id, target_run_id=target_fba_run_id)`.
  3. Run `run_fva(base_revision_id, fraction_of_optimum=...)` (`base_fva_run_id`) and `run_fva(target_revision_id, fraction_of_optimum=...)` (`target_fva_run_id`), paging `run://{base_fva_run_id}/table` and `run://{target_fva_run_id}/table`.
  4. Optionally run `run_flux_sampling(base_revision_id, seed=42)` and `run_flux_sampling(target_revision_id, seed=42)` to compare flux distributions.
  5. Run `verify_replay(target_revision_id)` to confirm the comparison condition is reproducibly scripted.
- **Verification Invariants:** Both FBA/FVA runs use identical `fraction_of_optimum` and `solver`; structural differences match `diff_revisions`.
