# Changelog

All notable changes to `cobra-mcp` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Versioning & Compatibility Policy

- **MAJOR (`X.0.0`)**: Breaking changes to MCP tool names, required input fields,
  structured output envelope contracts, resource URI templates, or error codes.
- **MINOR (`0.X.0`)**: Backward-compatible new tools, optional parameters,
  new MCP resources/prompts, or solver backend additions.
- **PATCH (`0.1.X`)**: Bug fixes, security hardening, performance improvements,
  and dependency pin updates that preserve existing contracts.
- **Dependency Constraints**: Python `3.11`–`3.13`, `cobra>=0.32.1,<0.33`,
  `optlang>=1.9.1,<2.0`, `mcp>=2.3.0,<3.0`, `swiglpk>=5.0.13,<5.1`.
  CI covers the supported MCP 2.x dependency range.

## [Unreleased]

## [0.1.1] - 2026-12-10

### Fixed
- Queue worker-pool requests when all workers are occupied; route default small-model FBA through the in-process lane.
- Serialize in-process FBA on a dedicated solver thread and include its queue wait in the timeout budget.
- Synchronize worker shutdown with prewarming and acquisition to prevent orphan worker processes.
- Preserve `asyncio.CancelledError` while terminating and checking worker cleanup.
- Make traversal checks recognize both slash styles and apply ADS/Windows device-name checks only on Windows.
- Confirm worker reaping with `poll()` instead of an unconditional assertion.
- Include OSQP with HiGHS so COBRApy can activate its verified `hybrid` solver interface.
- Keep the MCP SDK dependency compatible across 2.x; CI covers the supported range.

## [0.1.0] - 2026-12-09

### Added
- Initial release of `cobra-mcp` (`cobra-mcp` CLI, `python -m cobra_mcp`, `uvx cobra-mcp`).
- **20 MCP tools** across 7 groups: model lifecycle & I/O (`load_bundled_model`,
  `load_model_from_file`, `load_model_from_string`, `load_model_from_bigg`,
  `manage_revisions`), discovery (`get_model_summary`, `query_model_entities`,
  `diff_revisions`), transactional atomic batch editing (`edit_model`),
  flux analysis (`run_fba`, `run_fva`, `run_production_envelope`, `run_flux_sampling`),
  perturbation screening (`run_moma_or_room`, `run_deletion_screen`),
  quality control & counterfactual diagnostics (`run_model_qc`, `compare_flux_runs`,
  `diagnose_and_verify_fixes`), and provenance (`verify_replay`, `export_model_or_script`).
- **14 MCP resource templates** (`model://`, `run://`, `script://`) and **5 guided MCP prompts**.
- **Immutable content-hashed revisions** (`rev_<12-hex>`) with exact canonical equality
  deduplication and optional zero-pickle JSON disk persistence (`--store-dir`).
- **Hard 32 KiB wire-envelope budget** on all `CallToolResult` responses with explicit
  `truncated` flags and paginated resource URIs.
- **Counterfactual diagnostics** that fork candidate fixes, re-solve, and report only
  verified restorations.
- **5-stage hardened SBML/XML loader** blocking XXE, external DTDs, entity bombs,
  multi-member gzip bombs, and models exceeding 20,000 entities.
- **Hybrid execution model** (in-process for fast ops, isolated worker pool with
  cancellation, progress notifications, and OS process-tree cleanup for heavy ops).
- **44-code structured error taxonomy** with actionable hints and `retryable` flags.
