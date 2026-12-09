"""Smoke tests for the optional HiGHS and OSQP-backed solver paths."""

from __future__ import annotations

import pytest

from cobra_mcp.services.app_state import AppState


@pytest.mark.asyncio
async def test_highs_fba_path(textbook_state: tuple[AppState, str]) -> None:
    pytest.importorskip("highspy")
    state, revision_id = textbook_state

    result = await state.run_fba(revision_id, method="fba", solver="highs")

    assert result["status"] == "optimal"
    assert result["objective_value"] == pytest.approx(0.8739215069, rel=1e-4, abs=1e-5)


@pytest.mark.asyncio
async def test_osqp_quadratic_moma_path(textbook_state: tuple[AppState, str]) -> None:
    pytest.importorskip("osqp")
    pytest.importorskip("highspy")
    state, revision_id = textbook_state
    reference = await state.run_fba(revision_id, method="pfba", solver="highs")
    knockout = state.edit_model(revision_id, knockout_reactions=["PFK"])

    result = await state.run_moma_or_room(
        knockout["revision_id"],
        reference_run_id=reference["run_id"],
        method="moma",
        linear=False,
        solver="highs",
        timeout_s=60.0,
    )

    assert result["status"] == "optimal"
    assert result["linear"] is False
    assert result["solver"] == "hybrid"
