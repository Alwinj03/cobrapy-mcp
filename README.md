# cobra-mcp

<!-- mcp-name: io.github.alwinj03/cobrapy-mcp -->

[![Python 3.11–3.13](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue.svg)](https://www.python.org/downloads/)
[![MCP Protocol](https://img.shields.io/badge/MCP-2025--03--26%20%7C%20SDK%202.x-6e56cf.svg)](https://modelcontextprotocol.io/)
[![COBRApy](https://img.shields.io/badge/COBRApy-0.32%2B-2ea44f.svg)](https://opencobra.github.io/cobrapy/)
[![License: LGPL-2.1-or-later](https://img.shields.io/badge/license-LGPL--2.1--or--later-orange.svg)](LICENSE)

**A Model Context Protocol (MCP) server for constraint-based metabolic modeling with [COBRApy](https://opencobra.github.io/cobrapy/).**

`cobra-mcp` enables AI agents and LLM clients (Claude Desktop, Claude Code, Cursor, and any MCP-compatible host) to load, edit, simulate, diagnose, and reproduce genome-scale metabolic models (GEMs) safely—without mutating shared state, overflowing context windows, or treating non-optimal solver statuses as valid fluxes.

---

## Key Capabilities

- **Immutable, Content-Hashed Model Revisions (`rev_<12-hex>`)** — Every edit forks a new revision hashed over canonical mathematical structure (stoichiometry, bounds, GPRs, objective, compartments) with exact-equality deduplication. Parent revisions are never mutated.
- **Hard 32 KiB Wire-Budgeted Responses** — Every `CallToolResult` is strictly capped at 32,768 UTF-8 bytes on the wire. Truncation is always flagged explicitly (`truncated: true`) with paginated `model://` and `run://` MCP resource URIs for full inspection.
- **Counterfactual Diagnostics (`diagnose_and_verify_fixes`)** — Automatically diagnoses infeasible, unbounded, and zero-growth models by applying candidate repairs to forked revisions, re-solving, and returning only **verified** restorations.
- **End-to-End Provenance & Replay (`verify_replay`, `script://`)** — Generates standalone, commented COBRApy Python scripts for every revision and analysis run, and verifies reproducibility in an isolated subprocess.
- **Transactional Atomic Batch Editing (`edit_model`)** — Validates bounds, objectives, media, gene/reaction knockouts, and reaction additions/removals upfront before applying atomically and returning a complete structural diff.
- **Strict Solver-Status Hygiene** — Non-optimal solver outcomes (`infeasible`, `unbounded`, `time_limit`, `numeric`) are never reported as valid flux distributions. Deletion screens preserve raw `solver_status` per target and never classify timeouts or solver errors as lethal.
- **Defense-in-Depth Security** — Workspace-root path sandboxing, zero `pickle`, network access OFF by default, a 5-stage hardened SBML/XML loader (blocking XXE, external DTDs, entity bombs, and multi-member gzip bombs), and localhost-only HTTP defaults with Host/Origin DNS-rebinding protection.

---

## Installation

### Run directly with `uvx` (zero-install)

```bash
uvx cobra-mcp
```

### Install with `pip`

```bash
pip install cobra-mcp
```

The package is distributed as `cobra-mcp 0.1.1` and supports Python `>=3.11,<3.14`.

### Optional Solver Extras

```bash
# HiGHS LP/MILP solver via COBRApy's hybrid interface (includes OSQP)
pip install "cobra-mcp[highs]"

# Quadratic MOMA support (requires both OSQP and HiGHS for optlang hybrid QP)
pip install "cobra-mcp[qp]"

# All open-source optional solvers
pip install "cobra-mcp[solvers]"
```

### Verify Installation

```bash
cobra-mcp --help
python -m cobra_mcp --help
```

---

## MCP Client Configuration

`cobra-mcp` speaks standard MCP over **`stdio`** by default (JSON-RPC 2.0 on `stdout`, structured logs on `stderr`).

### Claude Desktop

Add to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "cobra-mcp": {
      "command": "uvx",
      "args": [
        "cobra-mcp",
        "--workspace-root",
        "/path/to/your/models"
      ]
    }
  }
}
```

### Claude Code

```bash
claude mcp add cobra-mcp -- uvx cobra-mcp --workspace-root /path/to/your/models
```

Or add to `.mcp.json` in your project root:

```json
{
  "mcpServers": {
    "cobra-mcp": {
      "command": "cobra-mcp",
      "args": ["--transport", "stdio", "--workspace-root", "."]
    }
  }
}
```

### Cursor

Add to `.cursor/mcp.json` (project) or `~/.cursor/mcp.json` (global):

```json
{
  "mcpServers": {
    "cobra-mcp": {
      "command": "uvx",
      "args": ["cobra-mcp", "--workspace-root", "${workspaceFolder}"]
    }
  }
}
```

### CLI Options & Environment Variables

| CLI Flag | Environment Variable | Default | Description |
| :--- | :--- | :--- | :--- |
| `--transport` | — | `stdio` | `stdio` or `streamable-http` |
| `--workspace-root` | `COBRA_MCP_WORKSPACE_ROOT` | *none* | Sandbox directory for local file I/O (or via MCP `roots`) |
| `--store-dir` | `COBRA_MCP_STORE_DIR` | *none* | Optional zero-pickle JSON disk store for revisions & runs |
| `--allow-network` | `COBRA_MCP_ALLOW_NETWORK` | `0` (off) | Opt-in HTTPS downloads pinned to `https://bigg.ucsd.edu` |
| `--host` / `--port` | `COBRA_MCP_HTTP_HOST` / `_PORT` | `127.0.0.1:8000` | Bind address for `streamable-http` transport |
| `--allow-non-localhost-http` | `COBRA_MCP_ALLOW_NON_LOCALHOST_HTTP` | `0` (off) | Permit a non-loopback HTTP bind only with explicit host and origin allowlists |
| `--allowed-hosts` | `COBRA_MCP_ALLOWED_HOSTS` | *none* | Comma-separated allowed Host headers |
| `--allowed-origins` | `COBRA_MCP_ALLOWED_ORIGINS` | *none* | Comma-separated allowed Origin headers |
| `--log-level` | `COBRA_MCP_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, or `ERROR` (written to `stderr` only) |
| `--prewarm-workers` | `COBRA_MCP_PREWARM_WORKERS` | `0` | Idle worker processes to start before accepting requests |
| — | `COBRA_MCP_WORKER_POOL_SIZE` | CPU-derived, capped at 4 | Maximum worker subprocesses; prewarming cannot exceed this capacity |

### Worker prewarming

Use `--prewarm-workers 1` or `COBRA_MCP_PREWARM_WORKERS=1` to start idle worker processes during server startup. The default is `0`, which disables prewarming. The configured value must be a non-negative integer and cannot exceed `COBRA_MCP_WORKER_POOL_SIZE`.

Repeated startup prewarm calls do not duplicate existing live workers. Prewarming removes dead worker entries, keeps workers idle, and does nothing after pool shutdown. Prewarming imports the worker runtime up front, but it does not load or deserialize a metabolic model. The first model-specific computation can therefore still incur model loading and solver startup latency.

Additional worker processes consume memory even while idle. Enable prewarming only when worker-start latency is more important than that memory overhead.

#### Worker timeout behavior

For worker-routed operations, `timeout_s` starts before worker-capacity acquisition and includes queue wait. The operation deadline is then used for model hydration and execution. The worker has a separate Stage-2 hard read deadline calculated from the remaining budget:

```text
remaining = original timeout_s - elapsed queue/hydration time
hard_deadline_s = max(2.5 * remaining + 2.0, remaining + 5.0)
```

The hard deadline is the bounded fallback that allows cleanup headroom after the cooperative solver timeout. The default small-model FBA fast lane is separate and is bounded by its own in-process `asyncio.wait_for` timeout.

### Evaluation repetitions

The deterministic regression evaluation script and pytest wrapper use `repeats`, not independent LLM agent runs. `COBRA_MCP_EVAL_REPEATS` controls the script and `run_eval()` default and must be a positive integer; the default is `1`. The pytest wrapper explicitly requests `repeats=1`. An invalid or zero repeat setting raises a validation error instead of silently changing the run count.

For backward compatibility, `run_eval(runs_per_task=...)` is still accepted as an alias for `run_eval(repeats=...)`. The report retains `runs_per_task` alongside `repeats` for compatibility.

---

## Tool Reference (20 Tools)

Every tool exposes standard MCP annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`) and returns a structured JSON envelope capped at 32 KiB.

### 1. Model Lifecycle & I/O

| Tool | Purpose | Annotations | Cost |
| :--- | :--- | :--- | :--- |
| `load_bundled_model` | Load offline bundled COBRApy models (`textbook`, `salmonella`, `iJO1366`) | `idempotent` | instant–seconds |
| `load_model_from_file` | Load `.xml`, `.xml.gz`, or `.json` from inside the active workspace root | `idempotent` | seconds |
| `load_model_from_string` | Load inline SBML XML or COBRA JSON string with identical security caps | `idempotent` | instant–seconds |
| `load_model_from_bigg` | Opt-in HTTPS fetch from `https://bigg.ucsd.edu` (`allow_network` required) | `idempotent`, `openWorld` | seconds |
| `manage_revisions` | `list`, `lineage`, `release`, or `clear_all` active revisions | `destructive`, `idempotent` | instant |

### 2. Inspection & Discovery

| Tool | Purpose | Annotations | Cost |
| :--- | :--- | :--- | :--- |
| `get_model_summary` | Metadata, counts, objective, compartments, medium count, available solvers | `readOnly`, `idempotent` | instant |
| `query_model_entities` | Paginated search over reactions, metabolites, or genes by substring/compartment/subsystem | `readOnly`, `idempotent` | instant |
| `diff_revisions` | Deterministic structural diff between two revisions | `readOnly`, `idempotent` | instant |

### 3. Transactional Batch Editing

| Tool | Purpose | Annotations | Cost |
| :--- | :--- | :--- | :--- |
| `edit_model` | Atomically apply validated bounds, objective, medium, gene/reaction KOs, and reaction add/remove onto a forked child revision | `idempotent` | instant |

### 4. Core Optimization & Flux Analysis

| Tool | Purpose | Annotations | Cost |
| :--- | :--- | :--- | :--- |
| `run_fba` | FBA or pFBA (`glpk` default); rejects non-optimal statuses | `readOnly`, `idempotent` | instant–seconds |
| `run_fva` | Flux Variability Analysis with optional `fastSNP`/`cycleFreeFlux` loopless mode & progress notifications | `readOnly`, `idempotent` | seconds–minutes |
| `run_production_envelope` | 1D/2D growth vs. production trade-off envelope | `readOnly`, `idempotent` | seconds |
| `run_flux_sampling` | Seeded `optgp` or `achr` flux sampling with progress notifications | `readOnly`, `idempotent` | seconds–minutes |

### 5. Perturbation & Deletion Screening

| Tool | Purpose | Annotations | Cost |
| :--- | :--- | :--- | :--- |
| `run_moma_or_room` | Linear MOMA (`glpk`), quadratic MOMA (`[qp]`), or ROOM relative to a reference run/revision | `readOnly`, `idempotent` | seconds |
| `run_deletion_screen` | Single (`order=1`) or double (`order=2`) gene/reaction KO screen with explicit per-target `solver_status` & `outcome` separation | `readOnly`, `idempotent` | seconds–minutes |

### 6. Quality Control, Comparison & Counterfactual Diagnostics

| Tool | Purpose | Annotations | Cost |
| :--- | :--- | :--- | :--- |
| `run_model_qc` | Mass/charge balance (excluding pseudo-reactions), blocked reactions, dead-end metabolites, unbounded flux without objective | `readOnly`, `idempotent` | seconds |
| `compare_flux_runs` | Compare two optimal flux runs (objective delta, L1/L2 distance, cosine similarity, top flux deltas) | `readOnly`, `idempotent` | instant |
| `diagnose_and_verify_fixes` | Counterfactual fork-and-re-solve diagnosis for infeasible, unbounded, or zero-growth revisions | `idempotent` | seconds |

### 7. Provenance & Export

| Tool | Purpose | Annotations | Cost |
| :--- | :--- | :--- | :--- |
| `verify_replay` | Execute the generated standalone COBRApy script in an isolated subprocess and verify Tier A invariants | `readOnly`, `idempotent` | seconds |
| `export_model_or_script` | Export SBML (`.xml` / `.xml.gz`), COBRA JSON, or verified `.py` replay script inside the workspace root | `idempotent` | seconds |

---

## MCP Resources (14 Templates) & Prompts (5 Workflows)

### Resources

- **Model inspection:** `model://{revision_id}/summary`, `reactions`, `metabolites`, `genes`, `media`, `diff/{other_revision_id}`
- **Run artifacts:** `run://{run_id}/summary`, `fluxes`, `table`, `samples`, `qc`, `diagnostics`
- **Reproducible scripts:** `script://{revision_id}/replay.py`, `script://{run_id}/replay.py`

### Prompts

- `knockout_screen` — End-to-end gene/reaction KO screen with MOMA follow-up and replay verification
- `media_optimization` — Iterative uptake bound optimization on forked revisions
- `infeasibility_diagnosis` — Counterfactual diagnosis and verified repair workflow
- `model_baseline_qc` — Comprehensive baseline quality control checklist
- `flux_variability_comparison` — Side-by-side FBA, FVA, and optional sampling comparison

---

## Comparative Evaluation Status

The repository's evaluation harness reports two distinct result classes:

- **Measured:** the 18 Cobra-MCP task results execute against the real in-process `MCPServer` + `AppState` implementation. Pass/fail, call count, and Cobra-MCP timing fields are generated by the live harness.
- **Modeled:** gem-mcp baseline values are estimates reconstructed from a prior source inspection and are explicitly labeled as modeled in the harness. The harness does not claim a live gem-mcp run or a measured gem-mcp response-size limit.
- **Unmeasured:** worker startup latency, first-call latency, subsequent-call latency, and additional worker-memory overhead. This README does not provide fabricated performance benchmarks.

The modeled baseline is not used to claim that gem-mcp responses are unbounded. Its historical source-style model dump estimates are not evidence of either a response cap or the absence of one. Cobra-MCP's own tools return a 32 KiB-capped envelope and use paginated MCP resources for full artifacts.

The comparative output-size values in the harness are estimates for selected tasks, not independent end-to-end measurements of another implementation.

| Capability | Cobra-MCP | gem-mcp source-inspection baseline |
| :--- | :--- | :--- |
| Transactional batch editing | `edit_model` validates and forks a revision atomically | Modeled as separate in-place edit behavior |
| Counterfactual diagnostics | `diagnose_and_verify_fixes` forks and re-solves candidates | Modeled as absent |
| Provenance replay | `script://` resources and `verify_replay` | Modeled as absent |
| Model QC and flux-run comparison | `run_model_qc`, `compare_flux_runs` | Modeled as absent |
| Flux sampling and production envelopes | Seeded `optgp`/`achr` sampling and 1D/2D envelopes | Modeled as absent |
| SBML/XML and path handling | 5-stage hardened XML loader, workspace sandbox, zero-pickle persistence | Source-inspection baseline only; no live comparison |

---

## Security Model

- **Workspace-Root Sandbox:** Local file reads and exports require either MCP client `roots` or `--workspace-root` (`COBRA_MCP_WORKSPACE_ROOT`). Paths are canonicalized and checked against traversal and symlink escape (`SECURITY_PATH_TRAVERSAL`).
- **Hardened SBML/XML Pipeline:** All SBML inputs (bundled, file, inline string, BiGG) pass through streaming bounded gzip decompression (25 MiB compressed / 100 MiB cumulative decompressed across multi-member streams), BOM/encoding validation, lexical DTD/entity rejection, hardened `lxml` parsing (`resolve_entities=False, no_network=True, load_dtd=False`), and a 20,000-entity complexity cap.
- **Zero Pickle:** Optional disk persistence (`--store-dir`) uses atomic canonical JSON writes only.
- **Network Off by Default:** `load_model_from_bigg` fails closed (`SECURITY_NETWORK_DISABLED`) unless `--allow-network` / `COBRA_MCP_ALLOW_NETWORK=1` is set, and strictly enforces the `https://bigg.ucsd.edu` allowlist.
- **HTTP Transport Safety:** `streamable-http` binds `127.0.0.1` by default with Host/Origin DNS-rebinding protection. Binding non-localhost interfaces is rejected unless `--allow-non-localhost-http` plus explicit `--allowed-hosts` and `--allowed-origins` are provided (deploy behind TLS and reverse-proxy authentication).

---

## Known Limitations

- **Gap-filling is out of scope for v1:** COBRApy gap-filling requires an external universal reaction database and MILP solver; it is intentionally omitted in v1 to preserve offline-by-default operation.
- **Non-uniqueness of FBA flux vectors:** Individual FBA flux vectors can vary across solvers, versions, and platforms for identical optimal objectives; `verify_replay` compares objective values and structural invariants rather than raw non-unique FBA flux vectors.
- **Seeded sampling reproducibility:** `run_flux_sampling` seeds are reproducible for a pinned `numpy` + `cobra` + platform combination, not guaranteed bit-identical across different BLAS/OS builds.
- **Canonical revision precision:** Canonical revision hashes round mathematical floating-point values, including reaction bounds and stoichiometry, to 12 decimal places. Names, notes, annotations and reaction subsystems are intentionally excluded. Models that differ only below this canonical precision can share the same revision ID.
- **Worker-prewarming memory:** Prewarmed subprocesses remain resident and consume memory even while idle. No startup-latency or memory-overhead improvement is claimed because no benchmarks were supplied or executed.
- **Model loading remains on the first computation:** Prewarming starts worker runtimes but does not preload or deserialize a COBRApy metabolic model. First-call model hydration, deserialization, and solver startup may remain slower.
- **Evaluation repeats are deterministic regressions:** `COBRA_MCP_EVAL_REPEATS` controls repeated execution of the scripted 18-task regression harness. It does not control independent LLM agent evaluation runs.
- **Comparative gem-mcp values are not live measurements:** The harness's gem-mcp baseline is modeled from prior source inspection. It does not establish gem-mcp response-size caps or make a live capability comparison.
- **Windows loopback requirement:** Python 3.12's `asyncio` on Windows uses `127.0.0.1` TCP loopback for `socket._fallback_socketpair()`. Environments that block `127.0.0.1` loopback TCP prevent Python `asyncio` stdio servers from starting.
- **Solver licensing:** `cobra-mcp` itself is licensed under **LGPL-2.1-or-later** (compatible with COBRApy's LGPL-2.1-or-later / GPL-2.0-or-later license), while the default `swiglpk`/GLPK dependency is **GPL-3.0-or-later**. See [LICENSE](LICENSE) for details.

---

## Development & Testing

```bash
pip install -e ".[dev]"
pytest -v --cov=cobra_mcp -m "not network"
```

See [CHANGELOG.md](CHANGELOG.md) for release history and our Semantic Versioning policy.
