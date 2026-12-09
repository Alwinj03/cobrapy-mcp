"""Solver-aware golden-value tests on E. coli core (textbook)."""

from __future__ import annotations

import math

import pytest

from cobra_mcp.services.app_state import AppState

SOLVER_TOL = {
    "glpk": {"abs": 1e-5, "rel": 1e-4},
    "highs": {"abs": 1e-5, "rel": 1e-4},
}


@pytest.mark.asyncio
async def test_golden_textbook_aerobic_and_anaerobic_growth(textbook_state: tuple[AppState, str]) -> None:
    state, rev0 = textbook_state
    tol = SOLVER_TOL["glpk"]

    # Aerobic glucose minimal medium golden biomass
    aer = await state.run_fba(rev0, method="fba", solver="glpk")
    assert aer["status"] == "optimal"
    assert math.isclose(aer["objective_value"], 0.8739215069684305, abs_tol=tol["abs"], rel_tol=tol["rel"])

    # Anaerobic glucose minimal medium (EX_o2_e = 0)
    anaer_edit = state.edit_model(rev0, medium={"mode": "patch", "exchanges": {"EX_o2_e": 0.0}}, comment="anaerobic")
    anaer = await state.run_fba(anaer_edit["revision_id"], method="fba", solver="glpk")
    assert anaer["status"] == "optimal"
    assert math.isclose(anaer["objective_value"], 0.21166294973531055, abs_tol=tol["abs"], rel_tol=tol["rel"])


@pytest.mark.asyncio
async def test_golden_max_theoretical_ethanol_yield_anaerobic(textbook_state: tuple[AppState, str]) -> None:
    state, rev0 = textbook_state
    tol = SOLVER_TOL["glpk"]

    # Switch to anaerobic and maximize EX_etoh_e secretion
    etoh_rev = state.edit_model(
        rev0,
        medium={"mode": "patch", "exchanges": {"EX_o2_e": 0.0}},
        objective={"coefficients": {"EX_etoh_e": 1.0}, "direction": "max"},
        comment="max anaerobic ethanol",
    )["revision_id"]
    res = await state.run_fba(etoh_rev, method="fba", solver="glpk")
    assert res["status"] == "optimal"
    # With EX_glc__D_e = -10 and EX_o2_e = 0, stoichiometric max ethanol is 20.0 (2 mol etoh / mol glc; yields 20 ATP > 8.39 ATPM)
    assert res["objective_value"] > 15.0
    assert res["objective_value"] <= 20.0 + 1e-4
    # Verify deterministic golden value matches direct COBRApy
    from cobra.io import load_model

    dm = load_model("textbook")
    dm.solver = "glpk"
    dm.reactions.get_by_id("EX_o2_e").lower_bound = 0.0
    dm.objective = "EX_etoh_e"
    expected = float(dm.optimize().objective_value)
    assert math.isclose(res["objective_value"], expected, abs_tol=tol["abs"], rel_tol=tol["rel"])


@pytest.mark.asyncio
async def test_golden_essential_genes_textbook(textbook_state: tuple[AppState, str]) -> None:
    state, rev0 = textbook_state
    screen = await state.run_deletion_screen(rev0, target_type="gene", order=1, solver="glpk")
    assert screen["run_status"] == "completed"
    assert screen["solver_failure_count"] == 0
    rows = state.runs.get(screen["run_id"]).artifacts["table"]
    lethal_genes = {r["ids"][0] for r in rows if r["outcome"] == "lethal"}
    # Verified 7 essential genes on E. coli core (textbook) aerobic glucose minimal medium
    expected_essential = {"b0720", "b1136", "b1779", "b2415", "b2416", "b2779", "b2926"}
    assert lethal_genes == expected_essential, f"Expected {expected_essential}; got {lethal_genes}"
    assert screen["lethal_count"] == len(lethal_genes)
    assert screen["lethal_count"] == screen["lethal_zero_growth_count"] + screen["lethal_infeasible_count"]
