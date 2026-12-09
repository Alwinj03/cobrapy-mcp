"""Property-based tests (Hypothesis) for immutable revision semantics and replay fidelity."""

from __future__ import annotations

import asyncio
import math

from hypothesis import given, settings, strategies as st

from cobra_mcp.config import RuntimeConfig
from cobra_mcp.services.app_state import AppState

_EDITABLE_EXCHANGES = ["EX_glc__D_e", "EX_o2_e", "EX_nh4_e", "EX_pi_e"]
_EDITABLE_GENES = ["b1852", "b0114", "b0720", "b2276"]


@settings(max_examples=8, deadline=None)
@given(
    glc_uptake=st.floats(min_value=1.0, max_value=20.0, allow_nan=False, allow_infinity=False),
    o2_uptake=st.floats(min_value=0.0, max_value=25.0, allow_nan=False, allow_infinity=False),
    ko_gene=st.one_of(st.none(), st.sampled_from(_EDITABLE_GENES)),
)
def test_property_edits_never_mutate_parent_and_dedup_deterministically(
    glc_uptake: float,
    o2_uptake: float,
    ko_gene: str | None,
) -> None:
    async def _run() -> None:
        state = AppState(RuntimeConfig(allow_network=False))
        try:
            rev0 = (await state.load_bundled("textbook"))["revision_id"]
            parent_sha = state.revisions.get(rev0).sha256
            parent_fba = (await state.run_fba(rev0))["objective_value"]

            kwargs = {
                "medium": {"mode": "patch", "exchanges": {"EX_glc__D_e": round(glc_uptake, 3), "EX_o2_e": round(o2_uptake, 3)}},
                "knockout_genes": [ko_gene] if ko_gene else None,
            }
            c1 = state.edit_model(rev0, **kwargs)
            c2 = state.edit_model(rev0, **kwargs)

            # Identical edits deduplicate to identical content-hashed revision_id
            assert c1["revision_id"] == c2["revision_id"]
            assert c1["sha256"] == c2["sha256"]

            # Parent revision is completely unchanged
            assert state.revisions.get(rev0).sha256 == parent_sha
            parent_fba_after = (await state.run_fba(rev0))["objective_value"]
            assert math.isclose(parent_fba, parent_fba_after, abs_tol=1e-9)
        finally:
            state.shutdown()

    asyncio.run(_run())


@settings(max_examples=4, deadline=None)
@given(
    glc_uptake=st.floats(min_value=5.0, max_value=15.0, allow_nan=False, allow_infinity=False),
    o2_uptake=st.floats(min_value=0.0, max_value=20.0, allow_nan=False, allow_infinity=False),
)
def test_property_exported_replay_script_reproduces_results(
    glc_uptake: float,
    o2_uptake: float,
) -> None:
    async def _run() -> None:
        state = AppState(RuntimeConfig(allow_network=False))
        try:
            rev0 = (await state.load_bundled("textbook"))["revision_id"]
            child = state.edit_model(
                rev0,
                medium={"mode": "patch", "exchanges": {"EX_glc__D_e": round(glc_uptake, 2), "EX_o2_e": round(o2_uptake, 2)}},
            )
            rev1 = child["revision_id"]
            fba = await state.run_fba(rev1, method="fba")
            ver = await state.verify_replay(rev1, run_id=fba["run_id"])
            assert ver["verified"] is True
            assert ver["structural_invariants"]["sha256_and_equality_match"] is True
        finally:
            state.shutdown()

    asyncio.run(_run())
