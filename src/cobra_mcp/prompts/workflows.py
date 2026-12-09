"""Registers the 5 guided scientific workflow prompts on MCPServer."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer


def register_prompts(server: MCPServer) -> None:
    """Register all 5 guided COBRApy workflow prompts."""

    @server.prompt(
        name="knockout_screen",
        description="Guide an end-to-end single or double gene/reaction knockout screen with MOMA/FBA comparison and provenance verification.",
    )
    def knockout_screen(
        revision_id: str,
        target_type: str = "gene",
        focus_targets: str = "",
    ) -> str:
        return (
            f"Run a rigorous {target_type} knockout screen on revision {revision_id}:\n"
            f"1. Call get_model_summary('{revision_id}') and run_fba('{revision_id}', method='pfba') to establish wild-type growth (wt_run_id).\n"
            f"2. {'Inspect focus targets (' + focus_targets + ') via query_model_entities.' if focus_targets else 'Prepare full target screen.'}\n"
            f"3. Run run_deletion_screen('{revision_id}', target_type='{target_type}', order=1, method='fba'). "
            "Check run_status, solver_failure_count, lethal_zero_growth_count, and lethal_infeasible_count; NEVER treat outcome='solver_failure' targets as lethal.\n"
            "4. For top lethal/impaired hits, fork a child revision via edit_model(revision_id, knockout_genes=[...]), run run_moma_or_room(child_rev, reference_run_id=wt_run_id, method='moma', linear=True), and compare via compare_flux_runs.\n"
            "5. Verify reproducibility with verify_replay(revision_id, run_id=screen_run_id)."
        )

    @server.prompt(
        name="media_optimization",
        description="Systematically adjust exchange uptake bounds on forked revisions to maximize target growth or product secretion.",
    )
    def media_optimization(
        revision_id: str,
        target_reaction_id: str,
        candidate_nutrients: str = "",
    ) -> str:
        return (
            f"Optimize growth media on revision {revision_id} for target reaction {target_reaction_id}:\n"
            f"1. Read model://{revision_id}/media and call run_fba('{revision_id}') (base_run_id).\n"
            "2. If baseline is infeasible or zero-growth, call diagnose_and_verify_fixes first.\n"
            f"3. Fork candidate media revisions via edit_model('{revision_id}', medium={{'mode': 'patch', 'exchanges': {{...}}}}) "
            f"{'(varying: ' + candidate_nutrients + ')' if candidate_nutrients else ''} using positive uptake magnitudes.\n"
            f"4. Evaluate with run_fba and run_production_envelope(child_rev, reactions=['{target_reaction_id}']).\n"
            "5. Compare best revision with diff_revisions and compare_flux_runs, then run verify_replay."
        )

    @server.prompt(
        name="infeasibility_diagnosis",
        description="Diagnose an infeasible, unbounded, or zero-growth model revision using counterfactual fork-and-re-solve verification.",
    )
    def infeasibility_diagnosis(revision_id: str) -> str:
        return (
            f"Diagnose revision {revision_id}:\n"
            f"1. Call get_model_summary('{revision_id}') and read model://{revision_id}/media.\n"
            f"2. Call run_fba('{revision_id}') to confirm solver status (SOLVER_INFEASIBLE, SOLVER_UNBOUNDED, or zero growth).\n"
            f"3. Call diagnose_and_verify_fixes('{revision_id}', diagnosis_mode='auto', commit_top_fix=True).\n"
            "4. Inspect run://{diag_run_id}/diagnostics and ONLY report fixes marked verified=true.\n"
            "5. If best_verified_revision_id is returned, run diff_revisions and verify_replay."
        )

    @server.prompt(
        name="model_baseline_qc",
        description="Run comprehensive baseline quality control (mass/charge balance, blocked reactions, dead-ends, unbounded cycles, FBA, replay).",
    )
    def model_baseline_qc(revision_id: str) -> str:
        return (
            f"Run baseline QC on revision {revision_id}:\n"
            f"1. Call get_model_summary('{revision_id}') and confirm entity count <= 20000 and available_solvers.\n"
            f"2. Call run_model_qc('{revision_id}') and inspect run://{{qc_run_id}}/qc.\n"
            f"3. Call run_fba('{revision_id}', method='pfba'); if non-optimal or zero growth, run diagnose_and_verify_fixes.\n"
            f"4. Run run_fva('{revision_id}') on key exchange/core reactions.\n"
            f"5. Call verify_replay('{revision_id}') and inspect script://{revision_id}/replay.py."
        )

    @server.prompt(
        name="flux_variability_comparison",
        description="Compare flux distributions, FVA spans, and optional flux sampling between two model revisions.",
    )
    def flux_variability_comparison(
        base_revision_id: str,
        target_revision_id: str,
        fraction_of_optimum: str = "0.95",
    ) -> str:
        return (
            f"Compare revisions {base_revision_id} vs {target_revision_id} (fraction_of_optimum={fraction_of_optimum}):\n"
            f"1. Call diff_revisions('{base_revision_id}', '{target_revision_id}').\n"
            f"2. Call run_fba('{base_revision_id}', method='pfba') and run_fba('{target_revision_id}', method='pfba'), then compare with compare_flux_runs.\n"
            f"3. Call run_fva on both revisions with fraction_of_optimum={fraction_of_optimum}.\n"
            "4. Optionally call run_flux_sampling(seed=42) on both revisions to compare flux distributions.\n"
            f"5. Call verify_replay('{target_revision_id}')."
        )
