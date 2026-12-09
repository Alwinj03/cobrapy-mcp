"""Fault-injection counterfactual diagnostic benchmark across 2 models (textbook & salmonella)."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from cobra_mcp.services.app_state import AppState


@dataclass(frozen=True)
class FaultCase:
    name: str
    model: str
    edit_kwargs: dict
    expected_mode: str
    expected_target_tokens: tuple[str, ...]


TEXTBOOK_FAULTS: list[FaultCase] = [
    FaultCase(
        name="tb_forced_atpm_infeasible",
        model="textbook",
        edit_kwargs={"bounds": [{"reaction_id": "ATPM", "lower_bound": 1000.0, "upper_bound": 1000.0}]},
        expected_mode="infeasible",
        expected_target_tokens=("ATPM",),
    ),
    FaultCase(
        name="tb_forced_pfk_infeasible",
        model="textbook",
        edit_kwargs={"bounds": [{"reaction_id": "PFK", "lower_bound": 500.0, "upper_bound": 1000.0}]},
        expected_mode="infeasible",
        expected_target_tokens=("PFK",),
    ),
    FaultCase(
        name="tb_no_glucose_infeasible_atpm",
        model="textbook",
        edit_kwargs={"medium": {"mode": "patch", "exchanges": {"EX_glc__D_e": 0.0}}},
        expected_mode="infeasible",
        expected_target_tokens=("ATPM", "EX_glc__D_e", "closed exchange"),
    ),
    FaultCase(
        name="tb_zero_growth_no_nh4",
        model="textbook",
        edit_kwargs={"medium": {"mode": "patch", "exchanges": {"EX_nh4_e": 0.0}}},
        expected_mode="zero_growth",
        expected_target_tokens=("EX_nh4_e",),
    ),
    FaultCase(
        name="tb_zero_growth_no_pi",
        model="textbook",
        edit_kwargs={"medium": {"mode": "patch", "exchanges": {"EX_pi_e": 0.0}}},
        expected_mode="zero_growth",
        expected_target_tokens=("EX_pi_e",),
    ),
    FaultCase(
        name="tb_zero_growth_no_glucose_relaxed_atpm",
        model="textbook",
        edit_kwargs={
            "bounds": [{"reaction_id": "ATPM", "lower_bound": 0.0, "upper_bound": 1000.0}],
            "medium": {"mode": "patch", "exchanges": {"EX_glc__D_e": 0.0}},
        },
        expected_mode="zero_growth",
        expected_target_tokens=("EX_glc__D_e", "EX_fru_e", "EX_gln__L_e", "EX_glu__L_e", "EX_mal__L_e", "closed exchange"),
    ),
    FaultCase(
        name="tb_anaerobic_high_atpm_infeasible",
        model="textbook",
        edit_kwargs={
            "medium": {"mode": "patch", "exchanges": {"EX_o2_e": 0.0}},
            "bounds": [{"reaction_id": "ATPM", "lower_bound": 50.0, "upper_bound": 1000.0}],
        },
        expected_mode="infeasible",
        expected_target_tokens=("ATPM", "closed exchange"),
    ),
    FaultCase(
        name="tb_forced_biomass_impossible",
        model="textbook",
        edit_kwargs={"bounds": [{"reaction_id": "Biomass_Ecoli_core", "lower_bound": 10.0, "upper_bound": 100.0}]},
        expected_mode="infeasible",
        expected_target_tokens=("Biomass_Ecoli_core",),
    ),
]

SALMONELLA_FAULTS: list[FaultCase] = [
    FaultCase(
        name="sal_forced_atpm_infeasible",
        model="salmonella",
        edit_kwargs={"bounds": [{"reaction_id": "ATPM", "lower_bound": 1000.0, "upper_bound": 1000.0}]},
        expected_mode="infeasible",
        expected_target_tokens=("ATPM",),
    ),
    FaultCase(
        name="sal_zero_growth_no_nh4",
        model="salmonella",
        edit_kwargs={"medium": {"mode": "patch", "exchanges": {"EX_nh4_e": 0.0}}},
        expected_mode="zero_growth",
        expected_target_tokens=("EX_nh4_e", "closed exchange"),
    ),
    FaultCase(
        name="sal_zero_growth_no_pi",
        model="salmonella",
        edit_kwargs={"medium": {"mode": "patch", "exchanges": {"EX_pi_e": 0.0}}},
        expected_mode="zero_growth",
        expected_target_tokens=("EX_pi_e", "closed exchange"),
    ),
    FaultCase(
        name="sal_zero_growth_no_so4",
        model="salmonella",
        edit_kwargs={"medium": {"mode": "patch", "exchanges": {"EX_so4_e": 0.0}}},
        expected_mode="zero_growth",
        expected_target_tokens=("EX_so4_e", "closed exchange"),
    ),
]


def _matches_any(fix_desc: str, tokens: tuple[str, ...]) -> bool:
    low = fix_desc.lower()
    return any(tok.lower() in low for tok in tokens)


@pytest.mark.asyncio
async def test_diagnostics_fault_injection_benchmark_textbook(textbook_state: tuple[AppState, str]) -> None:
    state, rev0 = textbook_state
    top1_hits = 0
    top3_hits = 0
    for case in TEXTBOOK_FAULTS:
        faulty_rev = state.edit_model(rev0, **case.edit_kwargs, comment=case.name)["revision_id"]
        diag = await state.diagnose_and_verify_fixes(faulty_rev, diagnosis_mode="auto", commit_top_fix=True, max_candidates=10)
        assert diag["detected_mode"] == case.expected_mode, f"{case.name}: got {diag['detected_mode']}"
        fixes = diag["verified_fixes"]
        assert len(fixes) >= 1, f"{case.name}: expected at least 1 verified counterfactual fix"
        # Every returned fix MUST be counterfactually verified
        for fx in fixes:
            assert fx["verified"] is True
            assert fx["new_status"] == "optimal"
            assert fx["new_objective_value"] is not None and fx["new_objective_value"] > 1e-6
        assert diag["best_verified_revision_id"] is not None
        # Verify committed revision actually solves optimally
        recheck = await state.run_fba(diag["best_verified_revision_id"])
        assert recheck["status"] == "optimal" and recheck["objective_value"] > 1e-6

        if _matches_any(fixes[0]["description"], case.expected_target_tokens):
            top1_hits += 1
        if any(_matches_any(f["description"], case.expected_target_tokens) for f in fixes[:3]):
            top3_hits += 1

    # Also verify diagnostic replay on the last case
    v_diag = await state.verify_replay(faulty_rev, run_id=diag["run_id"])
    assert v_diag["verified"] is True

    top1_acc = top1_hits / len(TEXTBOOK_FAULTS)
    top3_acc = top3_hits / len(TEXTBOOK_FAULTS)
    assert top1_acc >= 0.75, f"Textbook Top-1 accuracy too low: {top1_acc:.2%}"
    assert top3_acc >= 0.85, f"Textbook Top-3 accuracy too low: {top3_acc:.2%}"


@pytest.mark.slow
@pytest.mark.asyncio
async def test_diagnostics_fault_injection_benchmark_salmonella(
    salmonella_bundled_state: tuple[AppState, str],
) -> None:
    state, rev0 = salmonella_bundled_state
    top1_hits = 0
    top3_hits = 0
    for case in SALMONELLA_FAULTS:
        faulty_rev = state.edit_model(rev0, **case.edit_kwargs, comment=case.name)["revision_id"]
        diag = await state.diagnose_and_verify_fixes(faulty_rev, diagnosis_mode="auto", commit_top_fix=False, max_candidates=10)
        assert diag["detected_mode"] == case.expected_mode, f"{case.name}: got {diag['detected_mode']}"
        fixes = diag["verified_fixes"]
        assert len(fixes) >= 1, f"{case.name}: no verified fix found"
        for fx in fixes:
            assert fx["verified"] is True and fx["new_status"] == "optimal"
        if _matches_any(fixes[0]["description"], case.expected_target_tokens):
            top1_hits += 1
        if any(_matches_any(f["description"], case.expected_target_tokens) for f in fixes[:3]):
            top3_hits += 1

    assert top3_hits / len(SALMONELLA_FAULTS) >= 0.75
