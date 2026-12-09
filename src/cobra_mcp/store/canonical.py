"""Deterministic canonical serialization & SHA-256 hashing for COBRApy models.

Included in canonical hash:
  model.id, objective_direction, sorted objective coefficients, sorted compartments,
  sorted metabolites (id, compartment, formula, charge), sorted genes (id, functional),
  sorted reactions (id, sorted stoichiometry rounded to 12 decimals, bounds rounded to 12 decimals,
  normalized GPR string).

Excluded from canonical hash (documented):
  name, notes, annotation, subsystem, groups, solver basis state, timestamps.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

import cobra
from cobra.util.solver import linear_reaction_coefficients


def _norm_float(val: float) -> float:
    rounded = round(float(val), 12)
    return 0.0 if rounded == 0.0 else rounded


@dataclass(frozen=True, slots=True)
class CanonicalSnapshot:
    canonical_dict: dict[str, Any]
    canonical_bytes: bytes
    sha256: str
    revision_id: str


def canonicalize_model(model: cobra.Model) -> CanonicalSnapshot:
    """Build deterministic canonical JSON dict, bytes, SHA-256, and rev_<12-hex> ID."""
    obj_coeffs = {
        rxn.id: _norm_float(coeff)
        for rxn, coeff in sorted(
            linear_reaction_coefficients(model).items(), key=lambda kv: kv[0].id
        )
        if abs(coeff) > 0.0
    }

    metabolites = [
        {
            "id": m.id,
            "compartment": m.compartment or "",
            "formula": m.formula or "",
            "charge": int(m.charge) if m.charge is not None else None,
        }
        for m in sorted(model.metabolites, key=lambda x: x.id)
    ]

    genes = [
        {"id": g.id, "functional": bool(g.functional)}
        for g in sorted(model.genes, key=lambda x: x.id)
    ]

    reactions = []
    for r in sorted(model.reactions, key=lambda x: x.id):
        stoich = {
            m.id: _norm_float(coeff)
            for m, coeff in sorted(r.metabolites.items(), key=lambda kv: kv[0].id)
        }
        gpr_str = r.gpr.to_string() if r.gpr is not None else (r.gene_reaction_rule or "")
        reactions.append(
            {
                "id": r.id,
                "stoichiometry": stoich,
                "lower_bound": _norm_float(r.lower_bound),
                "upper_bound": _norm_float(r.upper_bound),
                "gpr": " ".join(gpr_str.split()),
            }
        )

    canonical_dict: dict[str, Any] = {
        "model_id": model.id or "",
        "objective_direction": str(model.objective_direction or "max"),
        "objective": obj_coeffs,
        "compartments": sorted(model.compartments.keys()),
        "metabolites": metabolites,
        "genes": genes,
        "reactions": reactions,
    }
    canonical_bytes = json.dumps(
        canonical_dict,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    sha256 = hashlib.sha256(canonical_bytes).hexdigest()
    return CanonicalSnapshot(
        canonical_dict=canonical_dict,
        canonical_bytes=canonical_bytes,
        sha256=sha256,
        revision_id=f"rev_{sha256[:12]}",
    )
