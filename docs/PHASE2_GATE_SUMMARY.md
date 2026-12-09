# `cobra-mcp` — Phase 2 Gate Summary

**Status:** Phase 2 Specification Revised (Awaiting User Approval at Phase 2 Gate Before Phase 3 Implementation)  
**PyPI Distribution / Import Package:** `cobra-mcp` / `cobra_mcp` (Workspace directory: `c:\Users\Alwin\Downloads\New folder\cobrapy-mcp`; CLI entrypoint: `cobra-mcp`; env prefix: `COBRA_MCP_*`)  
**Package Name Reconciliation (`VERIFIED` on `2026-12-09`):** `GET https://pypi.org/pypi/cobra-mcp/json` returned HTTP `404` (available on PyPI). `cobrapy-mcp` also returned HTTP `404` as a pre-verified backup name. Because `cobra-mcp` is available on PyPI and matches the original working name, Phase 2 specs standardize on `cobra-mcp` / `cobra_mcp` (noting GitHub Go CLI `eat-pray-ai/cobra-mcp` is unrelated and not on PyPI).  
**Phase 3 Boundary:** Zero Phase 3 package files (`src/`, `pyproject.toml`, etc.) have been written. Global Python (`3.12.10`) remains completely unmodified. Empirical probe outputs in §3 are unchanged from their original executions; Phase 2 specification targets (`ASSUMED`) are not claimed as executed tests.

---

## 1. Decisions and Rationale

### 1.1 Preserved Phase 0/1 & Revised Phase 2 Architectural Decisions (`VERIFIED` + `ASSUMED`)

All 12 architectural decisions (including all original Phase 1/2 requirements) are specified across `docs/PHASE2_ARCHITECTURE.md` and `docs/PHASE2_TOOLS_RESOURCES_PROMPTS.md`:

1. **Immutable Revision Tree & Full-Coverage Provenance Replay (D1, `ASSUMED`):** Every model load/edit produces a content-addressed immutable revision (`rev_<12-hex-sha256>`) with exact structural equality collision checking (`MODEL_HASH_COLLISION` fail-closed). Provenance generates standalone, runnable, commented COBRApy Python scripts (`script://{revision_id}/replay.py` and `script://{run_id}/replay.py`) covering **all 9 supported run types** (`run_fba`, `run_fva`, `run_production_envelope`, `run_flux_sampling`, `run_moma_or_room`, `run_deletion_screen`, `run_model_qc`, `compare_flux_runs`, `diagnose_and_verify_fixes`). `verify_replay` verifies Tier A deterministic structural/solver invariants while explicitly flagging Tier B solver-, seed-, or platform-sensitive outputs. *(Specification covered; `ASSUMED` until implemented and verified in Phase 3/4.)*
2. **Counterfactual Diagnostics (D2, `ASSUMED`):** For `infeasible`, `unbounded`, or `zero_growth` models, `diagnose_and_verify_fixes` applies each candidate repair in an isolated forked child revision and re-solves before reporting any fix as verified.
3. **32 KiB (`32,768` UTF-8 bytes) Hard Wire-Envelope Cap (D3, `VERIFIED` SDK + `ASSUMED` budgeter):** Enforced across the **entire serialized `CallToolResult` wire envelope** (`content` + `structuredContent` + error `details`) via `summary + top-N + run_id/resource_uri + truncated + total_count`.
4. **Hybrid Execution, Progress, Cancellation, & Per-Model Locking (D4, `VERIFIED` GLPK timeout + `ASSUMED` pool):** Fast in-process lane (`instant` small LP guarded by per-revision `asyncio.Lock` around `with model:`) + pre-warmed `subprocess.Popen` worker pool (`seconds`/`minutes`, sticky `revision_id` LRU cache, zero lock contention across parallel worker analyses) with MCP `notifications/progress` for long FVA/sampling/double-KO, MCP `notifications/cancelled` worker termination + reap confirmation (`EXECUTION_CANCELLED`), and two-stage timeout -> hard `TerminateProcess`/`SIGKILL` + worker respawn.
5. **Solver Policy, Non-Optimal Rule, Deletion-Screen Classification, & v1 Gap-Filling Exclusion (D5, `VERIFIED` solver matrix + `ASSUMED` deletion/replay spec):** `glpk` (`swiglpk==5.0.13`) is default; `scipy` is **never** default (lacks `timeout` and `presolve` setters in `optlang.scipy_interface`); optional `[highs]` and `[qp]` (`osqp` + `highspy`) extras; commercial solvers (`gurobi`, `cplex`) documented; non-optimal solver statuses are never returned as valid numerical results; **`run_deletion_screen`** preserves per-target raw `solver_status`, counts `lethal` only for `optimal` with `growth <= growth_threshold` (tracked in `lethal_zero_growth_count`) or `infeasible` on a verified-optimal wild-type baseline when `treat_infeasible_as_lethal=true` (tracked separately in `lethal_infeasible_count`), and classifies `time_limit`/`unbounded`/`numeric`/`worker_error`/`unknown` strictly as `outcome="solver_failure"` (never `lethal`; `run_status="completed_with_solver_failures"` on partial failure, tool error on total failure). **Gap-filling is explicitly deferred from v1** (20 grouped tools, 0 gap-filling tools). *(Deletion-screen classification rules covered in spec; `ASSUMED` until implemented and verified in Phase 3/4.)*
6. **Workspace Root & Offline/Inline Model Availability (D6, `VERIFIED` `list_roots` + `ASSUMED` gate):** Local file tools (`load_model_from_file`, `export_model_or_script`) require MCP `roots` or explicit `workspace_root`; if neither is set, they fail with `SECURITY_WORKSPACE_DISABLED` while bundled offline models (`textbook`, `salmonella`, `iJO1366`), inline string loading (`load_model_from_string`), and in-memory revisions remain usable.
7. **Canonical Path Containment (D7, `VERIFIED` `ResourceSecurity` + `ASSUMED` `path_guard`):** `Path.resolve()` + root containment rejecting `..`, symlink escapes, UNC/ADS/device paths (`SECURITY_PATH_TRAVERSAL`), layered over `mcp==2.3.0`'s `ResourceSecurity`.
8. **Zero `pickle` Anywhere (D8, `ASSUMED`):** Strictly forbidden across IPC (`subprocess.Popen` UTF-8 NDJSON/length-prefixed JSON instead of `multiprocessing.Queue` or `ProcessPoolExecutor`), caches, optional on-disk store, run store, and provenance.
9. **5-Stage Secured XML Loading Pipeline (D9, `VERIFIED` 18/18):** Applies identically to file-based (`load_model_from_file`) **and** inline string (`load_model_from_string`) loading: `25 MiB` compressed / `100 MiB` cumulative decompressed (single & multi-member gzip) / `20,000` `reactions + metabolites` cap, UTF-32-before-UTF-16 BOM & BOM-less heuristics + prolog normalization, lexical DTD/entity rejection, safe `lxml` (`resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False, recover=False`), and `libsbml` + COBRApy load.
10. **Network OFF by Default (D10, `ASSUMED`):** Default-deny outbound network (`SECURITY_NETWORK_DISABLED`); opt-in HTTPS strictly pinned to `https://bigg.ucsd.edu` (`SECURITY_NETWORK_HOST_FORBIDDEN`).
11. **HTTP Loopback, DNS-Rebinding Protection, & Non-Local Auth Guidance (D11, `VERIFIED` SDK + `ASSUMED` guard):** Streamable HTTP defaults to `127.0.0.1` with explicit `TransportSecuritySettings(enable_dns_rebinding_protection=True, ...)` validating `Host` and `Origin`; non-localhost binds fail closed (`SECURITY_HTTP_UNSAFE_BIND`) without `--allow-non-localhost-http` + explicit allowlists, and non-local deployments require TLS + OAuth 2.1 / Bearer token authentication behind a reverse proxy or ASGI auth middleware.
12. **Persistence (D12, `ASSUMED`):** Bounded in-memory LRU/TTL storage is the default; an optional on-disk JSON store (`--store-dir` / `COBRA_MCP_STORE_DIR`) provides zero-`pickle` canonical JSON persistence with atomic writes (`tmp` + `os.replace`) and SHA-256 hash-verified startup recovery (quarantining corrupt files).

### 1.2 Empirical Refinements from Phase 1/2 Probes (`VERIFIED`)

1. **GLPK `swiglpk` Integer `tm_lim` & ~2x Wall-Clock Multiplier (`probe_1_glpk_timeout.py`):**
   - `optlang.glpk_interface.Configuration.timeout` rejects floats (`0.05` raises `TypeError: in method 'glp_smcp_tm_lim_set', argument 2 of type 'int'`).
   - Integer `timeout=1` interrupts a `5.275s` deterministic MILP at `1.9978s` (`status="time_limit"`, `2.64x` speedup), and direct `200 ms` `tm_lim` interrupts at `0.3983s` — both running at **~2x** the nominal `tm_lim` wall-clock.
   - **Design Impact:** `adapter/solver_policy.py` coerces cooperative timeouts to positive integers (`int(math.ceil(timeout_s)) >= 1`), always restores `timeout = None` (`_max_time = 2147483647`) in `finally`, and the worker pool sets Stage-2 hard-kill deadlines at `max(2.5 * timeout_s + 2.0, timeout_s + 5.0)`.
2. **`optlang==1.9.1` `[qp]` Extra Absence & `osqp` + `highspy` Hybrid Requirement (`probe_2_osqp_moma.py`):**
   - `optlang==1.9.1` metadata declares `Provides-Extra: ['development']` only (no `[qp]` extra exists).
   - Installing `osqp==1.1.3` **without** `highspy` fails `cobra.flux_analysis.moma(..., linear=False)` with `cobra.exceptions.SolverNotFound: No QP-capable solver found.`.
   - Pairing `osqp==1.1.3` + `highspy==1.16.1` activates `optlang.hybrid_interface` (`'hybrid'`), allowing quadratic MOMA (`linear=False`) to solve to `status="optimal"` (`obj=2633.840793`, `Biomass_Ecoli_core=0.208027`) and restore `'glpk'` cleanly on context exit.
   - **Design Impact:** `cobra-mcp[qp]` specifies `osqp>=1.1.3` **and** `highspy>=1.16.1` directly in `pyproject.toml` (never `optlang[qp]`). The `[highs]` extra includes both because the verified COBRApy integration exposes HiGHS through its `hybrid` interface. `run_moma_or_room` raises `SOLVER_QP_UNAVAILABLE` when `linear=False` is requested without `hybrid`/`gurobi`/`cplex`.
3. **`mcp==2.3.0` API Breaking Changes & Dual `CallToolResult` Serialization (`probe_2_osqp_moma.py`):**
   - `mcp.server.fastmcp` does **not** exist in `mcp==2.3.0` (`ModuleNotFoundError`); renamed to `mcp.server.mcpserver.MCPServer`.
   - `MCPServer.call_tool()` emits **both** `content: [TextContent(...)]` and `structuredContent: {...}` in `CallToolResult`, doubling JSON payload bytes on the wire.
   - `MCPServer.streamable_http_app()` disables DNS-rebinding protection if `transport_security=None` and a non-loopback `host` is passed.
   - **Design Impact:** `transport/budget.py` budgets against the full `CallToolResult.model_dump_json(by_alias=True, exclude_none=True)` byte length (`<= 32,768` B), and `transport/http_security.py` always passes an explicit `TransportSecuritySettings(enable_dns_rebinding_protection=True, ...)` object.
4. **Unguarded XXE Positive Control & Multi-Member Gzip Defense (`probe_3_secured_xml.py`):**
   - Unguarded `lxml` leaked the file secret token (`leaked=True`), whereas unguarded `libsbml` did not leak the entity (`errs=0, leaked=False`) — proving why `lxml` was an essential positive control and why Stage 1–4 guards must precede `libsbml`.
   - All 18 vectors (XXE, external DTD, billion laughs, single-member & 60+60 MiB multi-member gzip bombs aborted at `104,857,601` B, >25 MiB pre-decompression rejection, gzip XXE, UTF-16 LE/BE/BOM-less & UTF-32 LE XXE, valid gzipped/plain/UTF-16-LE SBML, and `>20,000` entity rejection) passed `18/18`.

---

## 2. Artifacts

Exact inventory of artifacts present under `c:\Users\Alwin\Downloads\New folder\cobrapy-mcp\`:

| Path | Purpose | Size / Status |
|---|---|---|
| `cobrapy-mcp/.venv/` | Isolated Python `3.12.10` virtual environment containing `cobra==0.32.1`, `optlang==1.9.1`, `swiglpk==5.0.13`, `scipy==1.17.1`, `python-libsbml==5.22.0`, `pydantic==2.14.4`, `lxml==5.1.1`, `osqp==1.1.3`, `highspy==1.16.1`, `mcp==2.3.0`, `mcp-types==2.3.0` | Created & isolated (global Python untouched) |
| `cobrapy-mcp/verification/probe_1_glpk_timeout.py` | Milestone 1 empirical GLPK cooperative timeout & reset verification probe | `9,703` B (Passing) |
| `cobrapy-mcp/verification/probe_2_osqp_moma.py` | Milestone 2 isolated `.venv` OSQP/`[qp]`/`hybrid` MOMA & `mcp==2.3.0` SDK surface probe | `14,209` B (Passing) |
| `cobrapy-mcp/verification/probe_3_secured_xml.py` | Milestone 3 5-stage secured XML loading pipeline & 18-vector attack/valid suite | `35,619` B (Passing `18/18`) |
| `cobrapy-mcp/docs/PHASE2_ARCHITECTURE.md` | Revised Phase 2 architecture spec (package layout for `cobra-mcp`/`cobra_mcp`, 4 Mermaid diagrams, zero-`pickle` concurrency + progress/cancellation/locking, optional on-disk store, HTTP non-local auth guidance, 44-code error taxonomy, solver/compat policy) | Revised & audited |
| `cobrapy-mcp/docs/PHASE2_TOOLS_RESOURCES_PROMPTS.md` | Revised Phase 2 tool/resource/prompt spec (20 grouped tools including atomic `edit_model`, `load_model_from_string`, `run_flux_sampling`, `run_model_qc`, `compare_flux_runs`, 0 gap-filling tools; 14 `model://`/`run://`/`script://` resources; 5 guided prompts) | Revised & audited |
| `cobrapy-mcp/docs/PHASE2_GATE_SUMMARY.md` | Revised Phase 2 Gate deliverable (this document) | Revised & audited |

*Negative inventory verified:* No `src/`, `pyproject.toml`, or Phase 3 server implementation files exist.

---

## 3. Gate Evidence (Real Executed Command Outputs)

All commands below were executed verbatim against the workspace after all probes and docs were in place.

### 3.1 Milestone 1: GLPK Cooperative Timeout Probe (`python verification/probe_1_glpk_timeout.py`, exit `0`)

```text
{
  "milestone": "M1_glpk_cooperative_timeout",
  "versions": {
    "python": "3.12.10",
    "cobra": "0.32.1",
    "optlang": "1.9.1",
    "swiglpk": "5.0.13"
  },
  "checks": [
    {
      "check": "1_float_vs_int_timeout_contract",
      "passed": true,
      "float_0_05_error": "TypeError: in method 'glp_smcp_tm_lim_set', argument 2 of type 'int'",
      "int_1_smcp_tm_lim_ms": 1000,
      "int_1_iocp_tm_lim_ms": 1000
    },
    {
      "check": "2_slow_milp_baseline",
      "passed": true,
      "status": "optimal",
      "objective_value": -5.0,
      "baseline_elapsed_s": 5.275
    },
    {
      "check": "3_mid_run_timeout_1s",
      "passed": true,
      "status": "time_limit",
      "elapsed_s": 1.9978,
      "speedup_vs_baseline": 2.64,
      "warnings": [
        "Solver status is 'time_limit'."
      ]
    },
    {
      "check": "4_raise_error_and_clean_reset",
      "passed": true,
      "raised_exception_class": "cobra.exceptions.OptimizationError",
      "raised_exception_message": "Solver status is 'time_limit'.",
      "elapsed_raise_s": 1.9979,
      "reset_max_time": 2147483647,
      "reset_smcp_tm_lim": 2147483647,
      "reset_iocp_tm_lim": 2147483647,
      "textbook_status": "optimal",
      "textbook_objective_value": 0.873922,
      "textbook_elapsed_s": 0.0012
    },
    {
      "check": "5_bonus_subsecond_direct_tm_lim_200ms",
      "passed": true,
      "status": "time_limit",
      "elapsed_s": 0.3983,
      "warnings": [
        "Solver status is 'time_limit'."
      ]
    }
  ],
  "all_passed": true
}
sys:1: DeprecationWarning: builtin type swigvarlink has no __module__ attribute
```

### 3.2 Milestone 2: Isolated `.venv` OSQP/MOMA & MCP SDK Probe (`.\.venv\Scripts\python.exe verification/probe_2_osqp_moma.py`, exit `0`)

```text
=== 1. Environment Isolation & Installed Versions ===
sys.executable: C:\Users\Alwin\Downloads\New folder\cobrapy-mcp\.venv\Scripts\python.exe
sys.prefix:     C:\Users\Alwin\Downloads\New folder\cobrapy-mcp\.venv
sys.base_prefix:C:\Users\Alwin\AppData\Local\Programs\Python\Python312
  cobra            == 0.32.1
  optlang          == 1.9.1
  swiglpk          == 5.0.13
  scipy            == 1.17.1
  python-libsbml   == 5.22.0
  pydantic         == 2.14.4
  lxml             == 5.1.1
  osqp             == 1.1.3
  mcp              == 2.3.0
  mcp-types        == 2.3.0
  highspy          == 1.16.1
optlang==1.9.1 Provides-Extra: ['development']

=== 2. Phase A: osqp without highspy ===
Mode: ISOLATED SUBPROCESS (highspy installed in .venv; blocking highspy import prior to optlang)
{
  "optlang_available_solvers": {
    "GUROBI": false,
    "GLPK": true,
    "MOSEK": false,
    "CPLEX": false,
    "COINOR_CBC": false,
    "SCIPY": true,
    "OSQP": true,
    "HIGHS": false
  },
  "cobra_solvers": [
    "glpk",
    "glpk_exact",
    "scipy"
  ],
  "cobra_qp_solvers": [
    "cplex",
    "gurobi",
    "hybrid"
  ],
  "moma_ok": false,
  "error_type": "cobra.exceptions.SolverNotFound",
  "error_message": "No QP-capable solver found."
}

=== 3. Positive Control: Linear MOMA on GLPK (linear=True) ===
{
  "linear": true,
  "initial_solver_type": "<class 'optlang.glpk_interface.Model'>",
  "initial_interface": "glpk",
  "ok": true,
  "status": "optimal",
  "objective_value": 288.04098419350055,
  "ctx_objective_value": 288.0409841935008,
  "active_solve_solver_type": "<class 'optlang.glpk_interface.Model'>",
  "active_solve_interface": "glpk",
  "post_moma_solver_type": "<class 'optlang.glpk_interface.Model'>",
  "post_moma_interface": "glpk",
  "fluxes": {
    "Biomass_Ecoli_core": 0.0,
    "PFK": 0.0,
    "PYK": 1.7581774441068012,
    "EX_glc__D_e": -3.5031463318650253
  }
}

=== 4. Phase B: osqp + highspy (optlang.hybrid_interface) ===
highspy version:           1.16.1
optlang.available_solvers: {'GUROBI': False, 'GLPK': True, 'MOSEK': False, 'CPLEX': False, 'COINOR_CBC': False, 'SCIPY': True, 'OSQP': True, 'HIGHS': True}
cobra.util.solver.solvers: ['glpk', 'glpk_exact', 'hybrid', 'osqp', 'scipy']
cobra.util.solver.qp_solvers: ['cplex', 'gurobi', 'hybrid']
moma(linear=False) result: {
  "linear": false,
  "initial_solver_type": "<class 'optlang.glpk_interface.Model'>",
  "initial_interface": "glpk",
  "ok": true,
  "status": "optimal",
  "objective_value": 2633.8407927033463,
  "ctx_objective_value": 2633.8407927033463,
  "active_solve_solver_type": "<class 'optlang.hybrid_interface.Model'>",
  "active_solve_interface": "hybrid",
  "post_moma_solver_type": "<class 'optlang.glpk_interface.Model'>",
  "post_moma_interface": "glpk",
  "fluxes": {
    "Biomass_Ecoli_core": 0.20802667765939528,
    "PFK": 4.3992645557381835e-09,
    "PYK": 2.4594513718780155,
    "EX_glc__D_e": -4.651999240069992
  }
}
Comparison vs GLPK linear MOMA control:
  linear=True  (glpk):   obj=288.040984, Biomass=0.000000, PYK=1.758177
  linear=False (hybrid): obj=2633.840793, Biomass=0.208027, PYK=2.459451

=== 5. MCP Python SDK Inspection ===
mcp version:       2.3.0
mcp-types version: 2.3.0
mcp.server.fastmcp: ModuleNotFoundError: No module named 'mcp.server.fastmcp'. This is mcp 2.x, where FastMCP was renamed to MCPServer (from mcp.server.mcpserver import MCPServer) and other APIs changed; see the migration guide at https://py.sdk.modelcontextprotocol.io/v2/migration/#fastmcp-renamed-to-mcpserver or pin 'mcp<2' to keep running v1 code.
mcp.server.MCPServer: <class 'mcp.server.mcpserver.server.MCPServer'>
mcp.server.Server:    <class 'mcp.server.lowlevel.server.Server'>
ToolAnnotations fields:
  title (alias=title): str | None
  read_only_hint (alias=readOnlyHint): bool | None
  destructive_hint (alias=destructiveHint): bool | None
  idempotent_hint (alias=idempotentHint): bool | None
  open_world_hint (alias=openWorldHint): bool | None
...
CallToolResult type: CallToolResult
CallToolResult serialized wire bytes (UTF-8): 267
...
TransportSecuritySettings defaults: {'enable_dns_rebinding_protection': True, 'allowed_hosts': [], 'allowed_origins': []}
MCPServer.streamable_http_app sig: (self, *, streamable_http_path: 'str' = '/mcp', json_response: 'bool' = False, stateless_http: 'bool' = False, event_store: 'EventStore | None' = None, retry_interval: 'int | None' = None, max_request_body_size: 'int' = 4194304, session_idle_timeout: 'float | None' = 1800, max_sessions: 'int | None' = 10000, transport_security: 'TransportSecuritySettings | None' = None, host: 'str' = '127.0.0.1') -> 'Starlette'
MCPServer.__init__ resource_security default: ResourceSecurity(reject_path_traversal=True, reject_absolute_paths=True, reject_null_bytes=True, exempt_params=frozenset())

PROBE_2_STATUS: PASS
```

### 3.3 Milestone 3: Secured XML Loading Pipeline Probe (`python verification/probe_3_secured_xml.py`, exit `0`)

```text
=== Probe 3: Secured XML Loading Pipeline Verification ===
Environment: Python=3.12.10 cobra=0.32.1 lxml=5.1.1 libsbml=5.22.0
Caps: compressed=26214400B (25 MiB) decompressed=104857600B (100 MiB) entities=20000
----------------------------------------------------------------------------------------------------
Vector                                 | Status | Detail
----------------------------------------------------------------------------------------------------
01_positive_control_unguarded_xxe      | PASS   | unguarded lxml leaked token=True; unguarded libsbml errs=0, leaked=False
02_xxe_blocked                         | PASS   | blocked at stage=3 code=SECURITY_XML_DTD_FORBIDDEN
03_external_dtd_blocked                | PASS   | blocked at stage=3 code=SECURITY_XML_DTD_FORBIDDEN
04_billion_laughs_blocked              | PASS   | blocked at stage=3 code=SECURITY_XML_DTD_FORBIDDEN
04b_stage4_lxml_dtd_defense_in_depth   | PASS   | direct stage4 rejection code=SECURITY_XML_DTD_FORBIDDEN
05a_gzip_bomb_single_member_aborted    | PASS   | comp=112156B (<1MiB), aborted mid-stream at 104857601B (cap=104857600B)
05b_gzip_bomb_multi_member_aborted     | PASS   | comp=122370B (<1MiB), cumulative aborted at 104857601B (60+60 MiB > 100 MiB)
05c_gzip_over_25mib_compressed_rejected | PASS   | size=26215424B rejected pre-decompression code=SECURITY_XML_COMPRESSED_CAP_EXCEEDED
06_gzip_xxe_blocked                    | PASS   | blocked at stage=3 code=SECURITY_XML_DTD_FORBIDDEN
07a_utf16_le_bom_xxe_blocked           | PASS   | detected=utf-16-le, blocked at stage=3 code=SECURITY_XML_DTD_FORBIDDEN
07b_utf16_be_bom_xxe_blocked           | PASS   | detected=utf-16-be, blocked at stage=3 code=SECURITY_XML_DTD_FORBIDDEN
07c_utf16_le_bomless_xxe_blocked       | PASS   | detected=utf-16-le, blocked at stage=3 code=SECURITY_XML_DTD_FORBIDDEN
07d_utf32_le_bom_xxe_blocked           | PASS   | detected=utf-32-le, blocked at stage=3 code=SECURITY_XML_DTD_FORBIDDEN
08a_valid_textbook_xml_gz              | PASS   | id=e_coli_core rxns=95 mets=72 comp=18237B decomp=351123B enc=UTF-8 elapsed=0.094s
08b_valid_iJO1366_xml_gz               | PASS   | id=iJO1366 rxns=2583 mets=1805 comp=395496B decomp=9164172B enc=utf-8 elapsed=2.672s
08c_valid_uncompressed_utf8_sbml       | PASS   | id=e_coli_core rxns=95 mets=72 size=382732B enc=UTF-8 elapsed=0.149s
08d_valid_utf16_le_sbml_bom_prolog     | PASS   | id=e_coli_core rxns=95 mets=72 enc=utf-16-le normalized->UTF-8 elapsed=0.167s
09_complexity_cap_over_20k_rejected    | PASS   | blocked at stage=5 code=MODEL_COMPLEXITY_CAP_EXCEEDED entities=10000rxns+10001mets=20001 (> 20000)
----------------------------------------------------------------------------------------------------
TOTAL: 18/18 PASSED
```

### 3.4 Global Python Isolation Proof

```text
> python --version
Python 3.12.10

> python -c "import osqp"
ModuleNotFoundError: No module named 'osqp'  (exit=1)

> python -c "import mcp"
ModuleNotFoundError: No module named 'mcp'   (exit=1)

> python -c "import highspy"
ModuleNotFoundError: No module named 'highspy' (exit=1)

> python -m pip list (key baseline versions unchanged)
cobra==0.32.1, lxml==5.1.1, optlang==1.9.1, pydantic==2.14.4, python-libsbml==5.22.0, scipy==1.17.1, swiglpk==5.0.13
```

---

## 4. Open Questions (For Phase 3 User Sign-Off)

1. **`[qp]` and `[highs]` Extra Packaging (Resolved):** `optlang==1.9.1` has no `[qp]` extra; both extras include `osqp` and `highspy` as required by the verified COBRApy `hybrid` interface. Core dependencies remain solver-minimal.
2. **`mcp>=2.3.0` (`MCPServer`) Baseline:** Phase 2 verified 2.3.0. The published package supports `mcp>=2.3.0,<3.0`; CI must continue checking the latest compatible 2.x release rather than relying on the baseline probe alone.
3. **Default Worker Pool & Store Limits:** Are the proposed Phase 3 defaults (`worker_pool_size = min(4, max(1, cpu_count - 1))`, `max_models_per_worker = 8`, `RunStore` `max_runs = 256` / `256 MiB` / `1h` TTL, optional `--store-dir` `max_disk_bytes = 512 MiB`) appropriate?
4. **Workspace Root CLI / Env Flag:** When an MCP client does not advertise the `roots` capability, should `cobra-mcp` support both `--workspace-root <dir>` CLI flag and `COBRA_MCP_WORKSPACE_ROOT` env var (failing closed with `SECURITY_WORKSPACE_DISABLED` when neither is set)?
5. **Phase 2 Gate Approval:** Do you approve the revised 20-tool surface (single atomic `edit_model`, inline `load_model_from_string`, `run_flux_sampling`, `run_model_qc`, `compare_flux_runs`, 0 gap-filling tools), 14 `model://`/`run://`/`script://` resources, 5 guided prompts, and layered architecture to proceed into Phase 3 implementation?
