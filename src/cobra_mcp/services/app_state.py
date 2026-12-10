"""Transport-agnostic AppState wiring stores, hybrid executor, security, and provenance."""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from cobra_mcp.config import RuntimeConfig
from cobra_mcp.errors import CobraMCPError, ErrorCode
from cobra_mcp.executor.router import HybridExecutor
from cobra_mcp.executor.worker_pool import AsyncProgressCallback
from cobra_mcp.provenance.replay_verifier import verify_revision_or_run_replay
from cobra_mcp.provenance.script_gen import generate_revision_script, generate_run_script
from cobra_mcp.security.path_guard import resolve_in_workspace
from cobra_mcp.security.workspace import WorkspacePolicy
from cobra_mcp.store.disk_store import DiskStore
from cobra_mcp.store.revision_store import RevisionEntry, RevisionStore
from cobra_mcp.store.run_store import RunStore


def _lib_versions() -> tuple[str, str]:
    import cobra
    import optlang

    return cobra.__version__, optlang.__version__


class AppState:
    """Central runtime state for a cobra-mcp server instance."""

    def __init__(self, config: Optional[RuntimeConfig] = None) -> None:
        self.config = config or RuntimeConfig.from_env()
        self.workspace = WorkspacePolicy(explicit_root=self.config.workspace_root)
        self.disk_store = (
            DiskStore(self.config.store_dir, max_disk_bytes=self.config.max_disk_bytes)
            if self.config.store_dir is not None
            else None
        )
        self.revisions = RevisionStore(
            max_revisions=self.config.max_total_revisions,
            max_total_entities=self.config.max_total_entities,
            disk_store=self.disk_store,
        )
        self.runs = RunStore(
            max_runs=self.config.max_runs,
            max_bytes=self.config.max_run_bytes,
            ttl_seconds=self.config.run_ttl_seconds,
            disk_store=self.disk_store,
        )
        self.executor = HybridExecutor(self.config, self.revisions)

    def shutdown(self) -> None:
        self.executor.shutdown()

    async def shutdown_async(self) -> None:
        await self.executor.shutdown_async()

    async def prewarm(self) -> None:
        if self.config.prewarm_workers > 0:
            await self.executor.prewarm(self.config.prewarm_workers)

    # ---- Lifecycle & I/O ----

    async def load_bundled(self, model_name: str, *, solver: str = "glpk") -> dict[str, Any]:
        from cobra_mcp.adapter.solver_policy import configure_solver
        from cobra_mcp.io.sbml_secured import load_bundled_sbml_model

        model, validated = await asyncio.to_thread(
            load_bundled_sbml_model,
            model_name,
            max_compressed_bytes=self.config.max_compressed_bytes,
            max_decompressed_bytes=self.config.max_decompressed_bytes,
            max_entities=self.config.max_model_entities,
        )
        configure_solver(model, solver)
        entry = self.revisions.register(model, source=f"bundled:{model_name}", label=model_name)
        return self._load_receipt(entry, extra={"detected_encoding": validated.detected_encoding})

    async def load_from_file(self, path: str, *, fmt: str = "auto", solver: str = "glpk") -> dict[str, Any]:
        from cobra_mcp.adapter.solver_policy import configure_solver
        from cobra_mcp.io.json_loader import load_json_model_file
        from cobra_mcp.io.sbml_secured import load_sbml_model_file

        roots = self.workspace.require_roots()
        resolved = resolve_in_workspace(path, roots, must_exist=True)
        inferred = fmt
        if inferred == "auto":
            lower = resolved.name.lower()
            inferred = "json" if lower.endswith(".json") else "sbml"
        if inferred == "json":
            model = await asyncio.to_thread(
                load_json_model_file,
                resolved,
                max_bytes=self.config.max_decompressed_bytes,
                max_entities=self.config.max_model_entities,
            )
            enc = "utf-8"
        else:
            model, validated = await asyncio.to_thread(
                load_sbml_model_file,
                resolved,
                max_compressed_bytes=self.config.max_compressed_bytes,
                max_decompressed_bytes=self.config.max_decompressed_bytes,
                max_entities=self.config.max_model_entities,
            )
            enc = validated.detected_encoding
        configure_solver(model, solver)
        entry = self.revisions.register(model, source=f"file:{resolved.name}", label=resolved.stem)
        return self._load_receipt(entry, extra={"detected_encoding": enc})

    async def load_from_string(
        self,
        content: str,
        *,
        fmt: str = "sbml",
        label: str = "inline_model",
        solver: str = "glpk",
    ) -> dict[str, Any]:
        from cobra_mcp.adapter.solver_policy import configure_solver
        from cobra_mcp.io.json_loader import load_json_model_string
        from cobra_mcp.io.sbml_secured import load_sbml_model_string

        if fmt == "json":
            model = await asyncio.to_thread(
                load_json_model_string,
                content,
                max_bytes=self.config.max_decompressed_bytes,
                max_entities=self.config.max_model_entities,
            )
        elif fmt == "sbml":
            model, _ = await asyncio.to_thread(
                load_sbml_model_string,
                content,
                max_decompressed_bytes=self.config.max_decompressed_bytes,
                max_entities=self.config.max_model_entities,
            )
        else:
            raise CobraMCPError(ErrorCode.VALIDATION_SCHEMA_ERROR, f"Unsupported format {fmt!r}.")
        configure_solver(model, solver)
        entry = self.revisions.register(model, source=f"inline:{fmt}", label=label)
        return self._load_receipt(entry, extra={"format": fmt})

    async def load_from_bigg(self, bigg_id: str, *, fmt: str = "xml_gz", solver: str = "glpk") -> dict[str, Any]:
        from cobra_mcp.adapter.solver_policy import configure_solver
        from cobra_mcp.io.bigg_client import fetch_bigg_model_bytes
        from cobra_mcp.io.json_loader import load_json_model_bytes
        from cobra_mcp.io.sbml_secured import load_sbml_model_bytes

        raw = await asyncio.to_thread(
            fetch_bigg_model_bytes,
            bigg_id,
            fmt=fmt,
            allow_network=self.config.allow_network,
            base_url=self.config.bigg_base_url,
            max_bytes=self.config.max_compressed_bytes,
        )
        if fmt == "json":
            model = await asyncio.to_thread(
                load_json_model_bytes,
                raw,
                max_bytes=self.config.max_decompressed_bytes,
                max_entities=self.config.max_model_entities,
            )
        else:
            model, _ = await asyncio.to_thread(
                load_sbml_model_bytes,
                raw,
                max_compressed_bytes=self.config.max_compressed_bytes,
                max_decompressed_bytes=self.config.max_decompressed_bytes,
                max_entities=self.config.max_model_entities,
            )
        configure_solver(model, solver)
        entry = self.revisions.register(model, source=f"bigg:{bigg_id}", label=bigg_id)
        return self._load_receipt(entry, extra={"bigg_id": bigg_id})

    def _load_receipt(self, entry: RevisionEntry, *, extra: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        out: dict[str, Any] = {
            "revision_id": entry.revision_id,
            "sha256": entry.sha256,
            "model_id": entry.model.id or "",
            "reactions_count": len(entry.model.reactions),
            "metabolites_count": len(entry.model.metabolites),
            "genes_count": len(entry.model.genes),
            "truncated": False,
            "total_count": entry.entity_count,
            "resource_uri": f"model://{entry.revision_id}/summary",
        }
        if extra:
            out.update(extra)
        return out

    def manage_revisions(self, action: str, *, revision_id: Optional[str] = None) -> dict[str, Any]:
        if action == "list":
            items = [
                {
                    "revision_id": e.revision_id,
                    "parent_revision_id": e.parent_revision_id,
                    "model_id": e.model.id or "",
                    "source": e.source,
                    "reactions_count": len(e.model.reactions),
                    "metabolites_count": len(e.model.metabolites),
                }
                for e in self.revisions.list_entries()
            ]
            return {"action": "list", "revisions": items, "truncated": False, "total_count": len(items)}
        if action == "release":
            if not revision_id:
                raise CobraMCPError(ErrorCode.VALIDATION_SCHEMA_ERROR, "revision_id is required for action='release'.")
            ok = self.revisions.release(revision_id)
            if not ok:
                raise CobraMCPError(ErrorCode.MODEL_REVISION_NOT_FOUND, f"Revision {revision_id!r} not found.")
            return {"action": "release", "released_revision_id": revision_id, "truncated": False, "total_count": 1}
        if action == "lineage":
            if not revision_id:
                raise CobraMCPError(ErrorCode.VALIDATION_SCHEMA_ERROR, "revision_id is required for action='lineage'.")
            chain = self.revisions.get_lineage(revision_id)
            if not chain:
                raise CobraMCPError(ErrorCode.MODEL_REVISION_NOT_FOUND, f"Revision {revision_id!r} not found.")
            ids = [e.revision_id for e in chain]
            return {"action": "lineage", "lineage": ids, "truncated": False, "total_count": len(ids)}
        if action == "clear_all":
            n = self.revisions.clear()
            return {"action": "clear_all", "cleared_count": n, "truncated": False, "total_count": n}
        raise CobraMCPError(ErrorCode.VALIDATION_SCHEMA_ERROR, f"Unknown manage_revisions action: {action!r}")

    # ---- Inspection & Query ----

    def get_model_summary(self, revision_id: str) -> dict[str, Any]:
        from cobra.util.solver import linear_reaction_coefficients

        from cobra_mcp.adapter.solver_policy import available_solvers

        e = self.revisions.get(revision_id)
        m = e.model
        obj_coeffs = {r.id: float(c) for r, c in linear_reaction_coefficients(m).items() if abs(c) > 0}
        return {
            "revision_id": e.revision_id,
            "parent_revision_id": e.parent_revision_id,
            "sha256": e.sha256,
            "model_id": m.id or "",
            "source": e.source,
            "reactions_count": len(m.reactions),
            "metabolites_count": len(m.metabolites),
            "genes_count": len(m.genes),
            "compartments": sorted(m.compartments.keys()),
            "objective_coefficients": obj_coeffs,
            "objective_direction": str(m.objective_direction or "max"),
            "active_medium_count": len(m.medium),
            "available_solvers": available_solvers(),
            "truncated": False,
            "total_count": e.entity_count,
            "resource_uri": f"model://{e.revision_id}/summary",
        }

    def query_model_entities(
        self,
        revision_id: str,
        *,
        entity_type: str,
        query: str = "",
        compartment: Optional[str] = None,
        subsystem: Optional[str] = None,
        offset: int = 0,
        limit: int = 25,
    ) -> dict[str, Any]:
        e = self.revisions.get(revision_id)
        m = e.model
        q = query.strip().lower()
        items: list[dict[str, Any]] = []

        if entity_type == "reaction":
            for r in m.reactions:
                if subsystem and (r.subsystem or "").lower() != subsystem.lower():
                    continue
                if q and q not in r.id.lower() and q not in (r.name or "").lower() and q not in (r.gene_reaction_rule or "").lower():
                    continue
                items.append(
                    {
                        "id": r.id,
                        "name": r.name or "",
                        "reaction": r.reaction,
                        "lower_bound": float(r.lower_bound),
                        "upper_bound": float(r.upper_bound),
                        "gpr": r.gene_reaction_rule or "",
                        "subsystem": r.subsystem or "",
                    }
                )
        elif entity_type == "metabolite":
            for met in m.metabolites:
                if compartment and (met.compartment or "").lower() != compartment.lower():
                    continue
                if q and q not in met.id.lower() and q not in (met.name or "").lower() and q not in (met.formula or "").lower():
                    continue
                items.append(
                    {
                        "id": met.id,
                        "name": met.name or "",
                        "compartment": met.compartment or "",
                        "formula": met.formula or "",
                        "charge": met.charge,
                        "reaction_count": len(met.reactions),
                    }
                )
        elif entity_type == "gene":
            for g in m.genes:
                if q and q not in g.id.lower() and q not in (g.name or "").lower():
                    continue
                items.append(
                    {
                        "id": g.id,
                        "name": g.name or "",
                        "functional": bool(g.functional),
                        "reaction_ids": sorted(r.id for r in g.reactions),
                    }
                )
        else:
            raise CobraMCPError(ErrorCode.VALIDATION_SCHEMA_ERROR, f"Invalid entity_type {entity_type!r}.")

        total = len(items)
        sliced = items[offset : offset + limit]
        return {
            "revision_id": revision_id,
            "entity_type": entity_type,
            "items": sliced,
            "offset": offset,
            "limit": limit,
            "truncated": (offset + len(sliced)) < total,
            "total_count": total,
            "resource_uri": f"model://{revision_id}/{entity_type}s?offset={offset}&limit={limit}",
        }

    def diff_revisions(self, base_revision_id: str, target_revision_id: str, *, top_n: int = 25) -> dict[str, Any]:
        from cobra_mcp.adapter.model_snapshot import diff_canonical_models

        b = self.revisions.get(base_revision_id)
        t = self.revisions.get(target_revision_id)
        changes = diff_canonical_models(b.canonical_dict, t.canonical_dict)
        preview = changes[:top_n]
        return {
            "base_revision_id": base_revision_id,
            "target_revision_id": target_revision_id,
            "changes_preview": preview,
            "truncated": len(preview) < len(changes),
            "total_count": len(changes),
            "resource_uri": f"model://{base_revision_id}/diff/{target_revision_id}",
        }

    # ---- Transactional Batch Edit ----

    def edit_model(
        self,
        revision_id: str,
        *,
        bounds: list[dict[str, Any]] | None = None,
        objective: dict[str, Any] | None = None,
        medium: dict[str, Any] | None = None,
        knockout_genes: list[str] | None = None,
        knockout_reactions: list[str] | None = None,
        add_reactions: list[dict[str, Any]] | None = None,
        remove_reactions: list[str] | None = None,
        comment: str = "",
    ) -> dict[str, Any]:
        from cobra_mcp.adapter.ops import apply_batch_edits

        parent = self.revisions.get(revision_id)
        if not any([bounds, objective, medium, knockout_genes, knockout_reactions, add_reactions, remove_reactions]):
            raise CobraMCPError(
                ErrorCode.VALIDATION_SCHEMA_ERROR,
                "edit_model requires at least one edit field (bounds, objective, medium, knockout_genes, knockout_reactions, add_reactions, remove_reactions).",
            )
        new_model, diff = apply_batch_edits(
            parent.model,
            bounds=bounds,
            objective=objective,
            medium=medium,
            knockout_genes=knockout_genes,
            knockout_reactions=knockout_reactions,
            add_reactions=add_reactions,
            remove_reactions=remove_reactions,
            max_entities=self.config.max_model_entities,
        )
        op_record = {
            "bounds": bounds or [],
            "objective": objective,
            "medium": medium,
            "knockout_genes": knockout_genes or [],
            "knockout_reactions": knockout_reactions or [],
            "add_reactions": add_reactions or [],
            "remove_reactions": remove_reactions or [],
            "comment": comment,
        }
        child = self.revisions.register(
            new_model,
            parent_revision_id=parent.revision_id,
            source=f"edit:{parent.revision_id}",
            label=comment or f"edit_of_{parent.label}",
            op_record=op_record,
        )
        total_diff = (
            len(diff["bounds_changed"])
            + len(diff["medium_changed"])
            + len(diff["genes_knocked_out"])
            + len(diff["reactions_disabled_by_ko"])
            + len(diff["reactions_added"])
            + len(diff["reactions_removed"])
            + (1 if diff["objective_changed"] else 0)
        )
        return {
            "revision_id": child.revision_id,
            "parent_revision_id": parent.revision_id,
            "sha256": child.sha256,
            "reactions_count": len(child.model.reactions),
            "metabolites_count": len(child.model.metabolites),
            "genes_count": len(child.model.genes),
            "objective_expression": str(child.model.objective.expression),
            "objective_direction": str(child.model.objective_direction or "max"),
            "diff": diff,
            "truncated": False,
            "total_count": total_diff,
            "resource_uri": f"model://{parent.revision_id}/diff/{child.revision_id}",
            "replay_script_uri": f"script://{child.revision_id}/replay.py",
        }

    # ---- Analysis, QC, Comparison, & Counterfactual Diagnostics ----

    async def run_fba(
        self,
        revision_id: str,
        *,
        method: str = "fba",
        fraction_of_optimum: float = 1.0,
        solver: str = "glpk",
        timeout_s: float = 30.0,
        top_n: int = 20,
    ) -> dict[str, Any]:
        e = self.revisions.get(revision_id)
        res = await self.executor.execute(
            e,
            op="run_fba",
            params={"method": method, "fraction_of_optimum": fraction_of_optimum, "solver": solver},
            timeout_s=timeout_s,
        )
        fluxes = res["fluxes"]
        ranked = sorted(fluxes.items(), key=lambda kv: abs(kv[1]), reverse=True)
        nonzero = [(rid, val) for rid, val in ranked if abs(val) > 1e-9]
        top_fluxes = [{"reaction_id": rid, "flux": val} for rid, val in nonzero[:top_n]]
        run = self.runs.create(
            run_type="run_fba",
            revision_id=revision_id,
            solver=res["solver"],
            parameters={"method": method, "fraction_of_optimum": fraction_of_optimum},
            summary={"status": "optimal", "objective_value": res["objective_value"], "total_flux": res["total_flux"], "elapsed_s": res["elapsed_s"]},
            artifacts={"fluxes": fluxes},
            cobra_version=_lib_versions()[0],
            optlang_version=_lib_versions()[1],
        )
        return {
            "revision_id": revision_id,
            "run_id": run.run_id,
            "method": method,
            "solver": res["solver"],
            "status": "optimal",
            "objective_value": res["objective_value"],
            "total_flux": res["total_flux"],
            "elapsed_s": res["elapsed_s"],
            "top_fluxes": top_fluxes,
            "truncated": len(top_fluxes) < len(nonzero),
            "total_count": len(nonzero),
            "resource_uri": f"run://{run.run_id}/fluxes",
        }

    async def run_fva(
        self,
        revision_id: str,
        *,
        reaction_ids: Optional[list[str]] = None,
        fraction_of_optimum: float = 1.0,
        loopless: Optional[str] = None,
        pfba_factor: Optional[float] = None,
        solver: str = "glpk",
        timeout_s: float = 300.0,
        top_n: int = 20,
        progress_cb: AsyncProgressCallback = None,
    ) -> dict[str, Any]:
        e = self.revisions.get(revision_id)
        res = await self.executor.execute(
            e,
            op="run_fva",
            params={
                "reaction_ids": reaction_ids,
                "fraction_of_optimum": fraction_of_optimum,
                "loopless": loopless,
                "pfba_factor": pfba_factor,
                "solver": solver,
            },
            timeout_s=timeout_s,
            progress_cb=progress_cb,
        )
        rows = sorted(res["rows"], key=lambda r: r["span"], reverse=True)
        top_flex = rows[:top_n]
        run = self.runs.create(
            run_type="run_fva",
            revision_id=revision_id,
            solver=res["solver"],
            parameters={"reaction_ids": reaction_ids, "fraction_of_optimum": fraction_of_optimum, "loopless": loopless, "pfba_factor": pfba_factor},
            summary={"blocked_count": res["blocked_count"], "fixed_count": res["fixed_count"], "flexible_count": res["flexible_count"], "elapsed_s": res["elapsed_s"]},
            artifacts={"table": rows},
            cobra_version=_lib_versions()[0],
            optlang_version=_lib_versions()[1],
        )
        return {
            "revision_id": revision_id,
            "run_id": run.run_id,
            "solver": res["solver"],
            "elapsed_s": res["elapsed_s"],
            "blocked_count": res["blocked_count"],
            "fixed_count": res["fixed_count"],
            "flexible_count": res["flexible_count"],
            "top_flexible": top_flex,
            "truncated": len(top_flex) < len(rows),
            "total_count": len(rows),
            "resource_uri": f"run://{run.run_id}/table",
        }

    async def run_production_envelope(
        self,
        revision_id: str,
        *,
        reactions: list[str],
        objective: Optional[str] = None,
        carbon_sources: Optional[list[str]] = None,
        points: int = 20,
        solver: str = "glpk",
        timeout_s: float = 120.0,
        top_n: int = 20,
    ) -> dict[str, Any]:
        e = self.revisions.get(revision_id)
        res = await self.executor.execute(
            e,
            op="run_production_envelope",
            params={"reactions": reactions, "objective": objective, "carbon_sources": carbon_sources, "points": points, "solver": solver},
            timeout_s=timeout_s,
        )
        rows = res["rows"]
        preview = rows[:top_n]
        run = self.runs.create(
            run_type="run_production_envelope",
            revision_id=revision_id,
            solver=res["solver"],
            parameters={"reactions": reactions, "objective": objective, "carbon_sources": carbon_sources, "points": points},
            summary={"elapsed_s": res["elapsed_s"], "rows": len(rows)},
            artifacts={"table": rows},
            cobra_version=_lib_versions()[0],
            optlang_version=_lib_versions()[1],
        )
        return {
            "revision_id": revision_id,
            "run_id": run.run_id,
            "solver": res["solver"],
            "elapsed_s": res["elapsed_s"],
            "rows_preview": preview,
            "truncated": len(preview) < len(rows),
            "total_count": len(rows),
            "resource_uri": f"run://{run.run_id}/table",
        }

    async def run_flux_sampling(
        self,
        revision_id: str,
        *,
        n_samples: int = 200,
        method: str = "optgp",
        thinning: int = 100,
        seed: int = 42,
        reaction_ids: Optional[list[str]] = None,
        solver: str = "glpk",
        timeout_s: float = 300.0,
        top_n: int = 20,
        progress_cb: AsyncProgressCallback = None,
    ) -> dict[str, Any]:
        e = self.revisions.get(revision_id)
        res = await self.executor.execute(
            e,
            op="run_flux_sampling",
            params={"n_samples": n_samples, "method": method, "thinning": thinning, "seed": seed, "reaction_ids": reaction_ids, "solver": solver},
            timeout_s=timeout_s,
            progress_cb=progress_cb,
        )
        stats = res["stats"]
        preview = stats[:top_n]
        run = self.runs.create(
            run_type="run_flux_sampling",
            revision_id=revision_id,
            solver=res["solver"],
            parameters={"n_samples": n_samples, "method": method, "thinning": thinning, "seed": seed, "reaction_ids": reaction_ids},
            summary={"n_samples": n_samples, "method": method, "seed": seed, "elapsed_s": res["elapsed_s"]},
            artifacts={"samples": stats},
            cobra_version=_lib_versions()[0],
            optlang_version=_lib_versions()[1],
            seed=seed,
        )
        return {
            "run_id": run.run_id,
            "revision_id": revision_id,
            "method": method,
            "n_samples": n_samples,
            "thinning": thinning,
            "seed": seed,
            "solver": res["solver"],
            "elapsed_s": res["elapsed_s"],
            "reaction_stats_preview": preview,
            "truncated": len(preview) < len(stats),
            "total_count": len(stats),
            "resource_uri": f"run://{run.run_id}/samples",
        }

    async def run_moma_or_room(
        self,
        revision_id: str,
        *,
        reference_revision_id: Optional[str] = None,
        reference_run_id: Optional[str] = None,
        method: str = "moma",
        linear: bool = True,
        delta: float = 0.03,
        epsilon: float = 0.001,
        solver: str = "glpk",
        timeout_s: float = 60.0,
        top_n: int = 20,
    ) -> dict[str, Any]:
        e = self.revisions.get(revision_id)
        if reference_run_id:
            ref_run = self.runs.get(reference_run_id)
            ref_fluxes = ref_run.artifacts.get("fluxes")
            if not ref_fluxes:
                raise CobraMCPError(ErrorCode.VALIDATION_INCOMPATIBLE_RUNS, f"Reference run {reference_run_id!r} has no flux vector.")
        elif reference_revision_id:
            ref_res = await self.run_fba(reference_revision_id, method="pfba", solver=solver, timeout_s=min(timeout_s, 30.0))
            ref_fluxes = self.runs.get(ref_res["run_id"]).artifacts["fluxes"]
        else:
            raise CobraMCPError(ErrorCode.VALIDATION_SCHEMA_ERROR, "Provide either reference_run_id or reference_revision_id.")

        res = await self.executor.execute(
            e,
            op="run_moma_or_room",
            params={"reference_fluxes": ref_fluxes, "method": method, "linear": linear, "delta": delta, "epsilon": epsilon, "solver": solver},
            timeout_s=timeout_s,
        )
        deltas = res["deltas"]
        preview = deltas[:top_n]
        run = self.runs.create(
            run_type="run_moma_or_room",
            revision_id=revision_id,
            solver=res["solver"],
            parameters={"reference_revision_id": reference_revision_id, "reference_run_id": reference_run_id, "method": method, "linear": linear},
            summary={"status": "optimal", "objective_value": res["objective_value"], "elapsed_s": res["elapsed_s"]},
            artifacts={"fluxes": res["fluxes"], "table": deltas},
            cobra_version=_lib_versions()[0],
            optlang_version=_lib_versions()[1],
        )
        return {
            "revision_id": revision_id,
            "run_id": run.run_id,
            "method": method,
            "linear": linear,
            "solver": res["solver"],
            "status": "optimal",
            "objective_value": res["objective_value"],
            "elapsed_s": res["elapsed_s"],
            "top_flux_deltas": preview,
            "truncated": len(preview) < len(deltas),
            "total_count": len(deltas),
            "resource_uri": f"run://{run.run_id}/fluxes",
        }

    async def run_deletion_screen(
        self,
        revision_id: str,
        *,
        target_type: str = "gene",
        order: int = 1,
        target_ids: Optional[list[str]] = None,
        method: str = "fba",
        growth_threshold: float = 1e-6,
        impaired_ratio: float = 0.95,
        treat_infeasible_as_lethal: bool = True,
        solver: str = "glpk",
        timeout_s: float = 120.0,
        top_n: int = 20,
        progress_cb: AsyncProgressCallback = None,
    ) -> dict[str, Any]:
        e = self.revisions.get(revision_id)
        res = await self.executor.execute(
            e,
            op="run_deletion_screen",
            params={
                "target_type": target_type,
                "order": order,
                "target_ids": target_ids,
                "method": method,
                "growth_threshold": growth_threshold,
                "impaired_ratio": impaired_ratio,
                "treat_infeasible_as_lethal": treat_infeasible_as_lethal,
                "solver": solver,
            },
            timeout_s=timeout_s,
            progress_cb=progress_cb,
        )
        rows = res["rows"]
        # Exclude solver_failure from top_impactful preview unless no impactful targets exist
        impactful = [r for r in rows if r["outcome"] in ("lethal", "impaired")]
        preview = impactful[:top_n]
        run = self.runs.create(
            run_type="run_deletion_screen",
            revision_id=revision_id,
            solver=res["solver"],
            parameters={
                "target_type": target_type,
                "order": order,
                "target_ids": target_ids,
                "method": method,
                "growth_threshold": growth_threshold,
                "impaired_ratio": impaired_ratio,
                "treat_infeasible_as_lethal": treat_infeasible_as_lethal,
            },
            summary={k: v for k, v in res.items() if k != "rows"},
            artifacts={"table": rows},
            cobra_version=_lib_versions()[0],
            optlang_version=_lib_versions()[1],
        )
        return {
            "revision_id": revision_id,
            "run_id": run.run_id,
            "target_type": target_type,
            "order": order,
            "method": method,
            "run_status": res["run_status"],
            "has_solver_failures": res["has_solver_failures"],
            "wildtype_growth": res["wildtype_growth"],
            "growth_threshold": growth_threshold,
            "impaired_ratio": impaired_ratio,
            "treat_infeasible_as_lethal": treat_infeasible_as_lethal,
            "lethal_count": res["lethal_count"],
            "lethal_zero_growth_count": res["lethal_zero_growth_count"],
            "lethal_infeasible_count": res["lethal_infeasible_count"],
            "impaired_count": res["impaired_count"],
            "neutral_count": res["neutral_count"],
            "solver_failure_count": res["solver_failure_count"],
            "elapsed_s": res["elapsed_s"],
            "top_impactful": preview,
            "truncated": len(preview) < len(rows),
            "total_count": len(rows),
            "resource_uri": f"run://{run.run_id}/table",
        }

    async def run_model_qc(
        self,
        revision_id: str,
        *,
        check_mass_charge_balance: bool = True,
        check_blocked_reactions: bool = True,
        check_dead_end_metabolites: bool = True,
        check_unbounded_without_objective: bool = True,
        zero_cutoff: float = 1e-7,
        solver: str = "glpk",
        timeout_s: float = 120.0,
        top_n: int = 20,
    ) -> dict[str, Any]:
        e = self.revisions.get(revision_id)
        res = await self.executor.execute(
            e,
            op="run_model_qc",
            params={
                "check_mass_charge_balance": check_mass_charge_balance,
                "check_blocked_reactions": check_blocked_reactions,
                "check_dead_end_metabolites": check_dead_end_metabolites,
                "check_unbounded_without_objective": check_unbounded_without_objective,
                "zero_cutoff": zero_cutoff,
                "solver": solver,
            },
            timeout_s=timeout_s,
        )
        run = self.runs.create(
            run_type="run_model_qc",
            revision_id=revision_id,
            solver=res["solver"],
            parameters={"zero_cutoff": zero_cutoff},
            summary=res["summary_counts"],
            artifacts={
                "qc": {
                    "mass_charge_imbalanced": res["mass_charge_imbalanced"],
                    "blocked_reactions": res["blocked_reactions"],
                    "dead_end_metabolites": res["dead_end_metabolites"],
                    "unbounded_without_objective": res["unbounded_without_objective"],
                }
            },
            cobra_version=_lib_versions()[0],
            optlang_version=_lib_versions()[1],
        )
        total_issues = (
            len(res["mass_charge_imbalanced"])
            + len(res["blocked_reactions"])
            + len(res["dead_end_metabolites"])
            + len(res["unbounded_without_objective"])
        )
        mc_p = res["mass_charge_imbalanced"][:top_n]
        blk_p = res["blocked_reactions"][:top_n]
        de_p = res["dead_end_metabolites"][:top_n]
        ub_p = res["unbounded_without_objective"][:top_n]
        truncated = (len(mc_p) + len(blk_p) + len(de_p) + len(ub_p)) < total_issues
        return {
            "run_id": run.run_id,
            "revision_id": revision_id,
            "solver": res["solver"],
            "elapsed_s": res["elapsed_s"],
            "summary_counts": res["summary_counts"],
            "mass_charge_imbalanced_preview": mc_p,
            "blocked_reactions_preview": blk_p,
            "dead_end_metabolites_preview": de_p,
            "unbounded_without_objective_preview": ub_p,
            "truncated": truncated,
            "total_count": total_issues,
            "resource_uri": f"run://{run.run_id}/qc",
        }

    def compare_flux_runs(
        self,
        base_run_id: str,
        target_run_id: str,
        *,
        min_abs_delta: float = 1e-6,
        top_n: int = 25,
    ) -> dict[str, Any]:
        from cobra_mcp.adapter.ops import op_compare_flux_runs

        br = self.runs.get(base_run_id)
        tr = self.runs.get(target_run_id)
        bf = br.artifacts.get("fluxes")
        tf = tr.artifacts.get("fluxes")
        if not isinstance(bf, dict) or not isinstance(tf, dict):
            raise CobraMCPError(
                ErrorCode.VALIDATION_INCOMPATIBLE_RUNS,
                f"Both runs ({base_run_id}, {target_run_id}) must contain optimal flux vectors (from run_fba or run_moma_or_room).",
            )
        res = op_compare_flux_runs(
            bf,
            tf,
            float(br.summary.get("objective_value", 0.0)),
            float(tr.summary.get("objective_value", 0.0)),
            min_abs_delta=min_abs_delta,
        )
        deltas = res["deltas"]
        preview = deltas[:top_n]
        run = self.runs.create(
            run_type="compare_flux_runs",
            revision_id=tr.revision_id,
            solver=tr.solver,
            parameters={"base_run_id": base_run_id, "target_run_id": target_run_id, "min_abs_delta": min_abs_delta},
            summary={"objective_delta": res["objective_delta"], "l1_distance": res["l1_distance"], "l2_distance": res["l2_distance"]},
            artifacts={"table": deltas},
            cobra_version=_lib_versions()[0],
            optlang_version=_lib_versions()[1],
        )
        return {
            "run_id": run.run_id,
            "base_run_id": base_run_id,
            "target_run_id": target_run_id,
            "base_revision_id": br.revision_id,
            "target_revision_id": tr.revision_id,
            "objective_delta": res["objective_delta"],
            "l1_distance": res["l1_distance"],
            "l2_distance": res["l2_distance"],
            "cosine_similarity": res["cosine_similarity"],
            "activated_count": res["activated_count"],
            "deactivated_count": res["deactivated_count"],
            "sign_flipped_count": res["sign_flipped_count"],
            "top_deltas": preview,
            "truncated": len(preview) < len(deltas),
            "total_count": len(deltas),
            "resource_uri": f"run://{run.run_id}/table",
        }

    async def diagnose_and_verify_fixes(
        self,
        revision_id: str,
        *,
        diagnosis_mode: str = "auto",
        min_restored_objective: float = 1e-6,
        max_candidates: int = 10,
        commit_top_fix: bool = False,
        solver: str = "glpk",
        timeout_s: float = 120.0,
    ) -> dict[str, Any]:
        e = self.revisions.get(revision_id)
        res = await self.executor.execute(
            e,
            op="diagnose_and_verify_fixes",
            params={
                "diagnosis_mode": diagnosis_mode,
                "min_restored_objective": min_restored_objective,
                "max_candidates": max_candidates,
                "solver": solver,
            },
            timeout_s=timeout_s,
        )
        best_rev_id: Optional[str] = None
        if commit_top_fix and res.get("best_fixed_model_json"):
            from cobra.io import from_json

            fixed_model = from_json(res["best_fixed_model_json"])
            child = self.revisions.register(
                fixed_model,
                parent_revision_id=e.revision_id,
                source=f"diagnostic_fix:{e.revision_id}",
                label=f"fixed_{e.label}",
                op_record=res.get("best_edit_kwargs") or {},
            )
            best_rev_id = child.revision_id

        verified_fixes = res["verified_fixes"]
        all_trials = res["all_trials"]
        run = self.runs.create(
            run_type="diagnose_and_verify_fixes",
            revision_id=revision_id,
            solver=res["solver"],
            parameters={"diagnosis_mode": diagnosis_mode, "min_restored_objective": min_restored_objective, "max_candidates": max_candidates},
            summary={"detected_mode": res["detected_mode"], "baseline_status": res["baseline_status"], "verified_fixes_count": len(verified_fixes)},
            artifacts={"diagnostics": {"baseline_status": res["baseline_status"], "baseline_objective": res["baseline_objective"], "all_trials": all_trials}, "all_trials": all_trials},
            cobra_version=_lib_versions()[0],
            optlang_version=_lib_versions()[1],
        )
        return {
            "revision_id": revision_id,
            "run_id": run.run_id,
            "detected_mode": res["detected_mode"],
            "baseline_status": res["baseline_status"],
            "baseline_objective": res["baseline_objective"],
            "verified_fixes": verified_fixes,
            "best_verified_revision_id": best_rev_id,
            "elapsed_s": res["elapsed_s"],
            "truncated": False,
            "total_count": len(all_trials),
            "resource_uri": f"run://{run.run_id}/diagnostics",
        }

    # ---- Provenance & Export ----

    async def verify_replay(
        self,
        revision_id: str,
        *,
        run_id: Optional[str] = None,
        abs_tol: float = 1e-6,
        rel_tol: float = 1e-5,
        timeout_s: int = 60,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            verify_revision_or_run_replay,
            self.revisions,
            self.runs,
            revision_id=revision_id,
            run_id=run_id,
            abs_tol=abs_tol,
            rel_tol=rel_tol,
            timeout_s=timeout_s,
        )

    async def export_artifact(
        self,
        revision_id: str,
        *,
        path: str,
        artifact_type: str,
        run_id: Optional[str] = None,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        from cobra_mcp.io.exporters import export_model_artifact

        roots = self.workspace.require_roots()
        resolved = resolve_in_workspace(path, roots, must_exist=False)
        e = self.revisions.get(revision_id)
        script_text: Optional[str] = None
        if artifact_type == "replay_py":
            # Verify replay before exporting unverified scripts
            await self.verify_replay(revision_id, run_id=run_id)
            script_text = (
                generate_run_script(self.revisions, self.runs, run_id)
                if run_id
                else generate_revision_script(self.revisions, revision_id)
            )
        written, sha = await asyncio.to_thread(
            export_model_artifact,
            e.model,
            resolved,
            artifact_type=artifact_type,
            overwrite=overwrite,
            script_text=script_text,
        )
        res_uri = (
            f"script://{run_id}/replay.py"
            if (artifact_type == "replay_py" and run_id)
            else f"script://{revision_id}/replay.py"
            if artifact_type == "replay_py"
            else f"model://{revision_id}/summary"
        )
        return {
            "revision_id": revision_id,
            "written_path": str(resolved),
            "artifact_type": artifact_type,
            "bytes_written": written,
            "sha256": sha,
            "truncated": False,
            "total_count": 1,
            "resource_uri": res_uri,
        }
