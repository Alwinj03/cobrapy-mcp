"""Registers all 20 grouped cobra-mcp tools on MCPServer with annotations and 32 KiB budgeting."""

from __future__ import annotations

from typing import Any, Literal, Optional

from mcp import types
from mcp.server.mcpserver import Context, MCPServer
from pydantic import ValidationError

from cobra_mcp.errors import CobraMCPError, ErrorCode
from cobra_mcp.services.app_state import AppState
from cobra_mcp.transport.budget import build_budgeted_error, build_budgeted_result


def _ann(
    *,
    read_only: bool = False,
    destructive: bool = False,
    idempotent: bool = True,
    open_world: bool = False,
) -> types.ToolAnnotations:
    return types.ToolAnnotations(
        read_only_hint=read_only,
        destructive_hint=destructive,
        idempotent_hint=idempotent,
        open_world_hint=open_world,
    )


async def _sync_roots(ctx: Optional[Context], state: AppState) -> None:
    """Sync MCP client roots into WorkspacePolicy when the client advertises roots capability."""
    if ctx is None:
        return
    try:
        caps = getattr(ctx, "client_capabilities", None)
        if caps is not None and getattr(caps, "roots", None) is not None:
            res = await ctx.session.list_roots()
            uris = [str(r.uri) for r in getattr(res, "roots", [])]
            if uris:
                state.workspace.update_mcp_roots(uris)
    except Exception:
        pass


def _make_progress_cb(ctx: Optional[Context]):
    if ctx is None:
        return None

    async def _cb(progress: float, total: float, message: str) -> None:
        try:
            await ctx.report_progress(progress=progress, total=total, message=message)
        except Exception:
            pass

    return _cb


def register_tools(server: MCPServer, state: AppState) -> None:
    """Register all 20 grouped cobra-mcp tools (0 gap-filling tools in v1)."""
    cap = state.config.max_response_bytes

    async def _run_guarded(coro_or_fn, *args, **kwargs) -> types.CallToolResult:
        try:
            out = coro_or_fn(*args, **kwargs)
            if hasattr(out, "__await__"):
                out = await out
            return build_budgeted_result(out, max_bytes=cap)
        except CobraMCPError as exc:
            return build_budgeted_error(exc, max_bytes=cap)
        except ValidationError as exc:
            return build_budgeted_error(
                CobraMCPError(ErrorCode.VALIDATION_SCHEMA_ERROR, f"Input validation failed: {exc}"),
                max_bytes=cap,
            )
        except Exception as exc:
            return build_budgeted_error(
                CobraMCPError(ErrorCode.SOLVER_ERROR, f"Unexpected tool failure: {exc}"),
                max_bytes=cap,
            )

    # ---------------- Group 1: Model Lifecycle & I/O ----------------

    @server.tool(
        name="load_bundled_model",
        description="Load an offline bundled COBRApy model (textbook, salmonella, iJO1366) through the 5-stage secured XML pipeline.",
        annotations=_ann(read_only=False, destructive=False, idempotent=True, open_world=False),
    )
    async def load_bundled_model(
        model_name: Literal["textbook", "salmonella", "iJO1366"] = "textbook",
        solver: Literal["glpk", "highs", "gurobi", "cplex", "scipy"] = "glpk",
    ) -> types.CallToolResult:
        return await _run_guarded(state.load_bundled, model_name, solver=solver)

    @server.tool(
        name="load_model_from_file",
        description="Load an SBML (.xml/.xml.gz) or COBRA JSON (.json) model from a validated path inside the active workspace root.",
        annotations=_ann(read_only=False, destructive=False, idempotent=True, open_world=False),
    )
    async def load_model_from_file(
        path: str,
        format: Literal["auto", "sbml", "json"] = "auto",
        solver: Literal["glpk", "highs", "gurobi", "cplex", "scipy"] = "glpk",
        ctx: Optional[Context] = None,
    ) -> types.CallToolResult:
        await _sync_roots(ctx, state)
        return await _run_guarded(state.load_from_file, path, fmt=format, solver=solver)

    @server.tool(
        name="load_model_from_string",
        description="Load an inline SBML XML or COBRA JSON string with identical size, 5-stage XML security, and 20k entity caps (no workspace root required).",
        annotations=_ann(read_only=False, destructive=False, idempotent=True, open_world=False),
    )
    async def load_model_from_string(
        content: str,
        format: Literal["sbml", "json"] = "sbml",
        label: str = "inline_model",
        solver: Literal["glpk", "highs", "gurobi", "cplex", "scipy"] = "glpk",
    ) -> types.CallToolResult:
        return await _run_guarded(state.load_from_string, content, fmt=format, label=label, solver=solver)

    @server.tool(
        name="load_model_from_bigg",
        description="Opt-in HTTPS fetch of a public GEM from https://bigg.ucsd.edu (disabled by default unless COBRA_MCP_ALLOW_NETWORK=1).",
        annotations=_ann(read_only=False, destructive=False, idempotent=True, open_world=True),
    )
    async def load_model_from_bigg(
        bigg_id: str,
        format: Literal["xml_gz", "xml", "json"] = "xml_gz",
        solver: Literal["glpk", "highs", "gurobi", "cplex", "scipy"] = "glpk",
    ) -> types.CallToolResult:
        return await _run_guarded(state.load_from_bigg, bigg_id, fmt=format, solver=solver)

    @server.tool(
        name="manage_revisions",
        description="List active immutable revisions, inspect ancestor lineage, release a revision, or clear all revisions.",
        annotations=_ann(read_only=False, destructive=True, idempotent=True, open_world=False),
    )
    async def manage_revisions(
        action: Literal["list", "release", "lineage", "clear_all"],
        revision_id: Optional[str] = None,
    ) -> types.CallToolResult:
        return await _run_guarded(state.manage_revisions, action, revision_id=revision_id)

    # ---------------- Group 2: Inspection & Query ----------------

    @server.tool(
        name="get_model_summary",
        description="Return compact metadata, counts, objective, compartments, active medium count, and available solvers for revision_id.",
        annotations=_ann(read_only=True, destructive=False, idempotent=True, open_world=False),
    )
    async def get_model_summary(revision_id: str) -> types.CallToolResult:
        return await _run_guarded(state.get_model_summary, revision_id)

    @server.tool(
        name="query_model_entities",
        description="Search and paginate reactions, metabolites, or genes in revision_id by substring, compartment, or subsystem.",
        annotations=_ann(read_only=True, destructive=False, idempotent=True, open_world=False),
    )
    async def query_model_entities(
        revision_id: str,
        entity_type: Literal["reaction", "metabolite", "gene"],
        query: str = "",
        compartment: Optional[str] = None,
        subsystem: Optional[str] = None,
        offset: int = 0,
        limit: int = 25,
    ) -> types.CallToolResult:
        return await _run_guarded(
            state.query_model_entities,
            revision_id,
            entity_type=entity_type,
            query=query,
            compartment=compartment,
            subsystem=subsystem,
            offset=max(0, offset),
            limit=max(1, min(limit, 100)),
        )

    @server.tool(
        name="diff_revisions",
        description="Compute deterministic structural diff (bounds, stoichiometry, GPRs, objective, genes) between two revisions.",
        annotations=_ann(read_only=True, destructive=False, idempotent=True, open_world=False),
    )
    async def diff_revisions(
        base_revision_id: str,
        target_revision_id: str,
        top_n: int = 25,
    ) -> types.CallToolResult:
        return await _run_guarded(
            state.diff_revisions,
            base_revision_id,
            target_revision_id,
            top_n=max(0, min(top_n, 50)),
        )

    # ---------------- Group 3: Transactional Batch Edit ----------------

    @server.tool(
        name="edit_model",
        description="Atomically apply a validated batch of edits (bounds, objective, medium, gene/reaction knockouts, add/remove reactions via formula or stoichiometry) onto a forked child revision and return a complete diff.",
        annotations=_ann(read_only=False, destructive=False, idempotent=True, open_world=False),
    )
    async def edit_model(
        revision_id: str,
        bounds: Optional[list[dict[str, Any]]] = None,
        objective: Optional[dict[str, Any]] = None,
        medium: Optional[dict[str, Any]] = None,
        knockout_genes: Optional[list[str]] = None,
        knockout_reactions: Optional[list[str]] = None,
        add_reactions: Optional[list[dict[str, Any]]] = None,
        remove_reactions: Optional[list[str]] = None,
        comment: str = "",
    ) -> types.CallToolResult:
        return await _run_guarded(
            state.edit_model,
            revision_id,
            bounds=bounds,
            objective=objective,
            medium=medium,
            knockout_genes=knockout_genes,
            knockout_reactions=knockout_reactions,
            add_reactions=add_reactions,
            remove_reactions=remove_reactions,
            comment=comment,
        )

    # ---------------- Group 4: Core Optimization & Flux Analysis ----------------

    @server.tool(
        name="run_fba",
        description="Run FBA or pFBA on revision_id (glpk default). Rejects non-optimal solver statuses; returns summary + top-N fluxes + run://{run_id}/fluxes.",
        annotations=_ann(read_only=True, destructive=False, idempotent=True, open_world=False),
    )
    async def run_fba(
        revision_id: str,
        method: Literal["fba", "pfba"] = "fba",
        fraction_of_optimum: float = 1.0,
        solver: Literal["glpk", "highs", "gurobi", "cplex", "scipy"] = "glpk",
        timeout_s: float = 30.0,
        top_n: int = 20,
    ) -> types.CallToolResult:
        return await _run_guarded(
            state.run_fba,
            revision_id,
            method=method,
            fraction_of_optimum=fraction_of_optimum,
            solver=solver,
            timeout_s=timeout_s,
            top_n=max(0, min(top_n, 50)),
        )

    @server.tool(
        name="run_fva",
        description="Run Flux Variability Analysis with optional loopless ('fastSNP' | 'cycleFreeFlux'), MCP progress notifications, and cancellation.",
        annotations=_ann(read_only=True, destructive=False, idempotent=True, open_world=False),
    )
    async def run_fva(
        revision_id: str,
        reaction_ids: Optional[list[str]] = None,
        fraction_of_optimum: float = 1.0,
        loopless: Optional[Literal["fastSNP", "cycleFreeFlux"]] = None,
        pfba_factor: Optional[float] = None,
        solver: Literal["glpk", "highs", "gurobi", "cplex"] = "glpk",
        timeout_s: int = 300,
        top_n: int = 20,
        ctx: Optional[Context] = None,
    ) -> types.CallToolResult:
        return await _run_guarded(
            state.run_fva,
            revision_id,
            reaction_ids=reaction_ids,
            fraction_of_optimum=fraction_of_optimum,
            loopless=loopless,
            pfba_factor=pfba_factor,
            solver=solver,
            timeout_s=timeout_s,
            top_n=max(0, min(top_n, 50)),
            progress_cb=_make_progress_cb(ctx),
        )

    @server.tool(
        name="run_production_envelope",
        description="Compute 1D or 2D production envelope trade-offs on revision_id.",
        annotations=_ann(read_only=True, destructive=False, idempotent=True, open_world=False),
    )
    async def run_production_envelope(
        revision_id: str,
        reactions: list[str],
        objective: Optional[str] = None,
        carbon_sources: Optional[list[str]] = None,
        points: int = 20,
        solver: Literal["glpk", "highs", "gurobi", "cplex"] = "glpk",
        timeout_s: int = 120,
        top_n: int = 20,
    ) -> types.CallToolResult:
        return await _run_guarded(
            state.run_production_envelope,
            revision_id,
            reactions=reactions,
            objective=objective,
            carbon_sources=carbon_sources,
            points=max(2, min(points, 50)),
            solver=solver,
            timeout_s=timeout_s,
            top_n=max(0, min(top_n, 50)),
        )

    @server.tool(
        name="run_flux_sampling",
        description="Sample the feasible flux space (optgp/achr) with explicit RNG seed, progress notifications, cancellation, and SVD instability handling.",
        annotations=_ann(read_only=True, destructive=False, idempotent=True, open_world=False),
    )
    async def run_flux_sampling(
        revision_id: str,
        n_samples: int = 200,
        method: Literal["optgp", "achr"] = "optgp",
        thinning: int = 100,
        seed: int = 42,
        reaction_ids: Optional[list[str]] = None,
        solver: Literal["glpk", "highs", "gurobi", "cplex", "scipy"] = "glpk",
        timeout_s: float = 300.0,
        top_n: int = 20,
        ctx: Optional[Context] = None,
    ) -> types.CallToolResult:
        return await _run_guarded(
            state.run_flux_sampling,
            revision_id,
            n_samples=max(10, min(n_samples, 10000)),
            method=method,
            thinning=max(1, min(thinning, 1000)),
            seed=seed,
            reaction_ids=reaction_ids,
            solver=solver,
            timeout_s=timeout_s,
            top_n=max(0, min(top_n, 50)),
            progress_cb=_make_progress_cb(ctx),
        )

    # ---------------- Group 5: Perturbation & Screening ----------------

    @server.tool(
        name="run_moma_or_room",
        description="Run linear MOMA (glpk), quadratic MOMA (requires cobra-mcp[qp] = osqp+highspy), or ROOM relative to a reference run or revision.",
        annotations=_ann(read_only=True, destructive=False, idempotent=True, open_world=False),
    )
    async def run_moma_or_room(
        revision_id: str,
        reference_revision_id: Optional[str] = None,
        reference_run_id: Optional[str] = None,
        method: Literal["moma", "room"] = "moma",
        linear: bool = True,
        delta: float = 0.03,
        epsilon: float = 0.001,
        solver: Literal["glpk", "highs", "gurobi", "cplex"] = "glpk",
        timeout_s: int = 60,
        top_n: int = 20,
    ) -> types.CallToolResult:
        return await _run_guarded(
            state.run_moma_or_room,
            revision_id,
            reference_revision_id=reference_revision_id,
            reference_run_id=reference_run_id,
            method=method,
            linear=linear,
            delta=delta,
            epsilon=epsilon,
            solver=solver,
            timeout_s=timeout_s,
            top_n=max(0, min(top_n, 50)),
        )

    @server.tool(
        name="run_deletion_screen",
        description="Run single or double gene/reaction deletion screens preserving raw solver_status per target (never classifying timeouts/errors as lethal).",
        annotations=_ann(read_only=True, destructive=False, idempotent=True, open_world=False),
    )
    async def run_deletion_screen(
        revision_id: str,
        target_type: Literal["gene", "reaction"],
        order: Literal[1, 2] = 1,
        target_ids: Optional[list[str]] = None,
        method: Literal["fba", "linear_moma", "moma", "room"] = "fba",
        growth_threshold: float = 1e-6,
        impaired_ratio: float = 0.95,
        treat_infeasible_as_lethal: bool = True,
        solver: Literal["glpk", "highs", "gurobi", "cplex"] = "glpk",
        timeout_s: int = 120,
        top_n: int = 20,
        ctx: Optional[Context] = None,
    ) -> types.CallToolResult:
        return await _run_guarded(
            state.run_deletion_screen,
            revision_id,
            target_type=target_type,
            order=order,
            target_ids=target_ids,
            method=method,
            growth_threshold=growth_threshold,
            impaired_ratio=impaired_ratio,
            treat_infeasible_as_lethal=treat_infeasible_as_lethal,
            solver=solver,
            timeout_s=timeout_s,
            top_n=max(0, min(top_n, 50)),
            progress_cb=_make_progress_cb(ctx),
        )

    # ---------------- Group 6: QC, Comparison, & Counterfactual Diagnostics ----------------

    @server.tool(
        name="run_model_qc",
        description="Run model QC: mass/charge balance (excluding pseudo-reactions), blocked reactions, dead-end metabolites, and unbounded flux without objective.",
        annotations=_ann(read_only=True, destructive=False, idempotent=True, open_world=False),
    )
    async def run_model_qc(
        revision_id: str,
        check_mass_charge_balance: bool = True,
        check_blocked_reactions: bool = True,
        check_dead_end_metabolites: bool = True,
        check_unbounded_without_objective: bool = True,
        zero_cutoff: float = 1e-7,
        solver: Literal["glpk", "highs", "gurobi", "cplex", "scipy"] = "glpk",
        timeout_s: float = 120.0,
        top_n: int = 20,
    ) -> types.CallToolResult:
        return await _run_guarded(
            state.run_model_qc,
            revision_id,
            check_mass_charge_balance=check_mass_charge_balance,
            check_blocked_reactions=check_blocked_reactions,
            check_dead_end_metabolites=check_dead_end_metabolites,
            check_unbounded_without_objective=check_unbounded_without_objective,
            zero_cutoff=zero_cutoff,
            solver=solver,
            timeout_s=timeout_s,
            top_n=max(0, min(top_n, 50)),
        )

    @server.tool(
        name="compare_flux_runs",
        description="Compare two optimal flux-solution runs (run_fba / run_moma_or_room), returning objective delta, L1/L2 distance, cosine similarity, and top flux deltas.",
        annotations=_ann(read_only=True, destructive=False, idempotent=True, open_world=False),
    )
    async def compare_flux_runs(
        base_run_id: str,
        target_run_id: str,
        min_abs_delta: float = 1e-6,
        top_n: int = 25,
    ) -> types.CallToolResult:
        return await _run_guarded(
            state.compare_flux_runs,
            base_run_id,
            target_run_id,
            min_abs_delta=min_abs_delta,
            top_n=max(0, min(top_n, 50)),
        )

    @server.tool(
        name="diagnose_and_verify_fixes",
        description="Diagnose infeasible, unbounded, or zero-growth revisions by applying candidate fixes in forked revisions and re-solving to verify restoration.",
        annotations=_ann(read_only=False, destructive=False, idempotent=True, open_world=False),
    )
    async def diagnose_and_verify_fixes(
        revision_id: str,
        diagnosis_mode: Literal["auto", "infeasible", "unbounded", "zero_growth"] = "auto",
        min_restored_objective: float = 1e-6,
        max_candidates: int = 10,
        commit_top_fix: bool = False,
        solver: Literal["glpk", "highs", "gurobi", "cplex"] = "glpk",
        timeout_s: int = 120,
    ) -> types.CallToolResult:
        return await _run_guarded(
            state.diagnose_and_verify_fixes,
            revision_id,
            diagnosis_mode=diagnosis_mode,
            min_restored_objective=min_restored_objective,
            max_candidates=max(1, min(max_candidates, 15)),
            commit_top_fix=commit_top_fix,
            solver=solver,
            timeout_s=timeout_s,
        )

    # ---------------- Group 7: Provenance & Export ----------------

    @server.tool(
        name="verify_replay",
        description="Execute the generated standalone COBRApy replay script in an isolated subprocess and verify Tier A structural & run invariants.",
        annotations=_ann(read_only=True, destructive=False, idempotent=True, open_world=False),
    )
    async def verify_replay(
        revision_id: str,
        run_id: Optional[str] = None,
        abs_tol: float = 1e-6,
        rel_tol: float = 1e-5,
        timeout_s: int = 60,
    ) -> types.CallToolResult:
        return await _run_guarded(
            state.verify_replay,
            revision_id,
            run_id=run_id,
            abs_tol=abs_tol,
            rel_tol=rel_tol,
            timeout_s=max(1, min(timeout_s, 300)),
        )

    @server.tool(
        name="export_model_or_script",
        description="Export a revision (SBML, gzipped SBML, COBRA JSON) or verified runnable replay script (.py) inside the active workspace root.",
        annotations=_ann(read_only=False, destructive=False, idempotent=True, open_world=False),
    )
    async def export_model_or_script(
        revision_id: str,
        path: str,
        artifact_type: Literal["sbml", "sbml_gz", "json", "replay_py"],
        run_id: Optional[str] = None,
        overwrite: bool = False,
        ctx: Optional[Context] = None,
    ) -> types.CallToolResult:
        await _sync_roots(ctx, state)
        return await _run_guarded(
            state.export_artifact,
            revision_id,
            path=path,
            artifact_type=artifact_type,
            run_id=run_id,
            overwrite=overwrite,
        )
