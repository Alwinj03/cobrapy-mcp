"""Canonical JSON <-> cobra.Model hydration and structural diffing."""

from __future__ import annotations

from typing import Any

import cobra
from cobra.io import from_json, to_json

from cobra_mcp.store.canonical import canonicalize_model


def hydrate_model_from_json(model_json: str) -> cobra.Model:
    return from_json(model_json)


def serialize_model_to_json(model: cobra.Model) -> str:
    return to_json(model)


def diff_canonical_models(
    base_canon: dict[str, Any],
    target_canon: dict[str, Any],
) -> list[dict[str, Any]]:
    """Compute deterministic structural diff between two canonical model dicts."""
    changes: list[dict[str, Any]] = []

    if base_canon["objective_direction"] != target_canon["objective_direction"]:
        changes.append(
            {
                "kind": "objective_direction",
                "entity_id": "model",
                "before": base_canon["objective_direction"],
                "after": target_canon["objective_direction"],
            }
        )
    if base_canon["objective"] != target_canon["objective"]:
        changes.append(
            {
                "kind": "objective",
                "entity_id": "model",
                "before": base_canon["objective"],
                "after": target_canon["objective"],
            }
        )

    base_rxns = {r["id"]: r for r in base_canon["reactions"]}
    targ_rxns = {r["id"]: r for r in target_canon["reactions"]}
    for rid in sorted(set(base_rxns) | set(targ_rxns)):
        if rid not in base_rxns:
            changes.append({"kind": "reaction_added", "entity_id": rid, "before": None, "after": targ_rxns[rid]})
        elif rid not in targ_rxns:
            changes.append({"kind": "reaction_removed", "entity_id": rid, "before": base_rxns[rid], "after": None})
        elif base_rxns[rid] != targ_rxns[rid]:
            b, t = base_rxns[rid], targ_rxns[rid]
            if b["lower_bound"] != t["lower_bound"] or b["upper_bound"] != t["upper_bound"]:
                changes.append(
                    {
                        "kind": "reaction_bounds",
                        "entity_id": rid,
                        "before": [b["lower_bound"], b["upper_bound"]],
                        "after": [t["lower_bound"], t["upper_bound"]],
                    }
                )
            if b["stoichiometry"] != t["stoichiometry"]:
                changes.append(
                    {
                        "kind": "reaction_stoichiometry",
                        "entity_id": rid,
                        "before": b["stoichiometry"],
                        "after": t["stoichiometry"],
                    }
                )
            if b["gpr"] != t["gpr"]:
                changes.append(
                    {
                        "kind": "reaction_gpr",
                        "entity_id": rid,
                        "before": b["gpr"],
                        "after": t["gpr"],
                    }
                )

    base_genes = {g["id"]: g for g in base_canon["genes"]}
    targ_genes = {g["id"]: g for g in target_canon["genes"]}
    for gid in sorted(set(base_genes) | set(targ_genes)):
        if gid not in base_genes:
            changes.append({"kind": "gene_added", "entity_id": gid, "before": None, "after": targ_genes[gid]})
        elif gid not in targ_genes:
            changes.append({"kind": "gene_removed", "entity_id": gid, "before": base_genes[gid], "after": None})
        elif base_genes[gid] != targ_genes[gid]:
            changes.append({"kind": "gene_state", "entity_id": gid, "before": base_genes[gid], "after": targ_genes[gid]})

    return changes


def models_structurally_equal(m1: cobra.Model, m2: cobra.Model) -> bool:
    c1 = canonicalize_model(m1)
    c2 = canonicalize_model(m2)
    return c1.sha256 == c2.sha256 and c1.canonical_bytes == c2.canonical_bytes
