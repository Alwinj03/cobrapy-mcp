# Phase 6 — Red-Team Self-Audit & Known Limitations

This audit intentionally attacks `cobra-mcp` v0.1.0 across **technical, security, scientific-correctness, and LLM-agent UX** dimensions. Every finding is classified as **Mitigated & Tested**, **Partially Mitigated**, or **Accepted / Unmitigated**, with exact code and test evidence.

---

## Failure Mode Matrix (18 Concrete Failure Modes)

### A. Scientific-Correctness Failure Modes

| # | Failure Mode | Category | Status | Analysis & Evidence |
| :--- | :--- | :--- | :--- | :--- |
| **1** | **Treating non-optimal solver status as valid** | Scientific | **Mitigated & Tested** | `require_optimal()` ([solver_policy.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/src/cobra_mcp/adapter/solver_policy.py)) rejects `infeasible`, `unbounded`, `time_limit`, `numeric`, and unknown statuses with structured `ErrorCode.SOLVER_*` errors. `run_deletion_screen` preserves per-target `solver_status` separately from `outcome` and never classifies `timeout`/`unbounded`/`numeric`/`worker_error` as lethal ([ops.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/src/cobra_mcp/adapter/ops.py#L735-L756)). Verified in [test_adversarial_and_security.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/tests/test_adversarial_and_security.py) and [test_unit_and_correctness.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/tests/test_unit_and_correctness.py). |
| **2** | **Absolute tolerance issues in essentiality calls** | Scientific | **Partially Mitigated** | `run_deletion_screen` defaults to `growth_threshold=1e-6` (absolute) and `impaired_ratio=0.95` (relative). On slow-growing models (e.g., `wildtype_growth = 5e-6`), `1e-6` misclassifies 20% residual growth as lethal. Mitigated only by exposing `growth_threshold` and `wildtype_growth` in the output; no automatic relative-floor guard exists in v1. |
| **3** | **FVA / pFBA misuse & non-unique flux vectors** | Scientific | **Partially Mitigated** | FBA flux vectors are mathematically non-unique; different solvers/platforms can return different optimal fluxes for the same objective. `verify_replay` checks Tier A objective/structural invariants rather than raw FBA vectors ([replay_verifier.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/src/cobra_mcp/provenance/replay_verifier.py)). However, `compare_flux_runs` on two plain `fba` runs (instead of `pfba`) can report large L1/L2 deltas caused solely by alternate-optima degeneracy rather than biological change. |
| **4** | **Flux sampling non-convergence (no ESS / $\hat{R}$)** | Scientific | **Accepted (v1 limitation)** | `run_flux_sampling` ([ops.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/src/cobra_mcp/adapter/ops.py#L515-L580)) runs `optgp`/`achr` with `processes=1` and returns summary quantiles (`mean`, `std`, `q25`, `median`, `q75`), but computes **no MCMC convergence diagnostics** (split-$\hat{R}$, Geweke, or ESS). Small `n_samples`/`thinning` on a genome-scale GEM can silently return unconverged, autocorrelated estimates. |
| **5** | **Medium / exchange sign confusion** | Scientific / UX | **Partially Mitigated** | `edit_model(medium=...)` uses **positive** uptake magnitudes (`EX_glc__D_e: 10.0` sets `lb = -10.0`), whereas `edit_model(bounds=...)` uses **signed** bounds (`lb = -10.0`). Prompts warn agents of this distinction ([workflows.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/src/cobra_mcp/prompts/workflows.py#L43-L44)), and `ops.py` delegates to COBRApy's `model.medium`. However, non-BiGG models with reversed exchange stoichiometry (`-> glc_e`) can still invert uptake semantics silently. |
| **6** | **Gene vs. reaction KO semantics under GPR logic** | Scientific / UX | **Mitigated & Tested** | Knocking out one gene of an `OR` isozyme pair leaves the reaction active; knocking out one subunit of an `AND` complex disables it. `edit_model` explicitly returns `genes_knocked_out` AND `reactions_disabled_by_ko` in the diff ([ops.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/src/cobra_mcp/adapter/ops.py#L315-L327)) so an agent sees immediately if an isozyme compensated. |
| **7** | **Heuristic vs. exact IIS counterfactual diagnostics** | Scientific | **Partially Mitigated** | `diagnose_and_verify_fixes` ([ops.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/src/cobra_mcp/adapter/ops.py#L974-L1153)) verifies every reported fix via fork + re-solve (zero false-positive fixes; tested across 12 faults on `textbook` and `salmonella` in [test_diagnostics_benchmark.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/tests/test_diagnostics_benchmark.py)). However, it uses single-constraint relaxation and closed-exchange heuristics rather than exact MILP Irreducible Inconsistent Subsystem (IIS) computation, so coupled multi-constraint infeasibilities can go undiagnosed. |
| **8** | **Relaxed `fbc:chemicalFormula` validation in SBML** | Scientific | **Accepted Trade-off** | To load COBRApy's own bundled `salmonella` model, `_stage5_libsbml_to_cobra` ignores non-fatal `LIBSBML_SEV_ERROR` messages containing `"chemicalFormula"` ([sbml_secured.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/src/cobra_mcp/io/sbml_secured.py#L40-L50)). Malformed formulas in user SBML files may pass loading and produce missing/imbalanced formula flags during `run_model_qc`. |

---

### B. Security Failure Modes

| # | Failure Mode | Category | Status | Analysis & Evidence |
| :--- | :--- | :--- | :--- | :--- |
| **9** | **BiGG HTTP 3xx redirect bypass** | Security | **Mitigated & Tested** | `fetch_bigg_model_bytes` enforces the hardcoded `https://bigg.ucsd.edu` host allowlist on both the initial URL AND every HTTP 3xx redirect via `_PinnedBiGGRedirectHandler` ([bigg_client.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/src/cobra_mcp/io/bigg_client.py#L15-L55)). Verified in `test_bigg_host_allowlist_enforced` and `test_bigg_redirect_handler_blocks_off_host_and_http_downgrade` ([test_adversarial_and_security.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/tests/test_adversarial_and_security.py)). |
| **10** | **XXE, DTD, entity bombs & multi-member gzip bombs** | Security | **Mitigated & Tested** | 5-stage pipeline in [xml_guard.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/src/cobra_mcp/security/xml_guard.py) blocks XXE (with positive control), external DTDs, parameter entities, billion laughs, multi-member gzip bombs (25 MiB compressed / 100 MiB cumulative decompressed), and >20,000-entity models. Verified in [probe_3_secured_xml.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/verification/probe_3_secured_xml.py) and [test_adversarial_and_security.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/tests/test_adversarial_and_security.py). |
| **11** | **Path traversal, symlink escape & unsafe deserialization** | Security | **Mitigated & Tested** | Canonical workspace-root enforcement (`SECURITY_WORKSPACE_DISABLED`, `SECURITY_PATH_TRAVERSAL`), zero `pickle` anywhere (JSON-only `DiskStore`), and `overwrite=False` default (`VALIDATION_FILE_EXISTS`). Verified in [test_adversarial_and_security.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/tests/test_adversarial_and_security.py). |
| **12** | **Replay subprocess runs without an OS sandbox** | Security | **Constrained; residual risk documented** | `verify_replay` accepts no Python source from callers. It generates replay code from immutable revision/run records, and data values are emitted with Python `repr()`. User-controlled edit comments and source labels are excluded from generated code/docstrings; comments are static. A regression test injects a newline-bearing comment and confirms it is not executed. The child has a hard timeout, but still runs with the server account's OS privileges; this is not a seccomp/AppContainer sandbox, so a future generator defect or compromised dependency could execute with those privileges. Do not use replay verification as a sandbox for arbitrary scripts. |
| **13** | **HTTP transport lacks built-in auth** | Security | **Partially Mitigated** | `streamable-http` binds `127.0.0.1` by default with Host/Origin DNS-rebinding protection and rejects non-localhost binds without explicit opt-in + allowlists ([http_security.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/src/cobra_mcp/transport/http_security.py)). However, `cobra-mcp` does not implement built-in OAuth/JWT auth; remote deployments must sit behind an authenticated TLS reverse proxy. |

---

### C. Technical & Operational Failure Modes

| # | Failure Mode | Category | Status | Analysis & Evidence |
| :--- | :--- | :--- | :--- | :--- |
| **14** | **Windows `asyncio` loopback TCP hang** | Technical | **Accepted (Host Limitation)** | Python 3.12 on Windows (`AF_UNIX=False`) implements `asyncio.new_event_loop()` via `socket._fallback_socketpair()`, which executes an unbounded blocking `lsock.accept()` on `127.0.0.1`. Any Windows sandbox/firewall that silently drops loopback TCP causes Python MCP stdio servers to hang before startup. Documented in [README.md](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/README.md) and preflight-checked in the gate verifier. |
| **15** | **Worker spawn & JSON IPC latency on Windows** | Technical | **Partially Mitigated** | Lazy imports reduced stdio `initialize` to `~1.7s`, and fast ops run in-process via `HybridExecutor`, while heavy ops run in a pre-warmed worker pool ([worker_pool.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/src/cobra_mcp/executor/worker_pool.py)). Still, cold genome-scale SBML loads (`salmonella`) take `~4–11s`, and JSON serialization across worker pipes adds overhead on large models. |
| **16** | **Subprocess coverage blind spot** | Technical | **Accepted (Test Limitation)** | Parent-process `pytest-cov` reports 64% line coverage because worker subprocesses (`worker_main.py`, `ops.py`, `solver_policy.py`) and stdio subprocesses (`__main__.py`) execute outside parent trace hooks, even though those paths are functionally exercised by 38/38 passing integration/correctness tests. |

---

### D. LLM-Agent UX Failure Modes

| # | Failure Mode | Category | Status | Analysis & Evidence |
| :--- | :--- | :--- | :--- | :--- |
| **17** | **Silent truncation / invalid JSON on oversized `run://.../diagnostics`** | UX / Technical | **Mitigated & Tested** | All 20 tools strictly enforce the 32 KiB wire cap with explicit `truncated: true` ([budget.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/src/cobra_mcp/transport/budget.py), verified on genome-scale `salmonella` in [test_output_size_budget.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/tests/test_output_size_budget.py)), and `res_run_diagnostics` ([register.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/src/cobra_mcp/resources/register.py#L175-L186)) uses `_paginate_json()` so >32 KiB diagnostic payloads always return valid paginated JSON with explicit `truncated: true` and `next_uri`. Verified in `test_diagnostics_resource_paginates_valid_json_under_32kib`. |
| **18** | **Small-model token overhead vs. bare mutable servers** | UX | **Accepted Trade-off** | On trivial core-model tasks (`T02` anaerobic FBA, `T06` reaction search on `textbook`), `cobra-mcp`'s structured diff/provenance envelope adds `~11–39` tokens compared to a bare mutable server (`gem-mcp` modeled baseline). This trade-off buys ~36× token savings on genome-scale models (`salmonella` FBA: `711` vs `~26,000` tokens) and full reproducibility. |

---

## Known Limitations (Summary)

1. **No gap-filling in v1:** Deferred to preserve offline-by-default operation and avoid bundling an external universal reaction database.
2. **No MCMC convergence diagnostics in `run_flux_sampling`:** Users/agents must inspect sample size/thinning carefully; no automated $\hat{R}$ or ESS check is computed.
3. **Heuristic counterfactual diagnostics:** Does not compute exact MILP IIS for multi-constraint coupled infeasibilities.
4. **Solver & platform constraints:** `swiglpk` is GPL-3.0-or-later and depends on upstream wheel availability for future Python versions; quadratic MOMA requires installing `[qp]` (`osqp` + `highspy`); Windows hosts must permit `127.0.0.1` loopback TCP for Python 3.12 `asyncio`.
5. **Competitor benchmark caveat:** `cobra-mcp` metrics in [run_agent_eval.py](file:///c:/Users/Alwin/Downloads/New%20folder/cobrapy-mcp/evals/run_agent_eval.py) are measured live (90/90 runs), whereas `gem-mcp` comparison numbers are modeled from Phase 0 source inspection rather than live execution.

## Follow-up Fixes

- Worker-pool requests now wait for a worker slot; a single-slot queue regression test covers four simultaneous submissions.
- Default small-model FBA now qualifies for the in-process lane. Worker and in-process cancellation re-raise `asyncio.CancelledError`; tests cover both paths.
- In-process FBA calls now share one dedicated solver thread, preventing native GLPK calls from overlapping or migrating across threads; queue wait is covered by `timeout_s`.
- Path validation rejects parent traversal written with either slash style on every OS. ADS and reserved-device checks run only on Windows; path portability tests cover both rules.
- Worker cleanup checks the post-`wait()` `poll()` result and reports an unreaped process instead of asserting an expression that is always true.
- The `[highs]` extra now installs both `highspy` and `osqp`, matching the verified COBRApy `hybrid` interface. Optional HiGHS and quadratic MOMA tests run in a dedicated CI job.
- The MCP SDK dependency accepts `>=2.3.0,<3.0`; later 2.x API compatibility remains subject to the CI matrix.

**Local verification note:** Python compilation and TOML parsing passed. The full suite collects 58 tests; the targeted executor/security selection collected 28. Six synchronous path/reap checks passed and two Windows-only checks were skipped on this host. Async queue/cancellation tests were collected but could not be executed in the current Windows shell because asyncio loop initialization hangs under its loopback restriction; the CI matrix must run these async regressions on an unrestricted runner.
