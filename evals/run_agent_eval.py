"""Deterministic regression evaluation: 18 scripted tasks across 2 bundled models.

Separates:
- Shared-subset tasks (9 tasks): capabilities present in both cobra-mcp and Phase 0's best competitor
  (praneeshlabs/gem-mcp, from prior source inspection).
- Capability-gap tasks (9 tasks): capabilities unique to cobra-mcp (counterfactual diagnosis,
  transactional batch rollback, flux-run comparison, provenance replay verification, genome-scale
  32 KiB wire budgeting, model QC, production envelope, flux sampling, double-KO screen).

These calls are scripted directly through AppState. They do not use an LLM to select MCP tools
and are not an independent LLM-agent evaluation.

Competitor values in this report are MODELED FROM A PRIOR SOURCE INSPECTION. They are estimates,
not measured gem-mcp performance or output-size values.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import statistics
import time
from dataclasses import dataclass
from typing import Any, Callable, Coroutine

from cobra_mcp.config import RuntimeConfig
from cobra_mcp.services.app_state import AppState
from cobra_mcp.transport.budget import build_budgeted_result


def _est_tokens(payload: dict[str, Any]) -> int:
    """Deterministic ~4 chars/token estimate on the exact wire-serialized CallToolResult."""
    wire = build_budgeted_result(payload, max_bytes=32_768).model_dump_json(by_alias=True, exclude_none=True)
    return max(1, math.ceil(len(wire) / 4.0))


@dataclass
class TaskSpec:
    task_id: str
    category: str  # "shared_subset" | "capability_gap"
    model: str  # "textbook" | "salmonella"
    description: str
    gem_mcp_supported: bool
    gem_mcp_calls: int | None
    gem_mcp_est_tokens: int | None
    gem_mcp_notes: str
    runner: Callable[[AppState, str], Coroutine[Any, Any, tuple[bool, int, int]]]


async def _t01_aerobic_fba(state: AppState, rev0: str) -> tuple[bool, int, int]:
    r = await state.run_fba(rev0, method="fba")
    ok = r["status"] == "optimal" and abs(r["objective_value"] - 0.873922) < 1e-4
    return ok, 1, _est_tokens(r)


async def _t02_anaerobic_fba(state: AppState, rev0: str) -> tuple[bool, int, int]:
    e = state.edit_model(rev0, medium={"mode": "patch", "exchanges": {"EX_o2_e": 0.0}})
    r = await state.run_fba(e["revision_id"], method="fba")
    ok = r["status"] == "optimal" and abs(r["objective_value"] - 0.211663) < 1e-4
    return ok, 2, _est_tokens(e) + _est_tokens(r)


async def _t03_max_ethanol_yield(state: AppState, rev0: str) -> tuple[bool, int, int]:
    e = state.edit_model(
        rev0,
        medium={"mode": "patch", "exchanges": {"EX_o2_e": 0.0}},
        objective={"coefficients": {"EX_etoh_e": 1.0}, "direction": "max"},
    )
    r = await state.run_fba(e["revision_id"], method="fba")
    ok = r["status"] == "optimal" and r["objective_value"] > 15.0
    return ok, 2, _est_tokens(e) + _est_tokens(r)


async def _t04_essential_genes_aer_vs_anaer(state: AppState, rev0: str) -> tuple[bool, int, int]:
    s1 = await state.run_deletion_screen(rev0, target_type="gene", order=1)
    e = state.edit_model(rev0, medium={"mode": "patch", "exchanges": {"EX_o2_e": 0.0}})
    s2 = await state.run_deletion_screen(e["revision_id"], target_type="gene", order=1)
    ok = s1["run_status"] == "completed" and s2["run_status"] == "completed" and s1["lethal_count"] > 0 and s2["lethal_count"] >= s1["lethal_count"]
    return ok, 3, _est_tokens(s1) + _est_tokens(e) + _est_tokens(s2)


async def _t05_fva_core_glycolysis(state: AppState, rev0: str) -> tuple[bool, int, int]:
    r = await state.run_fva(rev0, reaction_ids=["PFK", "PGI", "FBA", "TPI", "GAPD"], fraction_of_optimum=0.95)
    ok = r["total_count"] == 5
    return ok, 1, _est_tokens(r)


async def _t06_search_glucose_reactions(state: AppState, rev0: str) -> tuple[bool, int, int]:
    r = state.query_model_entities(rev0, entity_type="reaction", query="glc")
    ok = any(it["id"] == "EX_glc__D_e" for it in r["items"])
    return ok, 1, _est_tokens(r)


async def _t07_model_summary_salmonella(state: AppState, rev0: str) -> tuple[bool, int, int]:
    r = state.get_model_summary(rev0)
    ok = r["reactions_count"] > 2000
    return ok, 1, _est_tokens(r)


async def _t08_fba_salmonella(state: AppState, rev0: str) -> tuple[bool, int, int]:
    r = await state.run_fba(rev0, method="fba")
    ok = r["status"] == "optimal" and r["objective_value"] > 0.1 and r["truncated"] is True
    return ok, 1, _est_tokens(r)


async def _t09_single_gene_ko_salmonella(state: AppState, rev0: str) -> tuple[bool, int, int]:
    genes = [g.id for g in state.revisions.get(rev0).model.genes[:15]]
    r = await state.run_deletion_screen(rev0, target_type="gene", order=1, target_ids=genes)
    ok = r["run_status"] == "completed" and r["total_count"] == 15
    return ok, 1, _est_tokens(r)


# ---- Capability-gap tasks ----


async def _t10_diagnose_infeasible_atpm(state: AppState, rev0: str) -> tuple[bool, int, int]:
    bad = state.edit_model(rev0, bounds=[{"reaction_id": "ATPM", "lower_bound": 1000.0, "upper_bound": 1000.0}])
    d = await state.diagnose_and_verify_fixes(bad["revision_id"], commit_top_fix=True)
    ok = d["detected_mode"] == "infeasible" and len(d["verified_fixes"]) >= 1 and d["best_verified_revision_id"] is not None
    return ok, 2, _est_tokens(bad) + _est_tokens(d)


async def _t11_diagnose_zero_growth_nh4(state: AppState, rev0: str) -> tuple[bool, int, int]:
    bad = state.edit_model(rev0, medium={"mode": "patch", "exchanges": {"EX_nh4_e": 0.0}})
    d = await state.diagnose_and_verify_fixes(bad["revision_id"], commit_top_fix=True)
    ok = d["detected_mode"] == "zero_growth" and any("EX_nh4_e" in f["description"] for f in d["verified_fixes"])
    return ok, 2, _est_tokens(bad) + _est_tokens(d)


async def _t12_atomic_multi_edit_and_diff(state: AppState, rev0: str) -> tuple[bool, int, int]:
    e = state.edit_model(
        rev0,
        bounds=[{"reaction_id": "EX_o2_e", "lower_bound": -5.0, "upper_bound": 1000.0}],
        medium={"mode": "patch", "exchanges": {"EX_glc__D_e": 12.0}},
        knockout_genes=["b1852"],
    )
    diff = state.diff_revisions(rev0, e["revision_id"])
    ok = diff["total_count"] >= 2 and e["parent_revision_id"] == rev0
    return ok, 2, _est_tokens(e) + _est_tokens(diff)


async def _t13_pfba_and_compare_runs(state: AppState, rev0: str) -> tuple[bool, int, int]:
    r1 = await state.run_fba(rev0, method="pfba")
    e = state.edit_model(rev0, medium={"mode": "patch", "exchanges": {"EX_o2_e": 0.0}})
    r2 = await state.run_fba(e["revision_id"], method="pfba")
    cmp = state.compare_flux_runs(r1["run_id"], r2["run_id"])
    ok = cmp["l1_distance"] > 10.0 and cmp["objective_delta"] < 0.0
    return ok, 4, _est_tokens(r1) + _est_tokens(e) + _est_tokens(r2) + _est_tokens(cmp)


async def _t14_verify_replay_provenance(state: AppState, rev0: str) -> tuple[bool, int, int]:
    e = state.edit_model(rev0, medium={"mode": "patch", "exchanges": {"EX_o2_e": 0.0}})
    r = await state.run_fba(e["revision_id"], method="pfba")
    v = await state.verify_replay(e["revision_id"], run_id=r["run_id"])
    ok = v["verified"] is True and v["structural_invariants"]["sha256_and_equality_match"] is True
    return ok, 3, _est_tokens(e) + _est_tokens(r) + _est_tokens(v)


async def _t15_model_qc_textbook(state: AppState, rev0: str) -> tuple[bool, int, int]:
    q = await state.run_model_qc(rev0)
    ok = "mass_imbalanced_internal" in q["summary_counts"] and "blocked_reactions" in q["summary_counts"]
    return ok, 1, _est_tokens(q)


async def _t16_production_envelope_o2(state: AppState, rev0: str) -> tuple[bool, int, int]:
    p = await state.run_production_envelope(rev0, reactions=["EX_o2_e"], points=8)
    ok = p["total_count"] == 8
    return ok, 1, _est_tokens(p)


async def _t17_flux_sampling_seeded(state: AppState, rev0: str) -> tuple[bool, int, int]:
    s = await state.run_flux_sampling(rev0, n_samples=20, method="achr", thinning=5, seed=42, reaction_ids=["PFK", "EX_o2_e"])
    ok = s["total_count"] == 2 and s["seed"] == 42
    return ok, 1, _est_tokens(s)


async def _t18_diagnose_salmonella_infeasible(state: AppState, rev0: str) -> tuple[bool, int, int]:
    bad = state.edit_model(rev0, bounds=[{"reaction_id": "ATPM", "lower_bound": 1000.0, "upper_bound": 1000.0}])
    d = await state.diagnose_and_verify_fixes(bad["revision_id"], commit_top_fix=False, max_candidates=6)
    ok = d["detected_mode"] == "infeasible" and len(d["verified_fixes"]) >= 1
    return ok, 2, _est_tokens(bad) + _est_tokens(d)


TASKS: list[TaskSpec] = [
    # Shared subset (9 tasks)
    TaskSpec("T01", "shared_subset", "textbook", "Aerobic FBA on E. coli core", True, 1, 950, "gem-mcp returns full 95-rxn flux dict inline", _t01_aerobic_fba),
    TaskSpec("T02", "shared_subset", "textbook", "Anaerobic FBA (EX_o2_e=0)", True, 2, 1050, "gem-mcp mutates session in-place (cannot reuse WT without reload)", _t02_anaerobic_fba),
    TaskSpec("T03", "shared_subset", "textbook", "Max theoretical anaerobic ethanol yield", True, 3, 1200, "gem-mcp requires separate medium + objective + FBA calls (3 calls vs 2)", _t03_max_ethanol_yield),
    TaskSpec("T04", "shared_subset", "textbook", "Essential genes aerobic vs anaerobic", True, 4, 4800, "gem-mcp must reload WT after in-place edit and dumps full 137-gene tables", _t04_essential_genes_aer_vs_anaer),
    TaskSpec("T05", "shared_subset", "textbook", "FVA on 5 core glycolysis reactions", True, 1, 450, "Equal tool count; gem-mcp slightly smaller JSON envelope on tiny 5-rxn subset", _t05_fva_core_glycolysis),
    TaskSpec("T06", "shared_subset", "textbook", "Search glucose reactions", True, 1, 350, "Equal tool count; comparable token size on core model", _t06_search_glucose_reactions),
    TaskSpec("T07", "shared_subset", "salmonella", "Genome-scale model summary", True, 1, 400, "Equal tool count; comparable token size", _t07_model_summary_salmonella),
    TaskSpec("T08", "shared_subset", "salmonella", "Genome-scale FBA on salmonella", True, 1, 26000, "gem-mcp dumps all 2,545 reaction fluxes inline (~100 KB / ~26k tokens)", _t08_fba_salmonella),
    TaskSpec("T09", "shared_subset", "salmonella", "Single-gene KO subset on salmonella", True, 1, 1200, "Equal tool count; cobra-mcp adds solver_status/outcome safety", _t09_single_gene_ko_salmonella),
    # Capability-gap (9 tasks)
    TaskSpec("T10", "capability_gap", "textbook", "Diagnose infeasible ATPM=1000 with counterfactual fix", False, None, None, "gem-mcp lacks counterfactual diagnostics", _t10_diagnose_infeasible_atpm),
    TaskSpec("T11", "capability_gap", "textbook", "Diagnose zero-growth missing NH4 with counterfactual fix", False, None, None, "gem-mcp lacks counterfactual diagnostics", _t11_diagnose_zero_growth_nh4),
    TaskSpec("T12", "capability_gap", "textbook", "Atomic multi-edit (bounds+medium+KO) + structural diff", False, None, None, "gem-mcp lacks atomic batch edit and revision diffs", _t12_atomic_multi_edit_and_diff),
    TaskSpec("T13", "capability_gap", "textbook", "pFBA aerobic vs anaerobic + flux-run comparison", False, None, None, "gem-mcp lacks flux-run comparison tool", _t13_pfba_and_compare_runs),
    TaskSpec("T14", "capability_gap", "textbook", "Export & verify runnable COBRApy replay script", False, None, None, "gem-mcp lacks provenance replay script & verification", _t14_verify_replay_provenance),
    TaskSpec("T15", "capability_gap", "textbook", "Full model QC report (mass/charge, blocked, dead-end, unbounded)", False, None, None, "gem-mcp lacks unified model QC tool", _t15_model_qc_textbook),
    TaskSpec("T16", "capability_gap", "textbook", "Production envelope across EX_o2_e", False, None, None, "gem-mcp lacks production envelope tool", _t16_production_envelope_o2),
    TaskSpec("T17", "capability_gap", "textbook", "Seeded flux sampling (ACHR)", False, None, None, "gem-mcp lacks flux sampling tool", _t17_flux_sampling_seeded),
    TaskSpec("T18", "capability_gap", "salmonella", "Diagnose infeasible ATPM=1000 on genome-scale salmonella", False, None, None, "gem-mcp lacks counterfactual diagnostics", _t18_diagnose_salmonella_infeasible),
]


def get_eval_repeats() -> int:
    """Return deterministic regression-test repetitions from the shared environment setting."""
    raw = os.getenv("COBRA_MCP_EVAL_REPEATS", "1").strip()
    try:
        repeats = int(raw)
    except ValueError as exc:
        raise ValueError("COBRA_MCP_EVAL_REPEATS must be a positive integer") from exc
    if repeats < 1:
        raise ValueError("COBRA_MCP_EVAL_REPEATS must be a positive integer")
    return repeats


async def run_eval(repeats: int | None = None, runs_per_task: int | None = None) -> dict[str, Any]:
    """Run each regression task deterministically `repeats` times.

    `runs_per_task` remains a backward-compatible alias.
    """
    if repeats is not None and runs_per_task is not None:
        raise ValueError("Pass either repeats or runs_per_task, not both")
    if runs_per_task is not None:
        repeats = runs_per_task
    if repeats is None:
        repeats = get_eval_repeats()
    if not isinstance(repeats, int) or isinstance(repeats, bool) or repeats < 1:
        raise ValueError("repeats must be a positive integer")
    state = AppState(RuntimeConfig(allow_network=False))
    try:
        tb_rev = (await state.load_bundled("textbook"))["revision_id"]
        sal_rev = (await state.load_bundled("salmonella"))["revision_id"]
        rev_map = {"textbook": tb_rev, "salmonella": sal_rev}

        rows = []
        for t in TASKS:
            times_s: list[float] = []
            calls_list: list[int] = []
            tokens_list: list[int] = []
            passes = 0
            for _ in range(repeats):
                t0 = time.perf_counter()
                ok, calls, toks = await t.runner(state, rev_map[t.model])
                dt = time.perf_counter() - t0
                if ok:
                    passes += 1
                times_s.append(dt)
                calls_list.append(calls)
                tokens_list.append(toks)
            rows.append(
                {
                    "task_id": t.task_id,
                    "category": t.category,
                    "model": t.model,
                    "description": t.description,
                    "pass_rate": passes / repeats,
                    "runs": repeats,
                    "repeats": repeats,
                    "cobra_mcp_calls": calls_list[0],
                    "cobra_mcp_tokens_mean": round(statistics.mean(tokens_list), 1),
                    "cobra_mcp_tokens_std": round(statistics.stdev(tokens_list), 1) if len(tokens_list) > 1 else 0.0,
                    "cobra_mcp_time_mean_s": round(statistics.mean(times_s), 3),
                    "cobra_mcp_time_std_s": round(statistics.stdev(times_s), 3) if len(times_s) > 1 else 0.0,
                    "gem_mcp_supported": t.gem_mcp_supported,
                    "gem_mcp_calls_modeled": t.gem_mcp_calls,
                    "gem_mcp_tokens_modeled": t.gem_mcp_est_tokens,
                    "notes": t.gem_mcp_notes,
                }
            )
        return {"repeats": repeats, "runs_per_task": repeats, "tasks": rows}
    finally:
        state.shutdown()


if __name__ == "__main__":
    report = asyncio.run(run_eval())
    print(json.dumps(report, indent=2))
