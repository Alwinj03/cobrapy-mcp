"""Unit tests and direct COBRApy correctness comparisons for all analysis & lifecycle tools."""

from __future__ import annotations

import math
from pathlib import Path

import cobra
import pytest
from cobra.flux_analysis import (
    find_blocked_reactions,
    flux_variability_analysis,
    moma,
    pfba,
    production_envelope,
    single_gene_deletion,
    single_reaction_deletion,
)
from cobra.io import load_model, to_json
from cobra.util.solver import linear_reaction_coefficients

from cobra_mcp.config import RuntimeConfig
from cobra_mcp.errors import CobraMCPError, ErrorCode
from cobra_mcp.services.app_state import AppState
from cobra_mcp.store.canonical import canonicalize_model
from cobra_mcp.store.disk_store import DiskStore
from cobra_mcp.transport.budget import build_budgeted_error, build_budgeted_result
from cobra_mcp.transport.http_security import build_http_security_settings
from cobra_mcp.__main__ import _parse_args


# ---- Unit tests: errors, canonical hashing, disk store, HTTP security, budgeting ----


def test_prewarm_workers_config_validation() -> None:
    assert RuntimeConfig(prewarm_workers=0).prewarm_workers == 0
    with pytest.raises(ValueError):
        RuntimeConfig(prewarm_workers=-1)
    with pytest.raises(ValueError):
        RuntimeConfig(worker_pool_size=1, prewarm_workers=2)


def test_prewarm_workers_cli_parsing() -> None:
    args = _parse_args(["--prewarm-workers", "2"])
    assert args.prewarm_workers == 2


def test_error_taxonomy_complete_and_envelope() -> None:
    assert len(ErrorCode) == 44
    for code in ErrorCode:
        err = CobraMCPError(code, f"msg for {code.value}")
        env = err.to_envelope()
        assert env["error"]["code"] == code.value
        assert isinstance(env["error"]["hint"], str) and len(env["error"]["hint"]) > 0
        assert isinstance(env["error"]["retryable"], bool)


def test_canonical_hash_determinism_and_metadata_exclusion() -> None:
    m1 = load_model("textbook")
    m2 = m1.copy()
    # Non-mathematical metadata excluded from canonical hash
    m2.notes["extra_note"] = "ignored"
    m2.reactions[0].name = "Different Display Name"
    s1 = canonicalize_model(m1)
    s2 = canonicalize_model(m2)
    assert s1.sha256 == s2.sha256
    assert s1.canonical_dict == s2.canonical_dict

    # Mathematical change MUST change hash
    m2.reactions.get_by_id("EX_o2_e").lower_bound = 0.0
    assert canonicalize_model(m1).sha256 != canonicalize_model(m2).sha256


def test_canonical_hash_uses_twelve_decimal_precision() -> None:
    m1 = load_model("textbook")
    below_precision = m1.copy()
    above_precision = m1.copy()
    below_precision.reactions.get_by_id("EX_o2_e").lower_bound -= 1e-13
    above_precision.reactions.get_by_id("EX_o2_e").lower_bound -= 1e-11

    base = canonicalize_model(m1)
    assert canonicalize_model(below_precision).sha256 == base.sha256
    assert canonicalize_model(above_precision).sha256 != base.sha256


def test_disk_store_json_only_and_recovery(tmp_path: Path) -> None:
    store_dir = tmp_path / "store"
    ds = DiskStore(store_dir)
    model_json = to_json(load_model("textbook"))
    ds.save_revision("rev_0123456789ab", model_json, {"source": "bundled:textbook", "sha256": "abc"})
    ds.save_run("run_0123456789ab", {"run_id": "run_0123456789ab", "summary": {"status": "optimal"}})

    # Verify JSON files only (zero pickle)
    files = list(store_dir.rglob("*"))
    assert all(p.is_dir() or p.suffix == ".json" for p in files)

    stored_revs = ds.iter_stored_revisions()
    assert len(stored_revs) == 1
    assert stored_revs[0][0].name == "rev_0123456789ab.json"
    assert (ds.runs_dir / "run_0123456789ab.json").exists()


def test_http_security_defaults_and_non_localhost_guard() -> None:
    cfg_local = RuntimeConfig()
    sec = build_http_security_settings(cfg_local)
    assert sec.enable_dns_rebinding_protection is True
    assert any("127.0.0.1" in h for h in sec.allowed_hosts)

    # Non-localhost bind without explicit flag MUST be rejected
    cfg_unsafe = RuntimeConfig(http_host="0.0.0.0", allow_non_localhost_http=False)
    with pytest.raises(CobraMCPError) as exc:
        build_http_security_settings(cfg_unsafe)
    assert exc.value.code == ErrorCode.SECURITY_HTTP_UNSAFE_BIND

    # Non-localhost bind with flag but empty allowlists MUST still be rejected
    cfg_no_allow = RuntimeConfig(http_host="0.0.0.0", allow_non_localhost_http=True)
    with pytest.raises(CobraMCPError) as exc2:
        build_http_security_settings(cfg_no_allow)
    assert exc2.value.code == ErrorCode.SECURITY_HTTP_UNSAFE_BIND

    # Explicit allowlists succeed
    cfg_ok = RuntimeConfig(
        http_host="0.0.0.0",
        allow_non_localhost_http=True,
        allowed_hosts=["mcp.example.com"],
        allowed_origins=["https://app.example.com"],
    )
    sec_ok = build_http_security_settings(cfg_ok)
    assert "mcp.example.com" in sec_ok.allowed_hosts


def test_wire_budget_caps_and_explicit_truncation() -> None:
    huge = {
        "items": [{"id": f"R_{i}", "desc": "x" * 200} for i in range(500)],
        "truncated": False,
        "total_count": 500,
    }
    res = build_budgeted_result(huge, max_bytes=8192)
    wire = res.model_dump_json(by_alias=True, exclude_none=True).encode("utf-8")
    assert len(wire) <= 8192
    assert res.structured_content is not None
    assert res.structured_content["truncated"] is True

    huge_err = CobraMCPError(
        ErrorCode.SOLVER_ERROR,
        "failed",
        details={"blob": "z" * 40000},
    )
    err_res = build_budgeted_error(huge_err, max_bytes=4096)
    err_wire = err_res.model_dump_json(by_alias=True, exclude_none=True).encode("utf-8")
    assert len(err_wire) <= 4096
    assert err_res.is_error is True


# ---- Lifecycle, I/O, discovery, and transactional batch edit tests ----


@pytest.mark.asyncio
async def test_lifecycle_load_export_inline_and_manage(app_state: AppState, tmp_workspace: Path) -> None:
    r0 = await app_state.load_bundled("textbook")
    rev0 = r0["revision_id"]
    assert r0["reactions_count"] == 95
    assert r0["metabolites_count"] == 72

    summary = app_state.get_model_summary(rev0)
    assert summary["reactions_count"] == 95
    assert "glpk" in summary["available_solvers"]

    # Query reactions, metabolites, genes
    q_rxn = app_state.query_model_entities(rev0, entity_type="reaction", query="EX_glc")
    assert any(it["id"] == "EX_glc__D_e" for it in q_rxn["items"])
    q_met = app_state.query_model_entities(rev0, entity_type="metabolite", compartment="e", limit=10)
    assert q_met["total_count"] > 10 and q_met["truncated"] is True
    q_gene = app_state.query_model_entities(rev0, entity_type="gene", query="b2779")
    assert len(q_gene["items"]) == 1

    # Export SBML, gzipped SBML, JSON, and replay.py, then re-load from file and inline string
    exp_sbml = await app_state.export_artifact(rev0, path="tb.xml", artifact_type="sbml")
    assert Path(exp_sbml["written_path"]).exists()
    exp_gz = await app_state.export_artifact(rev0, path="tb.xml.gz", artifact_type="sbml_gz")
    assert Path(exp_gz["written_path"]).exists()
    exp_json = await app_state.export_artifact(rev0, path="tb.json", artifact_type="json")
    assert Path(exp_json["written_path"]).exists()
    exp_py = await app_state.export_artifact(rev0, path="replay_tb.py", artifact_type="replay_py")
    assert Path(exp_py["written_path"]).exists()

    reloaded_sbml = await app_state.load_from_file("tb.xml")
    assert reloaded_sbml["revision_id"] == rev0  # content-hashed dedup!

    reloaded_gz = await app_state.load_from_file("tb.xml.gz")
    assert reloaded_gz["revision_id"] == rev0

    reloaded_json = await app_state.load_from_file("tb.json")
    assert reloaded_json["revision_id"] == rev0

    sbml_text = (tmp_workspace / "tb.xml").read_text(encoding="utf-8")
    inline_sbml = await app_state.load_from_string(sbml_text, fmt="sbml", label="inline_tb")
    assert inline_sbml["revision_id"] == rev0

    json_text = to_json(load_model("textbook"))
    inline_json = await app_state.load_from_string(json_text, fmt="json", label="inline_json_tb")
    assert inline_json["revision_id"] == rev0

    # Manage revisions: list, lineage, release, clear_all
    listed = app_state.manage_revisions("list")
    assert listed["total_count"] == 1
    lineage = app_state.manage_revisions("lineage", revision_id=rev0)
    assert lineage["lineage"] == [rev0]
    rel = app_state.manage_revisions("release", revision_id=rev0)
    assert rel["released_revision_id"] == rev0
    clr = app_state.manage_revisions("clear_all")
    assert clr["cleared_count"] == 0


@pytest.mark.asyncio
async def test_transactional_batch_edit_and_diff(textbook_state: tuple[AppState, str]) -> None:
    state, rev0 = textbook_state
    parent_sha = state.revisions.get(rev0).sha256

    edited = state.edit_model(
        rev0,
        bounds=[{"reaction_id": "EX_o2_e", "lower_bound": 0.0, "upper_bound": 1000.0}],
        medium={"mode": "patch", "exchanges": {"EX_glc__D_e": 15.0}},
        knockout_genes=["b1852"],
        add_reactions=[
            {
                "id": "SYNTH_TEST_RXN",
                "name": "Synthetic Test",
                "formula": "atp_c + h2o_c -> adp_c + pi_c + h_c",
                "lower_bound": 0.0,
                "upper_bound": 10.0,
            },
            {
                "id": "SYNTH_STOICH_RXN",
                "stoichiometry": {"pyr_c": -1.0, "lac__D_c": 1.0},
                "lower_bound": -5.0,
                "upper_bound": 5.0,
            },
        ],
        remove_reactions=["FRD7"],
        comment="multi-edit test",
    )
    rev1 = edited["revision_id"]
    assert rev1 != rev0
    assert edited["parent_revision_id"] == rev0
    assert state.revisions.get(rev0).sha256 == parent_sha  # parent untouched
    assert len(edited["diff"]["reactions_added"]) == 2
    assert "FRD7" in edited["diff"]["reactions_removed"]

    diff = state.diff_revisions(rev0, rev1)
    assert diff["total_count"] > 0

    lineage = state.manage_revisions("lineage", revision_id=rev1)
    assert lineage["lineage"] == [rev0, rev1]


# ---- Correctness tests vs direct COBRApy calls ----


@pytest.mark.asyncio
async def test_correctness_fba_and_pfba(textbook_state: tuple[AppState, str]) -> None:
    state, rev0 = textbook_state
    direct_model = load_model("textbook")
    direct_model.solver = "glpk"

    direct_fba = direct_model.optimize()
    mcp_fba = await state.run_fba(rev0, method="fba", solver="glpk")
    assert mcp_fba["status"] == "optimal"
    assert math.isclose(mcp_fba["objective_value"], float(direct_fba.objective_value), rel_tol=1e-5, abs_tol=1e-6)

    direct_pfba = pfba(direct_model)
    obj_coeffs = linear_reaction_coefficients(direct_model)
    direct_primary = sum(float(c) * float(direct_pfba.fluxes[r.id]) for r, c in obj_coeffs.items())
    mcp_pfba = await state.run_fba(rev0, method="pfba", solver="glpk")
    assert mcp_pfba["status"] == "optimal"
    assert math.isclose(mcp_pfba["objective_value"], direct_primary, rel_tol=1e-5, abs_tol=1e-6)
    assert math.isclose(mcp_pfba["total_flux"], float(direct_pfba.objective_value), rel_tol=1e-4, abs_tol=1e-4)

    # Replay verification for both FBA and pFBA
    v_fba = await state.verify_replay(rev0, run_id=mcp_fba["run_id"])
    assert v_fba["verified"] is True
    v_pfba = await state.verify_replay(rev0, run_id=mcp_pfba["run_id"])
    assert v_pfba["verified"] is True


@pytest.mark.asyncio
async def test_correctness_fva_and_loopless(textbook_state: tuple[AppState, str]) -> None:
    state, rev0 = textbook_state
    rxn_subset = ["PFK", "PGI", "EX_o2_e", "EX_glc__D_e", "Biomass_Ecoli_core"]
    direct_model = load_model("textbook")
    direct_model.solver = "glpk"
    direct_df = flux_variability_analysis(direct_model, reaction_list=rxn_subset, fraction_of_optimum=0.9)

    mcp_fva = await state.run_fva(rev0, reaction_ids=rxn_subset, fraction_of_optimum=0.9, solver="glpk")
    rows = {r["reaction_id"]: r for r in state.runs.get(mcp_fva["run_id"]).artifacts["table"]}
    for rid in rxn_subset:
        assert math.isclose(rows[rid]["minimum"], float(direct_df.loc[rid, "minimum"]), abs_tol=1e-4)
        assert math.isclose(rows[rid]["maximum"], float(direct_df.loc[rid, "maximum"]), abs_tol=1e-4)

    # Loopless cycleFreeFlux
    mcp_ll = await state.run_fva(rev0, reaction_ids=["PFK", "PGI"], loopless="cycleFreeFlux", solver="glpk")
    assert mcp_ll["total_count"] == 2

    # Replay verification for FVA
    v_fva = await state.verify_replay(rev0, run_id=mcp_fva["run_id"])
    assert v_fva["verified"] is True


@pytest.mark.asyncio
async def test_correctness_production_envelope(textbook_state: tuple[AppState, str]) -> None:
    state, rev0 = textbook_state
    direct_model = load_model("textbook")
    direct_model.solver = "glpk"
    direct_env = production_envelope(direct_model, reactions=["EX_o2_e"], points=8)

    mcp_env = await state.run_production_envelope(rev0, reactions=["EX_o2_e"], points=8, solver="glpk")
    rows = state.runs.get(mcp_env["run_id"]).artifacts["table"]
    assert len(rows) == len(direct_env)
    for row, (_, drow) in zip(rows, direct_env.iterrows()):
        assert math.isclose(row["flux_maximum"], float(drow["flux_maximum"]), abs_tol=1e-4)

    v_env = await state.verify_replay(rev0, run_id=mcp_env["run_id"])
    assert v_env["verified"] is True


@pytest.mark.asyncio
async def test_correctness_flux_sampling_and_seed_reproducibility(textbook_state: tuple[AppState, str]) -> None:
    state, rev0 = textbook_state
    s1 = await state.run_flux_sampling(rev0, n_samples=25, method="achr", thinning=5, seed=123, reaction_ids=["PFK", "EX_o2_e"])
    s2 = await state.run_flux_sampling(rev0, n_samples=25, method="achr", thinning=5, seed=123, reaction_ids=["PFK", "EX_o2_e"])
    assert s1["total_count"] == 2
    st1 = {r["reaction_id"]: r["mean"] for r in s1["reaction_stats_preview"]}
    st2 = {r["reaction_id"]: r["mean"] for r in s2["reaction_stats_preview"]}
    for rid in ("PFK", "EX_o2_e"):
        assert math.isclose(st1[rid], st2[rid], abs_tol=1e-9)

    v_samp = await state.verify_replay(rev0, run_id=s1["run_id"])
    assert v_samp["verified"] is True


@pytest.mark.asyncio
async def test_correctness_moma_room_and_compare_flux_runs(textbook_state: tuple[AppState, str]) -> None:
    state, rev0 = textbook_state
    wt = await state.run_fba(rev0, method="pfba")
    ko = state.edit_model(rev0, knockout_reactions=["PFK"])
    rev_ko = ko["revision_id"]

    # Direct linear MOMA
    dm_wt = load_model("textbook")
    dm_wt.solver = "glpk"
    wt_sol = pfba(dm_wt)
    dm_ko = dm_wt.copy()
    dm_ko.reactions.get_by_id("PFK").knock_out()
    direct_moma = moma(dm_ko, solution=wt_sol, linear=True)

    mcp_moma = await state.run_moma_or_room(rev_ko, reference_run_id=wt["run_id"], method="moma", linear=True)
    assert mcp_moma["status"] == "optimal"
    assert math.isclose(mcp_moma["objective_value"], float(direct_moma.objective_value), rel_tol=1e-4, abs_tol=1e-4)

    # Compare WT vs MOMA flux runs
    cmp_res = state.compare_flux_runs(wt["run_id"], mcp_moma["run_id"])
    assert cmp_res["l1_distance"] > 0.0
    assert -1.0 <= cmp_res["cosine_similarity"] <= 1.0 + 1e-9

    # Replay verification for MOMA and flux comparison
    v_moma = await state.verify_replay(rev_ko, run_id=mcp_moma["run_id"])
    assert v_moma["verified"] is True
    v_cmp = await state.verify_replay(rev_ko, run_id=cmp_res["run_id"])
    assert v_cmp["verified"] is True


@pytest.mark.asyncio
async def test_correctness_deletion_screen_and_status_semantics(textbook_state: tuple[AppState, str]) -> None:
    state, rev0 = textbook_state
    dm = load_model("textbook")
    dm.solver = "glpk"

    # Single gene deletion subset
    genes = ["b2779", "b1779", "b1852", "b3919", "b0114"]
    direct_sgd = single_gene_deletion(dm, gene_list=genes)
    mcp_sgd = await state.run_deletion_screen(rev0, target_type="gene", order=1, target_ids=genes)
    assert mcp_sgd["run_status"] == "completed"
    assert mcp_sgd["has_solver_failures"] is False
    assert mcp_sgd["solver_failure_count"] == 0
    rows = state.runs.get(mcp_sgd["run_id"]).artifacts["table"]
    assert len(rows) == len(genes)
    direct_sgd_map = {next(iter(row["ids"])): row for _, row in direct_sgd.iterrows()}
    for r in rows:
        assert r["solver_status"] in ("optimal", "infeasible")
        assert r["outcome"] in ("lethal", "impaired", "neutral")
        gid = r["ids"][0]
        direct_row = direct_sgd_map[gid]
        if r["solver_status"] == "optimal":
            assert math.isclose(r["growth"], float(direct_row["growth"]), abs_tol=1e-4)

    # Single reaction deletion subset
    rxns = ["GAPD", "PFK", "ACALD"]
    direct_srd = single_reaction_deletion(dm, reaction_list=rxns)
    mcp_srd = await state.run_deletion_screen(rev0, target_type="reaction", order=1, target_ids=rxns)
    assert mcp_srd["total_count"] == len(direct_srd)

    # Double gene deletion small subset (C(3, 2) = 3 distinct pairs)
    mcp_dgd = await state.run_deletion_screen(rev0, target_type="gene", order=2, target_ids=genes[:3])
    assert mcp_dgd["order"] == 2
    assert mcp_dgd["total_count"] == 3

    # Replay verification for deletion screen
    v_del = await state.verify_replay(rev0, run_id=mcp_sgd["run_id"])
    assert v_del["verified"] is True


@pytest.mark.asyncio
async def test_correctness_model_qc(textbook_state: tuple[AppState, str]) -> None:
    state, rev0 = textbook_state
    dm = load_model("textbook")
    dm.solver = "glpk"
    direct_blocked = set(find_blocked_reactions(dm))

    mcp_qc = await state.run_model_qc(rev0)
    qc_art = state.runs.get(mcp_qc["run_id"]).artifacts["qc"]
    assert set(qc_art["blocked_reactions"]) == direct_blocked
    assert "mass_imbalanced_internal" in mcp_qc["summary_counts"]
    assert "charge_imbalanced_internal" in mcp_qc["summary_counts"]
    assert "blocked_reactions" in mcp_qc["summary_counts"]
    assert "dead_end_metabolites" in mcp_qc["summary_counts"]
    assert "unbounded_without_objective" in mcp_qc["summary_counts"]

    v_qc = await state.verify_replay(rev0, run_id=mcp_qc["run_id"])
    assert v_qc["verified"] is True
