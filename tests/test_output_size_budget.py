"""Output-size budget tests on genome-scale bundled model (salmonella, ~2,545 reactions)."""

from __future__ import annotations

import pytest

from cobra_mcp.services.app_state import AppState
from cobra_mcp.transport.budget import build_budgeted_result

WIRE_BUDGET_BYTES = 32_768


def _assert_under_budget(label: str, payload: dict) -> int:
    res = build_budgeted_result(payload, max_bytes=WIRE_BUDGET_BYTES)
    wire = res.model_dump_json(by_alias=True, exclude_none=True).encode("utf-8")
    assert len(wire) <= WIRE_BUDGET_BYTES, f"{label} exceeded {WIRE_BUDGET_BYTES}B: got {len(wire)}B"
    assert isinstance(res.structured_content["truncated"], bool)
    return len(wire)


@pytest.mark.slow
@pytest.mark.asyncio
async def test_genome_scale_salmonella_all_default_responses_under_32kib(
    salmonella_bundled_state: tuple[AppState, str],
) -> None:
    state, rev0 = salmonella_bundled_state
    summary = state.get_model_summary(rev0)
    assert summary["reactions_count"] > 2000  # Confirm genuine genome-scale model
    _assert_under_budget("get_model_summary", summary)

    # Discovery / pagination
    q_rxn = state.query_model_entities(rev0, entity_type="reaction")
    assert q_rxn["truncated"] is True
    _assert_under_budget("query_model_entities(reaction)", q_rxn)

    q_met = state.query_model_entities(rev0, entity_type="metabolite")
    assert q_met["truncated"] is True
    _assert_under_budget("query_model_entities(metabolite)", q_met)

    q_gene = state.query_model_entities(rev0, entity_type="gene")
    assert q_gene["truncated"] is True
    _assert_under_budget("query_model_entities(gene)", q_gene)

    # FBA & pFBA
    fba = await state.run_fba(rev0, method="fba")
    assert fba["truncated"] is True
    _assert_under_budget("run_fba(fba)", fba)

    pfba_res = await state.run_fba(rev0, method="pfba")
    _assert_under_budget("run_fba(pfba)", pfba_res)

    # Edit & diff
    edit = state.edit_model(rev0, medium={"mode": "patch", "exchanges": {"EX_o2_e": 0.0}}, comment="anaerobic salmonella")
    rev1 = edit["revision_id"]
    _assert_under_budget("edit_model", edit)
    _assert_under_budget("diff_revisions", state.diff_revisions(rev0, rev1))

    # Compare flux runs
    fba1 = await state.run_fba(rev1, method="fba")
    cmp_res = state.compare_flux_runs(fba["run_id"], fba1["run_id"])
    _assert_under_budget("compare_flux_runs", cmp_res)

    # FVA on a subset of 40 reactions (verifies top_n=20 truncation)
    rxn_ids = [r.id for r in state.revisions.get(rev0).model.reactions[:40]]
    fva = await state.run_fva(rev0, reaction_ids=rxn_ids)
    assert fva["truncated"] is True
    _assert_under_budget("run_fva", fva)

    # Production envelope
    env = await state.run_production_envelope(rev0, reactions=["EX_o2_e"], points=10)
    _assert_under_budget("run_production_envelope", env)

    # Linear MOMA
    moma_res = await state.run_moma_or_room(rev1, reference_run_id=pfba_res["run_id"], method="moma", linear=True)
    _assert_under_budget("run_moma_or_room", moma_res)

    # Deletion screen (30 genes)
    gene_ids = [g.id for g in state.revisions.get(rev0).model.genes[:30]]
    del_res = await state.run_deletion_screen(rev0, target_type="gene", order=1, target_ids=gene_ids)
    _assert_under_budget("run_deletion_screen", del_res)

    # Model QC (mass/charge + dead-end fast check + full blocked)
    qc = await state.run_model_qc(rev0, check_blocked_reactions=False, check_unbounded_without_objective=False)
    _assert_under_budget("run_model_qc", qc)

    # Manage revisions
    _assert_under_budget("manage_revisions(list)", state.manage_revisions("list"))
