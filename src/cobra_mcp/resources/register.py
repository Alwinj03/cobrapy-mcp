"""Registers all 14 read-only MCP resources (model://, run://, script://) with 32 KiB per-read guard."""

from __future__ import annotations

import json
import re
from typing import Any

from mcp.server.mcpserver import MCPServer

from cobra_mcp.errors import CobraMCPError, ErrorCode
from cobra_mcp.provenance.script_gen import generate_revision_script, generate_run_script
from cobra_mcp.services.app_state import AppState

_REV_RE = re.compile(r"^rev_[0-9a-f]{12}$")
_RUN_RE = re.compile(r"^run_[0-9a-f]{12}$")


def _validate_id(val: str, pattern: re.Pattern[str], label: str) -> str:
    if not pattern.match(val):
        raise CobraMCPError(ErrorCode.VALIDATION_SCHEMA_ERROR, f"Invalid {label}: {val!r}")
    return val


def _paginate_json(items: list[Any], *, base_uri: str, offset: int = 0, limit: int = 50, max_bytes: int = 32_768) -> str:
    total = len(items)
    if offset < 0 or (total > 0 and offset >= total):
        raise CobraMCPError(
            ErrorCode.RESOURCE_OFFSET_OUT_OF_RANGE,
            f"offset={offset} out of range for total_count={total}.",
        )
    page = items[offset : offset + max(1, limit)]
    while True:
        next_off = offset + len(page)
        payload = {
            "items": page,
            "offset": offset,
            "returned_count": len(page),
            "total_count": total,
            "truncated": next_off < total,
            "next_uri": f"{base_uri}?offset={next_off}&limit={len(page)}" if next_off < total and len(page) > 0 else None,
        }
        encoded = json.dumps(payload, ensure_ascii=False)
        if len(encoded.encode("utf-8")) <= max_bytes or len(page) <= 1:
            return encoded
        page = page[: len(page) // 2]


def _chunk_script(script: str, *, max_bytes: int = 28_672) -> str:
    encoded = script.encode("utf-8")
    if len(encoded) <= max_bytes:
        return script
    return encoded[:max_bytes].decode("utf-8", errors="ignore") + "\n# [truncated at 28 KiB resource chunk]\n"


def register_resources(server: MCPServer, state: AppState) -> None:
    """Register all 14 model://, run://, and script:// MCP resources."""
    cap = state.config.max_response_bytes

    @server.resource("model://{revision_id}/summary", mime_type="application/json")
    def res_model_summary(revision_id: str) -> str:
        _validate_id(revision_id, _REV_RE, "revision_id")
        return json.dumps(state.get_model_summary(revision_id), ensure_ascii=False)

    @server.resource("model://{revision_id}/reactions", mime_type="application/json")
    def res_model_reactions(revision_id: str) -> str:
        _validate_id(revision_id, _REV_RE, "revision_id")
        e = state.revisions.get(revision_id)
        items = [
            {
                "id": r.id,
                "name": r.name or "",
                "stoichiometry": {m.id: float(c) for m, c in r.metabolites.items()},
                "lower_bound": float(r.lower_bound),
                "upper_bound": float(r.upper_bound),
                "gpr": r.gene_reaction_rule or "",
                "subsystem": r.subsystem or "",
            }
            for r in e.model.reactions
        ]
        return _paginate_json(items, base_uri=f"model://{revision_id}/reactions", limit=50, max_bytes=cap)

    @server.resource("model://{revision_id}/metabolites", mime_type="application/json")
    def res_model_metabolites(revision_id: str) -> str:
        _validate_id(revision_id, _REV_RE, "revision_id")
        e = state.revisions.get(revision_id)
        items = [
            {"id": m.id, "name": m.name or "", "compartment": m.compartment or "", "formula": m.formula or "", "charge": m.charge}
            for m in e.model.metabolites
        ]
        return _paginate_json(items, base_uri=f"model://{revision_id}/metabolites", limit=100, max_bytes=cap)

    @server.resource("model://{revision_id}/genes", mime_type="application/json")
    def res_model_genes(revision_id: str) -> str:
        _validate_id(revision_id, _REV_RE, "revision_id")
        e = state.revisions.get(revision_id)
        items = [{"id": g.id, "name": g.name or "", "reaction_ids": sorted(r.id for r in g.reactions)} for g in e.model.genes]
        return _paginate_json(items, base_uri=f"model://{revision_id}/genes", limit=100, max_bytes=cap)

    @server.resource("model://{revision_id}/media", mime_type="application/json")
    def res_model_media(revision_id: str) -> str:
        _validate_id(revision_id, _REV_RE, "revision_id")
        e = state.revisions.get(revision_id)
        med = {k: float(v) for k, v in sorted(e.model.medium.items())}
        items = [{"exchange_id": k, "max_uptake": v} for k, v in med.items()]
        return _paginate_json(items, base_uri=f"model://{revision_id}/media", limit=100, max_bytes=cap)

    @server.resource("model://{revision_id}/diff/{other_revision_id}", mime_type="application/json")
    def res_model_diff(revision_id: str, other_revision_id: str) -> str:
        _validate_id(revision_id, _REV_RE, "revision_id")
        _validate_id(other_revision_id, _REV_RE, "other_revision_id")
        from cobra_mcp.adapter.model_snapshot import diff_canonical_models

        b = state.revisions.get(revision_id)
        t = state.revisions.get(other_revision_id)
        changes = diff_canonical_models(b.canonical_dict, t.canonical_dict)
        return _paginate_json(changes, base_uri=f"model://{revision_id}/diff/{other_revision_id}", limit=50, max_bytes=cap)

    @server.resource("run://{run_id}/summary", mime_type="application/json")
    def res_run_summary(run_id: str) -> str:
        _validate_id(run_id, _RUN_RE, "run_id")
        r = state.runs.get(run_id)
        return json.dumps(
            {
                "run_id": r.run_id,
                "run_type": r.run_type,
                "revision_id": r.revision_id,
                "solver": r.solver,
                "seed": r.seed,
                "cobra_version": r.cobra_version,
                "optlang_version": r.optlang_version,
                "summary": r.summary,
            },
            ensure_ascii=False,
        )

    @server.resource("run://{run_id}/fluxes", mime_type="application/json")
    def res_run_fluxes(run_id: str) -> str:
        _validate_id(run_id, _RUN_RE, "run_id")
        r = state.runs.get(run_id)
        fluxes = r.artifacts.get("fluxes", {})
        items = [{"reaction_id": k, "flux": v} for k, v in sorted(fluxes.items(), key=lambda kv: abs(kv[1]), reverse=True)]
        return _paginate_json(items, base_uri=f"run://{run_id}/fluxes", limit=100, max_bytes=cap)

    @server.resource("run://{run_id}/table", mime_type="application/json")
    def res_run_table(run_id: str) -> str:
        _validate_id(run_id, _RUN_RE, "run_id")
        r = state.runs.get(run_id)
        rows = r.artifacts.get("table", [])
        return _paginate_json(rows, base_uri=f"run://{run_id}/table", limit=50, max_bytes=cap)

    @server.resource("run://{run_id}/samples", mime_type="application/json")
    def res_run_samples(run_id: str) -> str:
        _validate_id(run_id, _RUN_RE, "run_id")
        r = state.runs.get(run_id)
        stats = r.artifacts.get("samples", [])
        return _paginate_json(stats, base_uri=f"run://{run_id}/samples", limit=50, max_bytes=cap)

    @server.resource("run://{run_id}/qc", mime_type="application/json")
    def res_run_qc(run_id: str) -> str:
        _validate_id(run_id, _RUN_RE, "run_id")
        r = state.runs.get(run_id)
        qc = r.artifacts.get("qc", {})
        items = [
            {"category": "mass_charge_imbalanced", "entry": x} for x in qc.get("mass_charge_imbalanced", [])
        ] + [
            {"category": "blocked_reaction", "entry": x} for x in qc.get("blocked_reactions", [])
        ] + [
            {"category": "dead_end_metabolite", "entry": x} for x in qc.get("dead_end_metabolites", [])
        ] + [
            {"category": "unbounded_without_objective", "entry": x} for x in qc.get("unbounded_without_objective", [])
        ]
        return _paginate_json(items, base_uri=f"run://{run_id}/qc", limit=50, max_bytes=cap)

    @server.resource("run://{run_id}/diagnostics", mime_type="application/json")
    def res_run_diagnostics(run_id: str) -> str:
        _validate_id(run_id, _RUN_RE, "run_id")
        r = state.runs.get(run_id)
        diag = r.artifacts.get("diagnostics", {})
        trials = diag.get("all_trials", [])
        meta_entry = {
            "baseline_status": diag.get("baseline_status"),
            "baseline_objective": diag.get("baseline_objective"),
        }
        items = [{"meta": meta_entry, "trial": t} for t in trials] if trials else [{"meta": meta_entry, "trial": None}]
        return _paginate_json(items, base_uri=f"run://{run_id}/diagnostics", limit=20, max_bytes=cap)

    @server.resource("script://{revision_id}/replay.py", mime_type="text/x-python")
    def res_revision_script(revision_id: str) -> str:
        if revision_id.startswith("run_"):
            _validate_id(revision_id, _RUN_RE, "run_id")
            return _chunk_script(generate_run_script(state.revisions, state.runs, revision_id))
        _validate_id(revision_id, _REV_RE, "revision_id")
        return _chunk_script(generate_revision_script(state.revisions, revision_id))

    @server.resource("script://{run_id}/replay.py", mime_type="text/x-python")
    def res_run_script(run_id: str) -> str:
        _validate_id(run_id, _RUN_RE, "run_id")
        return _chunk_script(generate_run_script(state.revisions, state.runs, run_id))
