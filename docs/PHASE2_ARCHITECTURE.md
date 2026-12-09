# `cobra-mcp` — Phase 2 Architecture & Engineering Specification

**Status:** Phase 2 Specification (Revised Pre-Implementation Gate)  
**PyPI Distribution / Import Package:** `cobra-mcp` / `cobra_mcp` (Workspace directory: `c:\Users\Alwin\Downloads\New folder\cobrapy-mcp`; CLI entrypoint: `cobra-mcp`; env prefix: `COBRA_MCP_*`)  
**Package Name Reconciliation (`VERIFIED` on `2026-12-09`):** `GET https://pypi.org/pypi/cobra-mcp/json` returned HTTP `404` (available on PyPI). `cobrapy-mcp` also returned HTTP `404` and is retained as a pre-verified fallback name. Note that `eat-pray-ai/cobra-mcp` exists on GitHub as a Go CLI library (Apache-2.0, not on PyPI); because `cobra-mcp` is available on PyPI and matches the original working name, this specification standardizes on `cobra-mcp` (import package `cobra_mcp`), while keeping existing Phase 2 verification artifacts under `c:\Users\Alwin\Downloads\New folder\cobrapy-mcp`.  
**Scope:** Architecture, layered package layout, Mermaid data flows, Windows-compatible zero-`pickle` concurrency/locking/progress/cancellation model, optional on-disk persistence, HTTP non-local auth guidance, structured error taxonomy, solver/extras policy, and `cobra`/`mcp` compatibility policy.  
**Epistemic Legend:**
- `VERIFIED`: Empirically observed and asserted by executed code/commands in Phase 1/2 probes (`verification/probe_1_glpk_timeout.py`, `verification/probe_2_osqp_moma.py`, `verification/probe_3_secured_xml.py`) or direct inspection of installed packages in `.venv` / global Python.
- `ASSUMED`: Engineering design target or Phase 3 CI compatibility goal not yet implemented or executed.
- `UNKNOWN`: Unverified external behavior (for example, commercial solver runtimes or future competitor benchmark outcomes).

---

## 1. Grounded Empirical Baseline & Preserved Phase 0/1 Decisions

### 1.1 Verified Runtime & Package Baseline (`VERIFIED`)

All empirical checks in Milestones 1–3 were executed on **Windows (PowerShell `pwsh`)** with **Python `3.12.10`**. Probe 2 ran inside the isolated virtual environment `.venv` while keeping the global Python environment unmodified (`import osqp`, `import mcp`, and `import highspy` raise `ModuleNotFoundError` in global Python).

| Component | Verified Version | Evidence Source |
|---|---|---|
| Python | `3.12.10` | `probe_1`, `probe_2`, `probe_3` |
| `cobra` | `0.32.1` | `probe_1`, `probe_2`, `probe_3` |
| `optlang` | `1.9.1` | `probe_1`, `probe_2` |
| `swiglpk` | `5.0.13` | `probe_1`, `probe_2` |
| `scipy` | `1.17.1` | `probe_2` |
| `python-libsbml` | `5.22.0` | `probe_2`, `probe_3` |
| `pydantic` | `2.14.4` | `probe_2` |
| `lxml` | `5.1.1` | `probe_2`, `probe_3` |
| `osqp` | `1.1.3` (`.venv` only) | `probe_2` |
| `highspy` | `1.16.1` (`.venv` only) | `probe_2` |
| `mcp` | `2.3.0` (`.venv` only) | `probe_2` |
| `mcp-types` | `2.3.0` (`.venv` only) | `probe_2` |

Bundled offline COBRApy models verified in `cobra/data` (`VERIFIED`, `probe_3` + baseline inspection):
- `textbook.xml.gz` (`id=e_coli_core`, `95` reactions, `72` metabolites, `137` genes, `18,237` B compressed, `351,123` B decompressed).
- `salmonella.xml.gz` (`id=iYS1720`, `3,357` reactions, `2,436` metabolites, `1,707` genes, `574,175` B compressed).
- `iJO1366.xml.gz` (`id=iJO1366`, `2,583` reactions, `1,805` metabolites, `1,367` genes, `395,496` B compressed, `9,164,172` B decompressed).

### 1.2 Approved Phase 0/1 Decisions Preserved

Every approved Phase 0/1 architectural decision is preserved verbatim as a hard design invariant in `cobra-mcp`:

| # | Approved Decision | Enforcing Layer(s) | Status |
|---|---|---|---|
| D1 | **Immutable revision tree + canonical SHA-256 + exact-equality collision check + invariant-verified runnable COBRApy script replay** | `store/`, `provenance/`, `services/` | `ASSUMED` (design; invariants specified in §4.4) |
| D2 | **Counterfactual diagnostics** for infeasible, unbounded, and zero-growth states: every candidate fix is applied to a **forked child revision** and **re-solved to verify** before reporting | `services/`, `store/`, `executor/` | `ASSUMED` (loop specified in §3.4) |
| D3 | **32 KiB (`32,768` UTF-8 bytes) hard cap** on the **entire serialized `CallToolResult` wire envelope** (`content` + `structuredContent` + error `details`), budgeted via `summary` + `top-N` + `run_id`/`resource_uri` + `truncated: bool` + `total_count` | `tools/`, `transport/` | `VERIFIED` (`CallToolResult` dual-payload wire behavior in `probe_2`); `ASSUMED` (budgeter in Phase 3) |
| D4 | **Hybrid executor**: fast in-process lane (per-revision lock + cooperative solver timeout) vs pre-warmed worker pool caching revisions by `revision_id` with MCP progress notifications, MCP cancellation, and two-stage timeout (cooperative timeout -> hard kill + respawn) | `executor/`, `adapter/` | `VERIFIED` (GLPK `tm_lim` interruption & ~2x wall-clock behavior in `probe_1`); `ASSUMED` (worker pool, progress, cancellation in Phase 3) |
| D5 | **Solver policy**: `glpk` default; `scipy` NOT default; optional extras `[highs]`, `[qp]` (`osqp` + `highspy`); commercial solver docs; non-optimal solver statuses never returned as valid numerical results; gap-filling **excluded from v1** | `adapter/`, `tools/` | `VERIFIED` (`scipy` lacks timeout/presolve; `osqp` alone fails `moma(linear=False)`, `osqp+highspy` succeeds in `probe_2`; infeasible `cobra` returns non-zero garbage `obj` in Phase 0) |
| D6 | **Workspace root** via MCP `roots` or explicit config; if neither is set, **local file I/O is disabled** (`SECURITY_WORKSPACE_DISABLED`) while bundled offline models (`textbook`, `salmonella`, `iJO1366`), inline string loading (`load_model_from_string`), and in-memory revisions remain usable | `security/`, `io/`, `transport/` | `VERIFIED` (`ServerSession.list_roots` in `mcp==2.3.0`, `probe_2`); `ASSUMED` (gate logic in Phase 3) |
| D7 | **Canonical path check** (`realpath` / `Path.resolve(strict=...)` + containment under active root) rejecting `..` traversal, symlink escape, UNC/ADS/device paths | `security/` | `VERIFIED` (`ResourceSecurity` defaults in `mcp==2.3.0`, `probe_2`); `ASSUMED` (filesystem canonicalizer in Phase 3) |
| D8 | **Zero `pickle` anywhere** (IPC, caches, revision store, optional disk store, run artifacts, provenance) | `executor/`, `store/`, `provenance/`, `io/` | `ASSUMED` (enforced via UTF-8 JSON framing & canonical schemas) |
| D9 | **Secured XML loading** (file **and** inline SBML string): `25 MiB` compressed / `100 MiB` decompressed / `20,000` `reactions + metabolites` cap; UTF-32-before-UTF-16 BOM + heuristics; `<!DOCTYPE`/`<!ENTITY` rejection; safe `lxml` (`recover=False`); `libsbml` load | `io/`, `security/` | `VERIFIED` (`18/18` attack & valid vectors passed in `probe_3`) |
| D10 | **Network OFF by default**; opt-in HTTPS **only** to `https://bigg.ucsd.edu` allowlist | `security/`, `io/` | `ASSUMED` (design invariant) |
| D11 | **HTTP transport default bind `127.0.0.1`** + explicit `Host`/`Origin` DNS-rebinding validation + explicit non-local auth/TLS guidance and `--allow-non-localhost-http` startup guard | `transport/`, `security/` | `VERIFIED` (`TransportSecuritySettings` & `Server.streamable_http_app` in `mcp==2.3.0`); `ASSUMED` (auth guard in Phase 3) |
| D12 | **Persistence**: bounded in-memory LRU/TTL default + optional on-disk JSON store (`--store-dir` / `COBRA_MCP_STORE_DIR`, zero `pickle`, atomic writes, startup hash recovery) | `store/`, `security/` | `ASSUMED` (design specified in §4.6) |

---

## 2. Layered Package Layout (`cobra-mcp` / `cobra_mcp`)

In Phase 3, `cobra-mcp` will live under `src/cobra_mcp/` (inside the project directory `c:\Users\Alwin\Downloads\New folder\cobrapy-mcp\src\cobra_mcp\`) using a strict layered architecture (`ASSUMED`). Dependencies flow strictly **downward**; lower layers never import upper layers.

```text
cobrapy-mcp/                              # Project directory (PyPI distribution: cobra-mcp)
├── pyproject.toml                        # PEP 621 metadata (name="cobra-mcp"), extras [highs], [qp]
├── verification/                         # Phase 1/2 empirical probes (already present)
├── docs/                                 # Phase 2 specifications (already present)
└── src/cobra_mcp/
    ├── __init__.py
    ├── __main__.py                       # CLI entrypoint (`cobra-mcp`: stdio / streamable-http)
    ├── config.py                         # RuntimeConfig (workspace_root, store_dir, network_allow_bigg, caps, solver defaults)
    ├── errors.py                         # CobraMCPError hierarchy & ErrorCode enum + ErrorEnvelope builder
    │
    ├── transport/                        # Layer 1: MCP server & transport binding
    │   ├── server.py                     # MCPServer ("mcp.server.mcpserver.MCPServer") wiring, lifespan, roots sync, cancellation
    │   ├── http_security.py              # 127.0.0.1 default bind, explicit TransportSecuritySettings, non-local guard
    │   └── budget.py                     # Wire-envelope UTF-8 byte-size enforcer (<= 32,768 B CallToolResult)
    │
    ├── tools/                            # Layer 2a: Thin MCP tool bindings (20 grouped tools; 0 gap-filling)
    │   ├── schemas.py                    # Shared Pydantic v2 envelopes (RevisionRef, BudgetedList, ErrorEnvelope)
    │   ├── lifecycle.py                  # load_bundled_model, load_model_from_file, load_model_from_string, load_model_from_bigg, manage_revisions
    │   ├── inspection.py                 # get_model_summary, query_model_entities, diff_revisions
    │   ├── editing.py                    # edit_model (single atomic transactional batch-edit tool)
    │   ├── analysis.py                   # run_fba, run_fva, run_production_envelope, run_flux_sampling, run_moma_or_room, run_deletion_screen
    │   ├── quality.py                    # run_model_qc, compare_flux_runs, diagnose_and_verify_fixes
    │   └── provenance.py                 # verify_replay, export_model_or_script
    │
    ├── resources/                        # Layer 2b: Read-only paginated MCP resources (14 URIs)
    │   ├── model_resources.py            # model://{revision_id}/... (summary, reactions, metabolites, genes, media, diff)
    │   ├── run_resources.py              # run://{run_id}/... (summary, fluxes, table, samples, qc, diagnostics)
    │   └── script_resources.py           # script://{revision_id}/replay.py, script://{run_id}/replay.py
    │
    ├── prompts/                          # Layer 2c: Guided scientific workflow MCP prompts (5 prompts)
    │   └── workflows.py                  # knockout_screen, media_optimization, infeasibility_diagnosis, model_baseline_qc, flux_variability_comparison
    │
    ├── services/                         # Layer 3: Domain orchestration (transport-agnostic)
    │   ├── model_service.py              # Load/batch-edit/fork/diff/export workflows + provenance event emission
    │   ├── optimization_service.py       # FBA/pFBA/FVA/sampling/MOMA/screen/flux-comparison orchestration & top-N ranking
    │   ├── quality_service.py            # Model QC report (mass/charge balance, blocked, dead-ends, unbounded-no-obj)
    │   ├── diagnostic_service.py         # Counterfactual diagnostic engine (candidate generation + fork-verify)
    │   └── provenance_service.py         # Script synthesis & invariant-checked replay execution
    │
    ├── executor/                         # Layer 4: Hybrid execution, locking, progress, & cancellation
    │   ├── router.py                     # Cost-class router: fast in-process lane vs pre-warmed worker pool
    │   ├── in_process.py                 # Fast lane executor with per-revision lock, cooperative timeout & clean reset
    │   ├── worker_pool.py                # Pre-warmed subprocess.Popen pool, LRU cache routing, progress relay, cancel/kill/respawn
    │   ├── worker_main.py                # Child worker loop (UTF-8 NDJSON stdio protocol, progress frames, zero pickle)
    │   └── protocol.py                   # Framed UTF-8 JSON request/progress/response messages (no pickle)
    │
    ├── adapter/                          # Layer 5: COBRApy & optlang isolation
    │   ├── solver_policy.py              # Solver registry, glpk default, int-second coercion, non-optimal guard, [highs]/[qp] checks
    │   ├── model_snapshot.py             # Canonical JSON/dict <-> cobra.Model hydration, structural equality
    │   └── ops.py                        # Pure COBRApy ops (FBA, pFBA, FVA, sampling, MOMA, ROOM, deletions, QC, batch edits)
    │
    ├── store/                            # Layer 6: Immutable state, bounded run artifacts, & optional disk persistence
    │   ├── revision_store.py             # Thread-safe immutable revision tree, fork-on-write, SHA-256 + collision check
    │   ├── canonical.py                  # Deterministic JSON canonicalization & SHA-256 model hashing
    │   ├── run_store.py                  # Bounded FIFO/TTL artifact store for run://{run_id}/... payloads
    │   └── disk_store.py                 # Optional on-disk JSON persistence (--store-dir, atomic writes, startup recovery)
    │
    ├── io/                               # Layer 7a: Model serialization & external loaders
    │   ├── sbml_secured.py               # 5-stage secured XML/SBML loader for files AND inline strings (from Probe 3)
    │   ├── json_loader.py                # Bounded COBRA JSON loader for files AND inline strings (<= 100 MiB, <= 20k entities)
    │   ├── exporters.py                  # Safe SBML / JSON / script writers inside validated workspace root
    │   └── bigg_client.py                # Opt-in HTTPS client strictly pinned to https://bigg.ucsd.edu
    │
    ├── security/                         # Layer 7b: Trust boundaries & guards
    │   ├── workspace.py                  # MCP roots + explicit root resolution; SECURITY_WORKSPACE_DISABLED gate
    │   ├── path_guard.py                 # Canonical path containment, symlink escape, Windows reserved/UNC checks
    │   ├── network_guard.py              # Default-deny egress gate; strict https://bigg.ucsd.edu allowlist
    │   └── xml_guard.py                  # Reusable Stage 1-4 XML security validators & limits
    │
    └── provenance/                       # Layer 7c: Deterministic replay & invariant checker
        ├── op_log.py                     # Immutable per-revision operation chain (parent_id + typed batch edit ops)
        ├── script_gen.py                 # Standalone runnable COBRApy Python script generator
        └── replay_verifier.py            # Subprocess/isolated replay + invariant verification against target revision
```

### 2.1 Layer Dependency & Responsibility Rules (`ASSUMED`)

1. **`transport/` -> `tools/`, `resources/`, `prompts/`, `security/`**: Owns `MCPServer` initialization (`mcp.server.mcpserver.MCPServer`), STDIO/Streamable HTTP setup, `Host`/`Origin` middleware, MCP `roots` synchronization, and final `CallToolResult` wire-size enforcement (`<= 32,768` UTF-8 bytes).
2. **`tools/`, `resources/`, `prompts/` -> `services/`, `store/` (read-only)**: Thin schema adapters. Tools never call `cobra` or touch disk directly.
3. **`services/` -> `executor/`, `store/`, `io/`, `security/`, `provenance/`**: Orchestrates multi-step workflows (e.g., counterfactual diagnostics, screening) and converts internal domain models into compact `summary + top-N + run_id + resource_uri` DTOs.
4. **`executor/` -> `adapter/`, `store/`**: Routes work between the fast in-process lane and the pre-warmed `subprocess.Popen` worker pool. `executor/` has zero knowledge of MCP or filesystem paths.
5. **`adapter/`**: Sole layer allowed to import `cobra`, `optlang`, `swiglpk`, `osqp`, `highspy`. Encapsulates GLPK `int` timeout coercion, `scipy` opt-out, `hybrid_interface` QP checks, and structural serialization.
6. **`security/`**: Pure policy/validation primitives (`workspace`, `path_guard`, `network_guard`, `xml_guard`) imported by `io/`, `transport/`, and `services/`. Never imports `cobra` or `executor/`.
7. **`io/sbml_secured.py` Phase 3 hardening (`ASSUMED`)**: Built on `probe_3_secured_xml.py`, Phase 3 production code adds: (a) rejecting/ignoring UTF-16 XML prolog `encoding="UTF-16"` mismatches when leading XML bytes are ASCII/UTF-8 (`<?xml`), and (b) scoping Stage 3 parameter-entity `%name;` regex detection to XML prolog/header content prior to `<sbml` (and outside `<notes>` XHTML text) so legitimate tokens like `%max;` inside `<notes>` do not trigger false positives.

### 2.2 `CallToolResult` 32 KiB Wire-Envelope Enforcement (`VERIFIED` SDK mechanism + `ASSUMED` budgeter)

In `mcp==2.3.0` (`VERIFIED` via `probe_2_osqp_moma.py`), `MCPServer.call_tool()` returns a `CallToolResult` containing **both**:
- `content`: `[TextContent(type='text', text=<pretty-printed JSON>)]`
- `structuredContent`: `<JSON dict>`

Because the JSON payload is transmitted **twice** on the wire (`content[0].text` + `structuredContent`), a `14 KiB` domain dict already produces `~28–30 KiB` of serialized `CallToolResult` wire JSON (in `probe_2`, a tiny 3-field payload serialized to `267` UTF-8 bytes).

**Design Rule:** `transport/budget.py` MUST measure the **full serialized `CallToolResult` wire envelope** (`len(call_result.model_dump_json(by_alias=True, exclude_none=True).encode("utf-8")) <= 32_768`) rather than measuring only the inner domain dictionary. If a response approaches `32,768` bytes:
1. Full results are persisted in `store/run_store.py` (accessed via `run://{run_id}/...`).
2. `top_n` rows in the tool payload are iteratively halved (`N -> N//2 -> ... -> 0`) until the full serialized `CallToolResult` fits strictly within `32,768` UTF-8 bytes.
3. `truncated=True`, `total_count`, `run_id`, and `resource_uri` remain preserved.
4. For structured error responses (`ErrorEnvelope`), `details` keys/lists are trimmed or replaced with `{"details_truncated": true}` so even worst-case libsbml/traceback errors never exceed `32,768` bytes.

---

## 3. Data-Flow Diagrams (Mermaid)

### 3.1 End-to-End Tool Call Flow

```mermaid
flowchart TD
    Client["MCP Client (STDIO / Streamable HTTP 127.0.0.1)"] -->|"Tool call + args"| Transport["transport/: Host/Origin + MCPServer"]
    Transport -->|"Pydantic input validation"| Tool["tools/: Thin Tool Handler"]
    Tool -->|"Check workspace root / network policy"| Security["security/: workspace + path_guard + network_guard"]
    Security -->|"Denied"| ErrEnv["ErrorEnvelope (<= 32,768 B)"]
    Security -->|"Allowed or bundled/in-memory"| Service["services/: Orchestration"]

    Service -->|"Lookup immutable revision_id"| RevStore["store/revision_store: Immutable DAG + SHA-256"]
    RevStore -->|"Fork child revision if mutating"| RevStore
    Service -->|"Dispatch SolveJob (cost_class, timeout_s)"| Router["executor/router: Hybrid Dispatcher"]

    Router -->|"instant (small LP, <= 2s)"| FastLane["executor/in_process: Fast Lane + GLPK tm_lim"]
    Router -->|"seconds / minutes (FVA, screens, MILP, QP)"| WorkerPool["executor/worker_pool: Popen Workers (UTF-8 JSON, zero pickle)"]

    FastLane -->|"Solution / Status"| Service
    WorkerPool -->|"Solution / Status / Killed"| Service

    Service -->|"Persist full fluxes/table/diagnostics"| RunStore["store/run_store: run://{run_id}/..."]
    Service -->|"Record provenance op"| Prov["provenance/op_log"]
    Service -->|"Summary + top-N + run_id + resource_uri"| Budget["transport/budget: Enforce CallToolResult <= 32,768 B"]
    ErrEnv --> Budget
    Budget -->|"Serialized CallToolResult (content + structuredContent)"| Client
```

### 3.2 Hybrid Executor Two-Stage Timeout & Windows Worker Kill/Respawn Lifecycle

Grounded in Milestone 1 (`VERIFIED` in `probe_1_glpk_timeout.py`): GLPK `tm_lim` runs at ~2x wall-clock (`1000 ms -> 1.997–1.999 s`; `200 ms -> 0.397 s`), and assigning a `float` to `Configuration.timeout` raises `TypeError` in `swiglpk`. Therefore `adapter/` coerces cooperative timeouts to positive integers (`int(math.ceil(timeout_s)) >= 1`), and `worker_pool` applies a conservative Stage-2 hard-kill deadline `hard_deadline_s = max(2.5 * timeout_s + 2.0, timeout_s + 5.0)`.

```mermaid
sequenceDiagram
    autonumber
    participant Svc as services/
    participant Pool as executor/worker_pool
    participant W as Worker Process (subprocess.Popen)
    participant GLPK as COBRApy / GLPK (swiglpk)

    Svc->>Pool: submit(revision_id, op, timeout_s=T)
    Pool->>Pool: Select idle warm worker (prefer cached revision_id)
    alt Cache miss on worker
        Pool->>W: JSON frame: LoadRevision(revision_id, canonical_model_json)
        W->>W: Hydrate cobra.Model + cache in worker LRU
        W-->>Pool: JSON frame: RevisionReady
    end
    Pool->>W: JSON frame: RunOp(job_id, op, timeout_s=int(ceil(T)))
    Note over Pool,W: Stage 1 Deadline = int(ceil(T)) cooperative<br/>Stage 2 Hard Deadline = max(2.5*T + 2.0, T + 5.0)

    W->>GLPK: cfg.timeout = int(ceil(T)) (sets _smcp/_iocp.tm_lim = T*1000 ms)
    GLPK->>GLPK: Solve (wall clock ~2x tm_lim on hard MILP)

    alt Cooperative completion before Stage 2 deadline
        GLPK-->>W: status="optimal" | "time_limit" | "infeasible"
        W->>GLPK: cfg.timeout = None (restores _max_time=2147483647)
        W-->>Pool: JSON frame: JobResult / SOLVER_TIMEOUT
        Pool-->>Svc: Return normalized result (worker stays warm)
    else Worker hangs past Stage 2 Hard Deadline (C-extension stall / non-GLPK)
        Pool->>W: proc.kill() (Windows TerminateProcess)
        Pool->>W: proc.wait() & close pipes
        Pool->>Pool: Spawn replacement subprocess.Popen worker
        Pool-->>Svc: SOLVER_TIMEOUT / EXECUTION_WORKER_KILLED (retryable=true)
    end
```

### 3.3 5-Stage Secured XML Loading Pipeline

Grounded directly in Milestone 3 (`VERIFIED` in `probe_3_secured_xml.py`, 18/18 attack and valid vectors passing):

```mermaid
flowchart TD
    In["Input: workspace path (via path_guard), inline SBML string, or raw bytes"] --> S1Check{"Stage 1: Gzip magic \\x1f\\x8b or .gz?"}

    S1Check -->|"Yes"| S1GzCap{"Compressed size <= 25 MiB (26,214,400 B)?"}
    S1GzCap -->|"No"| E1["Reject: SECURITY_XML_COMPRESSED_CAP_EXCEEDED"]
    S1GzCap -->|"Yes"| S1Decomp["64 KiB stream loop: zlib.decompressobj(16 + MAX_WBITS)<br/>Multi-member via unused_data (NO post-eof flush)<br/>Abort mid-stream if cumulative > 100 MiB (104,857,600 B)"]
    S1Decomp -->|"Exceeded"| E2["Reject: SECURITY_XML_DECOMPRESSED_CAP_EXCEEDED"]
    S1Decomp -->|"Truncated / corrupt"| E3["Reject: SECURITY_XML_INVALID_GZIP / TRUNCATED_GZIP"]

    S1Check -->|"No"| S1Plain["64 KiB stream read <= 100 MiB (104,857,600 B)"]
    S1Plain -->|"Exceeded"| E4["Reject: SECURITY_XML_SIZE_CAP_EXCEEDED"]

    S1Decomp -->|"raw_bytes"| S2["Stage 2: Encoding & BOM Detection<br/>1. 4-byte UTF-32 LE/BE BOM BEFORE 2-byte UTF-16 LE/BE BOM<br/>2. UTF-8 BOM, then BOM-less UTF-32/UTF-16 null heuristics<br/>3. Strict decode -> str; rewrite prolog encoding='UTF-8'"]
    S1Plain -->|"raw_bytes"| S2
    S2 -->|"Decode error"| E5["Reject: SECURITY_XML_ENCODING_ERROR"]

    S2 -->|"normalized_text + utf8_bytes"| S3["Stage 3: Lexical DTD/Entity Scan (case-insensitive)<br/>Reject <!DOCTYPE, <!ENTITY, <!ELEMENT, <!ATTLIST, <!NOTATION, %param;"]
    S3 -->|"Matched"| E6["Reject: SECURITY_XML_DTD_FORBIDDEN / PARAM_ENTITY_FORBIDDEN"]

    S3 -->|"Clean text"| S4["Stage 4: Safe lxml Parse (defense-in-depth)<br/>resolve_entities=False, no_network=True, load_dtd=False,<br/>dtd_validation=False, huge_tree=False, recover=False<br/>Verify docinfo.doctype empty & no etree.Entity nodes"]
    S4 -->|"Error / Entity"| E7["Reject: SECURITY_XML_SYNTAX_ERROR / DTD_FORBIDDEN"]

    S4 -->|"Verified XML"| S5["Stage 5: libsbml.readSBMLFromString -> check LIBSBML_SEV_ERROR == 0<br/>-> cobra.io.sbml._sbml_to_model -> check rxns + mets <= 20,000"]
    S5 -->|"SBML error"| E8["Reject: VALIDATION_INVALID_SBML"]
    S5 -->|"> 20,000"| E9["Reject: MODEL_COMPLEXITY_CAP_EXCEEDED"]
    S5 -->|"<= 20,000"| OK["Register Immutable Root Revision (SHA-256 + structural check)"]
```

**Phase 3 `io/sbml_secured.py` Hardening Notes (`ASSUMED`):**
- **UTF-16 Prolog vs ASCII/UTF-8 Bytes:** In Stage 2, if leading bytes are ASCII/UTF-8 (`<?xml`), reject or ignore a mismatched `encoding="UTF-16"` declaration rather than decoding ASCII bytes as UTF-16.
- **Scoped Parameter-Entity Detection:** In Stage 3, scope the `%name;` parameter-entity regex to the XML prolog/header before `<sbml` (and outside `<notes>` XHTML text) so legitimate strings such as `%max;` inside `<notes>` do not cause false positives.

### 3.4 Counterfactual Diagnostic Loop

Preserves R2's counterfactual verification requirement: no proposed repair for an infeasible, unbounded, or zero-growth model is reported as a verified fix until it is applied in an isolated forked child revision and re-solved to confirm restoration.

```mermaid
flowchart TD
    Start["Target revision_id + status in {infeasible, unbounded, zero_growth}"] --> Diag["diagnostic_service: Inspect baseline"]
    Diag -->|"infeasible"| GenInf["Candidate fixes: relax zero/blocking exchanges, add minimal trace uptake,<br/>revert recent bound edits, relax tightest active constraints"]
    Diag -->|"unbounded"| GenUnb["Candidate fixes: clamp +/-inf or extreme bounds to default +/-1000,<br/>close open loops / free exchange influxes"]
    Diag -->|"zero_growth"| GenZG["Candidate fixes: enable missing essential medium nutrients,<br/>unblock zeroed transport/biomass precursors, switch blocked O2/carbon source"]

    GenInf --> Loop["For each candidate fix (bounded budget K <= 15)"]
    GenUnb --> Loop
    GenZG --> Loop

    Loop --> Fork["store/revision_store: Fork temporary child revision (apply fix op)"]
    Fork --> Resolve["executor/: Solve child revision (FBA / pFBA)"]
    Resolve --> Check{"Restores feasible & bounded<br/>positive objective (> 1e-6)?"}
    Check -->|"Yes"| Verified["Record as VERIFIED fix (+ child revision_id or patch spec + delta objective)"]
    Check -->|"No"| Rejected["Discard or mark UNVERIFIED (not returned as verified fix)"]
    Verified --> Next{"More candidates &<br/>budget remaining?"}
    Rejected --> Next
    Next -->|"Yes"| Loop
    Next -->|"No"| Rank["Rank verified fixes by minimal perturbation + restored objective<br/>Persist full table to run://{run_id}/diagnostics; return top-N <= 32 KiB"]
```

---

## 4. Concurrency, Execution, Store, & Provenance Model

### 4.1 Zero-`pickle` Mandate & IPC Framing (`ASSUMED`)

- **Strict Prohibition:** `pickle`, `cPickle`, `dill`, `cloudpickle`, `shelve`, `multiprocessing.Queue`, `multiprocessing.Pipe`, and `concurrent.futures.ProcessPoolExecutor` are **strictly forbidden** across IPC, revision caching, run storage, and provenance.
  - Why: `multiprocessing.Queue`, `multiprocessing.Pipe`, and `ProcessPoolExecutor` implicitly serialize Python objects and callables with `pickle` (violating the zero-`pickle` security invariant and risking arbitrary deserialization code execution). Moreover, `ProcessPoolExecutor` cannot terminate a single hung C-level solver worker without shutting down or corrupting the entire pool.
- **Mandated IPC Protocol:**
  - Every worker is spawned directly via `subprocess.Popen([sys.executable, "-m", "cobra_mcp.executor.worker_main"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)` using newline-delimited UTF-8 JSON frames (NDJSON) or 4-byte big-endian length-prefixed UTF-8 JSON frames over raw pipes.
  - Messages carry strictly typed JSON primitives (`job_id`, `op`, `revision_id`, `canonical_model`, `solver`, `timeout_s`, `progress`, `result`, `error`).
  - Worker `stderr` is drained asynchronously into bounded ring buffers for crash diagnostics without deadlocking pipe buffers on Windows.

### 4.2 Hybrid Execution Lanes & Windows Single-Worker Kill/Respawn (`VERIFIED` timeout + `ASSUMED` pool)

1. **Fast In-Process Lane (`in_process.py`)**:
   - Used for `instant` / low-risk operations (`revision_id` inspection, single FBA/pFBA on models `<= 5,000` entities with cooperative `timeout_s <= 5` and GLPK/HiGHS).
   - Guarded by a per-process solver semaphore (serializing in-process `cobra` calls while remaining non-blocking to the MCP asyncio event loop via `asyncio.to_thread`).
   - Always resets `model.solver.configuration.timeout = None` in a `finally` block (`VERIFIED` in `probe_1`: restores `_smcp.tm_lim == _iocp.tm_lim == 2147483647`).
2. **Pre-Warmed Worker Pool (`worker_pool.py`)**:
   - Used for `seconds`/`minutes` operations: FVA, gene/reaction deletion screens, MOMA/ROOM, counterfactual diagnostic batches, MILPs, and models `> 5,000` entities or any operation with `timeout_s > 5`.
   - Pool size defaults to `min(4, max(1, (os.cpu_count() or 2) - 1))` (`ASSUMED`).
   - **Two-Stage Timeout & Windows `TerminateProcess` Lifecycle**:
     - **Stage 1 (Cooperative):** `adapter/` coerces `timeout_s` to integer seconds (`int(math.ceil(timeout_s)) >= 1` for GLPK, avoiding the `VERIFIED` `swiglpk` `TypeError` on floats) and sets `cfg.timeout`. On GLPK, `tm_lim` triggers cooperative `status == "time_limit"` (`VERIFIED` in `probe_1`).
     - **Stage 2 (Hard Kill):** Because GLPK `tm_lim` empirically takes ~2x wall-clock on hard MILPs (`1000 ms -> 1.999 s` in `probe_1`) and non-GLPK C extensions (`osqp`, `highspy`, `libsbml`) may block without checking `tm_lim`, the pool supervisor arms an asyncio deadline at `hard_deadline_s = max(2.5 * timeout_s + 2.0, timeout_s + 5.0)`. If the worker has not returned by `hard_deadline_s`, the supervisor invokes `proc.kill()` (which calls Win32 `TerminateProcess` on Windows), reaps `proc.wait(timeout=2.0)`, closes pipes, marks the job `SOLVER_TIMEOUT` (or `EXECUTION_WORKER_KILLED` if crashed unexpectedly), and spawns a fresh replacement worker asynchronously.

### 4.3 Revision Immutability, Fork Semantics, & Per-Worker Cache (`ASSUMED`)

- **Immutable DAG (`revision_store.py`)**:
  - Every loaded model becomes a root revision (`rev_<12-hex-sha256>`). Every edit tool (bounds, medium, knockout, reaction add/remove, objective) creates a **new child revision** pointing to `parent_id` + the applied operation; existing revisions are **never mutated in place**.
  - On the fast in-process lane, operations run on an isolated `model.copy()` or context-managed copy (`with model:`) so a solver context (e.g., `moma(linear=False)` temporarily switching to `hybrid`, `VERIFIED` in `probe_2`) can never leak state back into the stored canonical revision.
- **Canonical SHA-256 + Exact-Equality Collision Check**:
  - Each revision stores a deterministic canonical JSON representation (`canonical_bytes`, sorted reaction/metabolite/gene IDs, exact float formatting, stoichiometry, bounds, objective coefficients & sense, GPR rules, medium) and computes `sha256_hex = hashlib.sha256(canonical_bytes).hexdigest()`.
  - If two revisions produce the same `sha256_hex` (content-addressed deduplication), `revision_store` performs an **exact structural equality check** on the canonical dicts before aliasing. If `canonical_a != canonical_b`, it raises `MODEL_HASH_COLLISION` (fail-closed rather than silently aliasing distinct models).
- **Per-Worker LRU Cache & Eviction**:
  - Each `subprocess.Popen` worker maintains an in-memory LRU cache `{revision_id -> cobra.Model}` bounded by `max_models_per_worker = 8` and `max_entities_per_worker = 40_000` (`ASSUMED`).
  - The pool scheduler uses sticky routing (`revision_id` affinity) so repeated analyses (e.g., FBA -> FVA -> deletion screen on the same `revision_id`) hit warm worker RAM without re-hydrating SBML/JSON.
  - Eviction removes least-recently-used models cleanly (`del model; gc.collect()`).
- **Store & Session Locking**:
  - `RevisionStore` and `RunStore` metadata indices are protected by a short-held `threading.RLock` (never held across solver execution). Reads of already-committed immutable revision entries are lock-free on snapshots.
  - `RunStore` enforces a bounded capacity (e.g., `max_runs = 256`, `max_run_bytes = 256 MiB`, TTL = `1 hour`), evicting oldest runs first (`RESOURCE_RUN_EXPIRED`).

### 4.4 Replay Scripts & Verification Invariants (`ASSUMED`)

`provenance/script_gen.py` emits standalone, runnable, **commented** COBRApy Python scripts (zero `pickle`) with explanatory comments covering: (a) model load/setup and provenance header, (b) every `edit_model` batch operation along the revision ancestor chain, (c) analysis parameters and RNG seeds, (d) solver selection and explicit `status == "optimal"` checks, and (e) output handling / summary printing.

- **`script://{revision_id}/replay.py`**: Reconstructs `revision_id` from root load through all ancestor edits.
- **`script://{run_id}/replay.py`**: Reproduces **all 9 supported run types**:
  1. `run_fba` (FBA / pFBA)
  2. `run_fva` (FVA, including `loopless="fastSNP"|"cycleFreeFlux"` and `fraction_of_optimum`)
  3. `run_production_envelope`
  4. `run_flux_sampling` (`optgp` / `achr` with explicit `seed`, `thinning`, `n_samples`)
  5. `run_moma_or_room` (reconstructs both perturbed and reference revisions/runs + linear vs quadratic `[qp]`/`hybrid` or ROOM)
  6. `run_deletion_screen` (single/double gene/reaction knockouts + explicit `growth_threshold`, `impaired_ratio`, `treat_infeasible_as_lethal`, and solver-status classification rules)
  7. `run_model_qc` (mass/charge balance excluding pseudo-reactions, blocked reactions, dead-end metabolites, unbounded-without-objective check)
  8. `compare_flux_runs` (reconstructs **both** `base_revision_id` and `target_revision_id`, executes both source runs `base_run_id` and `target_run_id`, and reproduces the flux diff metrics)
  9. `diagnose_and_verify_fixes` (reconstructs the failing revision, baseline solve, every counterfactual fork-and-re-solve candidate trial, and verified fix ranking)

Before `verify_replay` marks a revision or run script as verified, `provenance/replay_verifier.py` executes the generated script in an isolated child process (`subprocess.Popen`, clean environment, workspace/network rules enforced) and separates checks into two explicit tiers:

- **Tier A — Deterministic Structural & Solver-Invariant Checks (MUST pass; failure raises `MODEL_REPLAY_MISMATCH`):**
  1. **Entity Count Invariants:** `len(reactions)`, `len(metabolites)`, `len(genes)`, `len(compartments)` match exactly.
  2. **Reaction & Bound Invariants:** Every reaction ID, `lower_bound`, `upper_bound`, `reversibility`, and metabolite stoichiometric coefficient map matches (`abs(a - b) <= 1e-12`).
  3. **Metabolite & Gene Invariants:** Every metabolite ID, compartment, formula/charge (when present), and gene ID + reaction GPR string matches.
  4. **Objective Expression & Sense Invariants:** Objective linear expression coefficients (exact reaction/direction terms) and `objective_direction` (`max` / `min`) match.
  5. **Medium Invariant:** Active `model.medium` exchange bounds match.
  6. **Canonical SHA-256 & Structural Equality Check:** Replayed model's `canonical_sha256` equals target `revision_id`'s `sha256_hex`, AND exact canonical dictionary structural equality returns `True`.
  7. **Run-Type Solver-Invariant Checks (when `run_id` is supplied):** Optimal objective values (`run_fba`, `run_production_envelope`, `run_moma_or_room`, `diagnose_and_verify_fixes` verified fixes) within `abs_tol`/`rel_tol`; pFBA total flux; FVA `[minimum, maximum]` intervals; deterministic `run_model_qc` issue counts/sets; `run_deletion_screen` wild-type growth and per-target `optimal`/`infeasible` classifications under identical solver; `compare_flux_runs` objective delta; and `run_flux_sampling` sample count, seed metadata, and flux-bound containment.
- **Tier B — Solver-, Seed-, or Platform-Sensitive Results (Reported in `tier_b_sensitive_fields` & `variability_notes`; NOT asserted for bitwise equality across solvers/platforms):**
  - Raw FBA flux vectors when alternative optimal solutions exist (and resulting raw per-reaction flux deltas in `compare_flux_runs` when comparing degenerate FBA optima rather than pFBA).
  - Exact `run_flux_sampling` draw values across different `numpy`/`cobra`/OS versions (bitwise reproducible only on pinned `numpy` + `cobra` + OS + `seed`).
  - MILP tie-breaking in `ROOM` or equal-cost candidate ordering in `diagnose_and_verify_fixes` across different MILP solvers.

### 4.5 Long-Operation Progress, MCP Cancellation, & Per-Model Locking (`ASSUMED`)

1. **MCP Progress Notifications (`notifications/progress`):**
   - Required for long-running operations: **`run_fva`** (emitted per reaction batch, e.g., every 25 reactions or 1 second), **`run_flux_sampling`** (emitted per sample/chain batch), and **`run_deletion_screen`** when `order=2` (double knockouts, emitted per target-pair chunk).
   - **Wire mechanics:** The worker emits framed NDJSON progress messages (`{"type": "progress", "job_id": ..., "progress": k, "total": N, "message": "..."}`) over stdout while executing. `executor/worker_pool.py` relays each progress frame to the MCP request handler, which calls `await ctx.report_progress(progress=k, total=N, message=msg)` when the client supplied a `progressToken` (graceful no-op if no `progressToken` was provided).
2. **MCP Cancellation Handling (`notifications/cancelled`):**
   - When an MCP client cancels an in-flight request (`notifications/cancelled`), the MCP SDK cancels the handler's `asyncio.Task` (`asyncio.CancelledError`).
   - **Fast in-process lane:** The handler catches `asyncio.CancelledError`, checks cooperative cancellation flags before/after the solver thread, waits up to the short cooperative GLPK `timeout_s` (`<= 5s`), resets `cfg.timeout = None`, releases the per-revision lock, and aborts without committing partial run artifacts.
   - **Worker-pool lane:** The pool supervisor catches `asyncio.CancelledError` inside a `try ... finally` cleanup block and **immediately**:
     1. Sends `{"type": "cancel", "job_id": ...}` on the worker's stdin (cooperative short-circuit between FVA/sampling/KO chunks) and waits up to `0.25 s`.
     2. If the worker has not returned to idle within `0.25 s` (e.g., blocked inside C-level GLPK/OSQP/HiGHS), invokes Stage-2 `proc.kill()` (`TerminateProcess` on Windows, `SIGKILL` on POSIX).
     3. Calls `proc.wait(timeout=2.0)` and asserts `proc.poll() is not None` (confirming OS-level process termination and zero orphaned solver processes), closes stdin/stdout/stderr pipes, logs structured cleanup confirmation to stderr, and spawns a fresh replacement worker asynchronously.
     4. Returns `EXECUTION_CANCELLED` (`retryable: true`) if a response frame is still expected, and guarantees no partial `run_id` is registered in `RunStore`.
3. **Per-Model Locking & Interaction with Immutable Revisions:**
   - **Per-revision lock (`asyncio.Lock` keyed by `revision_id`):** In-process operations that temporarily modify a cached `cobra.Model` inside a `with model:` context manager (e.g., setting `cfg.timeout`, evaluating pFBA/FBA, or applying temporary objective sense) acquire `revision_locks[revision_id]` for the duration of the in-process solve so concurrent calls on the same `revision_id` cannot interleave temporary context-manager mutations.
   - **Why immutability unlocks parallelism:**
     - **Edits never contend with reads:** `edit_model` creates a new child `revision_id` on a fresh copy; readers of the parent `revision_id` are never blocked or mutated.
     - **Cross-revision analyses run fully in parallel:** Different `revision_id`s use distinct locks and separate workers.
     - **Same-revision heavy analyses run fully in parallel:** Worker-pool jobs (`run_fva`, `run_flux_sampling`, `run_deletion_screen`, `run_moma_or_room`, `run_model_qc`, `diagnose_and_verify_fixes`) execute on isolated per-worker `cobra.Model` instances hydrated from the immutable canonical JSON—requiring **zero** per-revision lock contention across workers.

### 4.6 Persistence: Bounded In-Memory Default + Optional On-Disk Store (`ASSUMED`)

1. **Default Mode (Bounded In-Memory):**
   - `RevisionStore` (`max_total_revisions = 64`, `max_total_entities = 200_000`, LRU eviction) and `RunStore` (`max_runs = 256`, `max_run_bytes = 256 MiB`, `TTL = 3600 s`, FIFO/TTL eviction) run strictly in memory with zero filesystem writes.
2. **Optional On-Disk Store (`--store-dir <path>` / `COBRA_MCP_STORE_DIR`):**
   - **Safe Serialization (Zero `pickle`):** Revisions are persisted as canonical COBRA JSON (`revisions/rev_<12-hex>.json`) plus a sidecar metadata/provenance JSON (`revisions/rev_<12-hex>.meta.json`); run artifacts are persisted as JSON (`runs/run_<12-hex>.json`). `pickle` is never read or written.
   - **Path & Write Policy:** The configured `store_dir` is canonicalized via `Path.resolve()` at startup (rejected if it points to a symlink escape or non-directory). All filenames are strictly generated from validated regex IDs (`^(rev|run)_[0-9a-f]{12}$`)—never from user-supplied strings. Writes are **atomic** (write to `<target>.tmp.<pid>.<nonce>` in the same directory, `fsync`, then `os.replace()`). Disk usage is bounded by `max_disk_bytes` (default `512 MiB`) with LRU/TTL pruning.
   - **Startup Recovery Behavior:** On server startup with `--store-dir` enabled, `store/disk_store.py` scans `revisions/` and `runs/`:
     1. Validates each JSON file against its Pydantic schema and recomputes `canonical_sha256` from the loaded model JSON, verifying it matches the `rev_<12-hex>` filename prefix and stored `sha256_hex`.
     2. Any truncated, malformed, or hash-mismatched file is skipped and quarantined under `corrupt/` (with a structured warning logged to `stderr`) rather than crashing startup or silently loading tampered state.
     3. Valid revisions and unexpired runs are indexed into memory up to the configured LRU/TTL/entity caps.

---

## 5. Structured Error Taxonomy

### 5.1 Wire Envelope & 32 KiB Cap (`ASSUMED` schema, `VERIFIED` wire behavior)

Every tool error returns the following JSON payload (which `MCPServer` wraps in `CallToolResult` `content` + `structuredContent`):

```json
{
  "error": {
    "code": "SOLVER_TIMEOUT",
    "message": "GLPK optimization exceeded the 10s cooperative time limit.",
    "hint": "Increase timeout_s, simplify the MILP/FVA subset, or switch to the [highs] solver extra.",
    "retryable": true,
    "details": {
      "revision_id": "rev_a1b2c3d4e5f6",
      "solver": "glpk",
      "timeout_s": 10,
      "elapsed_s": 19.98
    }
  }
}
```

**Schema rules:**
- `code` (`str`): Stable machine-readable constant from §5.2.
- `message` (`str`): Concise human/LLM-readable diagnostic (`<= 512` chars).
- `hint` (`str`): Actionable next step (which tool/parameter/config resolves the issue).
- `retryable` (`bool`): `true` only if re-running with modified timeout/worker/transient condition may succeed without altering core invalid input.
- `details` (`dict | None`): Structured context. `transport/budget.py` guarantees `len(CallToolResult.model_dump_json(by_alias=True, exclude_none=True).encode("utf-8")) <= 32_768`; if `details` pushes the wire envelope past `32,768` bytes, `details` is pruned/truncated deterministically (`{"details_truncated": true, ...}`).

### 5.2 Normative Error Code Registry

M5 tool schemas reference these exact codes:

| Category | Code | Trigger Condition | `retryable` | Default Actionable Hint |
|---|---|---|---|---|
| **VALIDATION** | `VALIDATION_SCHEMA_ERROR` | Invalid tool arguments / Pydantic validation failure | `false` | Fix argument types or bounds per tool schema. |
| | `VALIDATION_INVALID_SBML` | `libsbml` reports `LIBSBML_SEV_ERROR > 0` (`probe_3` Stage 5) | `false` | Validate SBML Level/Version schema before loading. |
| | `VALIDATION_INVALID_JSON_MODEL` | Malformed COBRA JSON or missing required arrays | `false` | Export model with `cobra.io.save_json_model` and retry. |
| | `VALIDATION_UNKNOWN_ENTITY` | Reaction, metabolite, or gene ID not found in `revision_id` | `false` | Query `model://{revision_id}/reactions` or inspect IDs first. |
| | `VALIDATION_INVALID_BOUNDS` | `lower_bound > upper_bound` or non-finite bound (`NaN`) | `false` | Ensure finite `lower_bound <= upper_bound`. |
| | `VALIDATION_INVALID_FORMULA` | Malformed reaction formula string or ambiguous/empty stoichiometry in `edit_model` | `false` | Use `A + 2 B -> C` / `<=>` syntax or an explicit `{met_id: coeff}` stoichiometry map. |
| | `VALIDATION_INCOMPATIBLE_RUNS` | `compare_flux_runs` called on runs lacking comparable flux vectors (e.g., FVA or non-optimal runs) | `false` | Pass two optimal `run_id`s produced by `run_fba` or `run_moma_or_room`. |
| | `VALIDATION_FILE_EXISTS` | Target workspace export path already exists while `overwrite=false` | `false` | Pass `overwrite=true` or choose a new output filename. |
| **SECURITY** | `SECURITY_WORKSPACE_DISABLED` | Local file-path tool called when neither MCP `roots` nor explicit `workspace_root` is configured | `false` | Configure MCP client `roots` or server `workspace_root`, or use bundled models (`textbook`, `salmonella`, `iJO1366`) or `load_model_from_string`. |
| | `SECURITY_PATH_TRAVERSAL` | Relative `..`, symlink escape, UNC/device path, or path outside canonical root | `false` | Provide a relative or canonical path inside the active workspace root. |
| | `SECURITY_NETWORK_DISABLED` | BiGG/remote model fetch requested while network is OFF (default) | `false` | Enable opt-in BiGG network flag (`COBRA_MCP_ALLOW_NETWORK=1`) or load local/bundled/inline model. |
| | `SECURITY_NETWORK_HOST_FORBIDDEN` | URL host/scheme outside `https://bigg.ucsd.edu` allowlist | `false` | Only `https://bigg.ucsd.edu` HTTPS endpoints are permitted. |
| | `SECURITY_DNS_REBINDING_BLOCKED` | HTTP `Host` or `Origin` header rejected by `TransportSecuritySettings` | `false` | Connect via `127.0.0.1` / `localhost` with matching `Host` and `Origin`. |
| | `SECURITY_HTTP_UNSAFE_BIND` | Non-localhost HTTP host requested without `--allow-non-localhost-http` and explicit `allowed_hosts`/`allowed_origins` | `false` | Bind to `127.0.0.1` or enable `--allow-non-localhost-http` behind an authenticated TLS reverse proxy. |
| | `SECURITY_XML_COMPRESSED_CAP_EXCEEDED` | `.gz` input exceeds `25 MiB` (`26,214,400` B) (`probe_3` Stage 1) | `false` | Provide a compressed SBML file `<= 25 MiB`. |
| | `SECURITY_XML_DECOMPRESSED_CAP_EXCEEDED` | Single or multi-member `.gz` exceeds `100 MiB` (`104,857,600` B) (`probe_3` Stage 1) | `false` | Reduce model/annotation size so decompressed XML is `<= 100 MiB`. |
| | `SECURITY_XML_SIZE_CAP_EXCEEDED` | Uncompressed XML/JSON exceeds `100 MiB` (`104,857,600` B) (`probe_3` Stage 1) | `false` | Compress or trim file below `100 MiB`. |
| | `SECURITY_XML_INVALID_GZIP` | Corrupt gzip header/deflate stream (`probe_3` Stage 1) | `false` | Re-export valid `.xml.gz` or provide plain `.xml`. |
| | `SECURITY_XML_TRUNCATED_GZIP` | Gzip stream hits EOF before trailer (`probe_3` Stage 1) | `false` | Re-transfer or re-compress complete `.xml.gz` file. |
| | `SECURITY_XML_EMPTY_INPUT` | Zero-byte XML or gzip payload (`probe_3` Stage 1) | `false` | Provide a non-empty SBML file. |
| | `SECURITY_XML_ENCODING_ERROR` | Strict BOM/encoding decode failed (`probe_3` Stage 2) | `false` | Save SBML as valid UTF-8 or UTF-16 with valid BOM/prolog. |
| | `SECURITY_XML_DTD_FORBIDDEN` | `<!DOCTYPE`, `<!ENTITY`, `<!ELEMENT`, `<!ATTLIST`, `<!NOTATION` detected (`probe_3` Stages 3–4) | `false` | Strip all DTD and `ENTITY` declarations from XML. |
| | `SECURITY_XML_PARAM_ENTITY_FORBIDDEN` | Parameter entity `%name;` detected (`probe_3` Stage 3) | `false` | Strip all parameter entities from XML. |
| | `SECURITY_XML_ENTITY_FORBIDDEN` | `etree.Entity` node detected (`probe_3` Stage 4) | `false` | Remove all XML entity references. |
| | `SECURITY_XML_SYNTAX_ERROR` | `lxml` strict parse (`recover=False`) failed (`probe_3` Stage 4) | `false` | Fix malformed XML syntax before loading. |
| **MODEL** | `MODEL_REVISION_NOT_FOUND` | `revision_id` does not exist in `RevisionStore` | `false` | Load a model or list active revisions. |
| | `MODEL_COMPLEXITY_CAP_EXCEEDED` | `len(reactions) + len(metabolites) > 20,000` (`probe_3` Stage 5) | `false` | Use a model with `<= 20,000` reactions + metabolites. |
| | `MODEL_HASH_COLLISION` | SHA-256 matched an existing revision with non-equal canonical structure | `false` | Report internal store anomaly; do not alias revision. |
| | `MODEL_NO_OBJECTIVE` | Model has empty/zero objective expression when optimizing | `false` | Set an objective reaction/direction on a forked revision. |
| | `MODEL_REPLAY_MISMATCH` | Provenance replay script failed structural/hash invariant check | `false` | Inspect provenance op-log diff; do not trust unverified script. |
| **SOLVER** | `SOLVER_INFEASIBLE` | Solver status `infeasible` (or `infeasible_or_unbounded`) | `false` | Run counterfactual infeasibility diagnosis tool on `revision_id`. |
| | `SOLVER_UNBOUNDED` | Solver status `unbounded` | `false` | Run counterfactual unboundedness diagnosis or clamp exchange bounds. |
| | `SOLVER_TIMEOUT` | Cooperative `time_limit` (`probe_1`) or Stage-2 hard kill triggered | `true` | Increase `timeout_s`, narrow reaction list, or use `[highs]`. |
| | `SOLVER_UNAVAILABLE` | Requested solver not installed in active environment | `false` | Use default `glpk`, or install `[highs]` / `[qp]` / commercial solver. |
| | `SOLVER_QP_UNAVAILABLE` | Quadratic MOMA (`linear=False`) requested without `osqp`+`highspy` (`probe_2` Phase A) | `false` | Use `linear=True` (GLPK) or install `cobra-mcp[qp]` (`osqp` + `highspy`). |
| | `SOLVER_NUMERICAL_INSTABILITY` | Solver/sampler failed with numerical instability (e.g., `LinAlgError: SVD did not converge` in `sampling` on `iYS1720`, `VERIFIED` in Phase 1) | `true` | Reduce blocked reactions / run `run_model_qc` or try `method="achr"` / `[highs]`. |
| | `SOLVER_ERROR` | Unexpected solver backend failure (`OptimizationError`) | `true` | Retry with `glpk` or inspect solver diagnostics. |
| **EXECUTION** | `EXECUTION_CANCELLED` | Client sent MCP `notifications/cancelled`; in-flight work aborted and worker cleaned up | `true` | Re-submit the request if needed. |
| | `EXECUTION_WORKER_KILLED` | Worker terminated by Stage-2 deadline (`TerminateProcess` / `SIGKILL`) | `true` | Retry with higher `timeout_s` or smaller batch size. |
| | `EXECUTION_WORKER_CRASHED` | Worker exited non-zero or broke stdio JSON pipe unexpectedly | `true` | Retry operation; pool automatically respawns worker. |
| | `EXECUTION_CONCURRENCY_LIMIT` | Worker pool queue saturated | `true` | Retry after brief backoff. |
| **RESOURCE** | `RESOURCE_RUN_NOT_FOUND` | `run_id` unknown or invalid | `false` | Re-run the analysis tool to obtain a fresh `run_id`. |
| | `RESOURCE_RUN_EXPIRED` | `run_id` evicted by bounded `RunStore` FIFO/TTL policy | `false` | Re-run the analysis tool to regenerate artifacts. |
| | `RESOURCE_OFFSET_OUT_OF_RANGE` | Pagination `offset`/`limit` invalid for resource collection | `false` | Request `offset < total_count` and bounded `limit`. |

---

## 6. Solver, Extras, & Gap-Filling Policy

### 6.1 Default Solver: `glpk` (`VERIFIED`)

- `glpk` (`swiglpk==5.0.13` + `optlang.glpk_interface`) is the **default solver** for all LP, MILP, pFBA, FVA, linear MOMA, and deletion operations.
- **Adapter Quirk (`VERIFIED` in `probe_1_glpk_timeout.py`)**:
  - `swiglpk` enforces C `int` on `_smcp.tm_lim` and `_iocp.tm_lim`. Passing a `float` (e.g., `timeout = 0.05`) raises `TypeError: in method 'glp_smcp_tm_lim_set', argument 2 of type 'int'`.
  - `optlang.glpk_interface.Configuration.timeout` accepts `0` or negative ints without raising, so `adapter/solver_policy.py` MUST strictly validate `timeout_s > 0` before coercing cooperative timeouts to positive integers (`int(math.ceil(timeout_s)) >= 1`), and verify clean reset (`cfg.timeout = None` restores `_smcp.tm_lim == _iocp.tm_lim == _max_time == 2147483647`).
    - GLPK `tm_lim` wall-clock runtime was empirically observed at `~2x` the configured `tm_lim` (`1000 ms -> 1.9989 s`; `200 ms -> 0.3972 s`), so worker Stage-2 hard-kill deadlines incorporate `>= 2.5x + 2.0 s` headroom.
- **Mandatory Non-Optimal Solver Status Rule (`VERIFIED` COBRApy pitfall):** In `cobra==0.32.1`, `model.optimize()` on an infeasible model returns a non-zero garbage `objective_value` (empirically observed `-4.455599` on `textbook` with `ATPM.lower_bound=1000`, `VERIFIED` in Phase 0) rather than `None` or `NaN`. Therefore `adapter/solver_policy.py` MUST gate every optimization result on `solution.status == "optimal"`. Any non-optimal outcome (`infeasible`, `unbounded`, `time_limit`, `undefined`, `numeric`, etc.) MUST NEVER be returned as a valid numerical objective or flux vector; single-solve tools return the corresponding structured `SOLVER_*` error (`isError=True`) and point the agent to `diagnose_and_verify_fixes`, while batch `run_deletion_screen` preserves per-target raw `solver_status` and classifies `time_limit`/`unbounded`/`numeric`/`worker_error`/`unknown` strictly as `outcome="solver_failure"` (never `lethal`; see `PHASE2_TOOLS_RESOURCES_PROMPTS.md` §3 `#15`).

### 6.2 Why `scipy` Is NOT Default (`VERIFIED`)

Inspected directly in `optlang.scipy_interface` (`optlang==1.9.1`, `scipy==1.17.1`):
1. `scipy_interface.Configuration.timeout.setter` unconditionally raises `ValueError("Scipy interface does not support timeout")`.
2. `scipy_interface.Configuration.presolve.setter` unconditionally raises `ValueError("The Scipy solver has no presolve capabilities")`.
3. `scipy_interface.Model._optimize()` passes only `verbosity` and `tolerance` — meaning a runaway LP/MILP on `scipy` **cannot** be cooperatively interrupted via solver timeout.
- Consequently, `scipy` is **never** selected as default; if explicitly requested, it may only run inside the worker pool guarded by Stage-2 `TerminateProcess`.

### 6.3 Optional Extras (`[highs]`, `[qp]`) & Commercial Solver Docs (`VERIFIED` in `probe_2`)

| Extra / Option | Exact Dependencies (`pyproject.toml`) | Empirical Findings (`probe_2_osqp_moma.py`) |
|---|---|---|
| `[highs]` | `highspy>=1.16.1` AND `osqp>=1.1.3` | Registers COBRApy's `hybrid` interface backed by HiGHS; OSQP is included because the verified COBRApy/optlang integration exposes HiGHS through that combined interface. |
| `[qp]` | **`osqp>=1.1.3` AND `highspy>=1.16.1`** (MUST NOT depend on `optlang[qp]`) | `optlang==1.9.1` metadata lists `Provides-Extra: ['development']` ONLY (`pip install "optlang[qp]"` emits warning and installs nothing extra). Installing `osqp` alone leaves `HIGHS=False`, so `cobra.flux_analysis.moma(..., linear=False)` raises `cobra.exceptions.SolverNotFound: No QP-capable solver found.` When **both** `osqp==1.1.3` and `highspy==1.16.1` are present, `optlang` activates `optlang.hybrid_interface` (`'hybrid'`), and `moma(linear=False)` solves to `status='optimal'` (`obj=2633.840793`, `Biomass_Ecoli_core=0.208027`) and cleanly restores `'glpk'` on context exit. |
| Commercial (`gurobi`, `cplex`) | **Documentation-only** (not bundled in `pyproject.toml`) | `optlang` supports `gurobi` (`gurobipy`) and `cplex` (`cplex`) when user-licensed packages are installed into the same environment. `cobra-mcp` detects them via `optlang.available_solvers` and routes them through the worker pool with Stage-2 hard-kill protection. |

### 6.4 Gap-Filling Exclusion Policy (v1)

- **Gap-filling is explicitly excluded from v1.**
- **Rationale:** COBRApy gap-filling (`cobra.flux_analysis.gapfill`) depends on external universal reaction databases/reference models, introduces non-deterministic/combinatorial MILP runtime spikes that exceed bounded interactive budgets, and complicates deterministic counterfactual verification and offline replay without external database provenance. Gap-filling is deferred to a post-v1 milestone. Instead, v1 provides **counterfactual diagnostics** (§3.4) over existing model reactions, bounds, and media.

---

## 7. Versioning & Compatibility Policy (`cobra` and `mcp`)

### 7.1 Tested Baseline vs Target Ranges

| Dependency | `VERIFIED` Tested Version (`min == max == tested`) | Target Phase 3 Range (`ASSUMED`, pending CI matrix) | Notes |
|---|---|---|---|
| **Python** | `3.12.10` | `>=3.11,<3.14` | Tested only on `3.12.10` Windows |
| **`cobra`** | `0.32.1` | `>=0.32.1,<0.33` | Pin minor until CI validates `0.33+` `_sbml_to_model` & `hybrid` MOMA |
| **`optlang`** | `1.9.1` | `>=1.9.1,<2.0` | Internal `_smcp`/`_iocp` `tm_lim` integer contract verified on `1.9.1` |
| **`swiglpk`** | `5.0.13` | `>=5.0.13,<5.1` | Enforces C `int` on `tm_lim` |
| **`python-libsbml`** | `5.22.0` | `>=5.22.0,<6.0` | Used in Stage 5 after `lxml` guard |
| **`lxml`** | `5.1.1` | `>=5.1.1,<6.0` | Required for Stage 4 `XMLParser(resolve_entities=False, recover=False)` |
| **`pydantic`** | `2.14.4` | `>=2.10,<3.0` | `2.14.4` verified compatible with `mcp==2.3.0` in `.venv` |
| **`mcp` / `mcp-types`** | `2.3.0` / `2.3.0` | `>=2.3.0,<2.4.0` | Keep the implementation within the verified 2.3 API line; expand only after CI validates a later minor line. |
| **`osqp` (`[qp]`)** | `1.1.3` | `>=1.1.3,<2.0` | Must pair with `highspy` |
| **`highspy` (`[highs]`, `[qp]`)** | `1.16.1` | `>=1.16.1,<2.0` | Required for `optlang.hybrid_interface` |

### 7.2 Verified `mcp==2.3.0` API Surface (`VERIFIED` in `probe_2_osqp_moma.py` & SDK inspection)

Phase 3 `transport/` and `tools/` code **must** target the verified `mcp==2.3.0` API (not legacy `mcp 1.x` tutorials):

1. **Server Class Rename:** `mcp.server.fastmcp` **does not exist** in `mcp==2.3.0` (`ModuleNotFoundError`). Use `from mcp.server.mcpserver import MCPServer` (backed by `mcp.server.lowlevel.server.Server`).
2. **`ToolAnnotations` Field Mapping:** Python kwargs are snake_case (`read_only_hint`, `destructive_hint`, `idempotent_hint`, `open_world_hint`, `title`), serialized on JSON wire via aliases (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`).
3. **Dual Tool Response (`CallToolResult`):** `MCPServer.call_tool()` emits both `content: [TextContent(...)]` and `structuredContent: {...}` when returning a Pydantic model, roughly doubling JSON bytes vs the raw dict; `transport/budget.py` budgets against the full serialized `CallToolResult` envelope.
4. **Built-in `ResourceSecurity`:** `MCPServer.__init__` defaults to `ResourceSecurity(reject_path_traversal=True, reject_absolute_paths=True, reject_null_bytes=True, exempt_params=frozenset())`. `cobra-mcp` retains this default and layers `security/path_guard.py` on top for workspace files.
5. **Streamable HTTP & DNS-Rebinding Protection:** `MCPServer.streamable_http_app(..., host="127.0.0.1")` auto-enables `TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"], allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"])` when `transport_security is None` and `host in ("127.0.0.1", "localhost", "::1")`. **Critical caveat (`VERIFIED`):** `TransportSecurityMiddleware(None)` disables protection if a non-loopback `host` is passed with `transport_security=None`. Therefore `transport/http_security.py` **always** passes an explicit `TransportSecuritySettings(enable_dns_rebinding_protection=True, ...)` instance and defaults `host="127.0.0.1"`.
6. **Workspace `roots` Capability:** `ServerSession.list_roots(self) -> ListRootsResult` (`mcp_types._types.ListRootsResult` containing `roots: list[Root]`) and `RootsCapability(list_changed=...)` are present in `mcp==2.3.0`. `transport/server.py` queries `list_roots()` (when client advertises `roots` capability) and falls back to explicit config; if neither yields a valid directory, `security/workspace.py` enforces `SECURITY_WORKSPACE_DISABLED`.
7. **`CallToolResult(is_error=True, ...)` Error-Handling Contract:** Returning a `Union[SuccessOut, ErrorEnv]` annotation from `@srv.tool` wraps `outputSchema` in `anyOf` and emits `isError=False` on error payloads, whereas returning `types.CallToolResult(is_error=True, ...)` (with `content=[TextContent(...)]` and `structuredContent={"error": ...}`, still budgeted `<= 32,768` UTF-8 bytes) preserves a flat `outputSchema` for `SuccessOut` and proper MCP `isError=True` signaling.

### 7.3 HTTP Transport Security Defaults & Practical Non-Local Authentication Guidance (`VERIFIED` SDK + `ASSUMED` policy)

1. **Safe Local Defaults:**
   - Streamable HTTP transport binds strictly to **`127.0.0.1:8000`** by default, with explicit `TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=["127.0.0.1:8000", "localhost:8000", "[::1]:8000"], allowed_origins=["http://127.0.0.1:8000", "http://localhost:8000", "http://[::1]:8000"])` and `max_request_body_size = 4_194_304` (4 MiB, or raised explicitly only when inline SBML over HTTP is intended).
2. **Startup Guard for Non-Local Binding (`SECURITY_HTTP_UNSAFE_BIND`):**
   - Attempting to bind HTTP to any non-loopback interface (e.g., `0.0.0.0`, LAN IP, or public hostname) **fails closed at startup** with `SECURITY_HTTP_UNSAFE_BIND` unless **both**:
     - `--allow-non-localhost-http` (or `COBRA_MCP_ALLOW_NON_LOCALHOST_HTTP=1`) is explicitly set, AND
     - explicit `--allowed-hosts` and `--allowed-origins` allowlists are provided (never `*`).
3. **Practical Authentication Guidance for Non-Local Deployments:**
   - `cobra-mcp` is designed as a local/single-tenant scientific tool server and does **not** ship a standalone user database. Exposing Streamable HTTP beyond `127.0.0.1` **MUST** be done behind a TLS-terminating reverse proxy (e.g., Caddy, nginx, Envoy) or an ASGI authentication middleware that enforces **OAuth 2.1 / Bearer token authentication** (aligned with the MCP Authorization specification) plus per-client rate limiting and network firewalling.
   - Documentation and startup warnings explicitly state: *"Never expose `cobra-mcp` Streamable HTTP beyond localhost without TLS + OAuth 2.1 / Bearer token authentication."*

---

## 8. Planned Evaluation Scope Note

Comparative evaluation against `praneeshlabs/gem-mcp` is scoped **strictly as planned future (Phase 3/4) evaluation criteria** (`ASSUMED`). No competitor benchmarks, capabilities, or scores are asserted here. Planned evaluation axes once Phase 3 is implemented:
1. **Scientific Correctness & Determinism:** Exact agreement with reference COBRApy FBA/pFBA/FVA/MOMA/deletion outputs plus invariant-verified script replay.
2. **Security Posture:** Empirical pass rate on XXE (UTF-8/UTF-16/UTF-32/gzip), external DTD, billion laughs, single/multi-member gzip bombs, path traversal, network default-deny, and localhost DNS-rebinding rejections.
3. **Wire-Budget & Latency Discipline:** Strict `<= 32,768`-byte `CallToolResult` compliance on genome-scale models (`iJO1366`, `salmonella`) and bounded mid-run timeout/hard-kill recovery without wedging the server.
4. **LLM Ergonomics:** Tool-call turn efficiency across guided prompt workflows (`knockout_screen`, `media_optimization`, `infeasibility_diagnosis`) and actionability of counterfactual verified fixes.
