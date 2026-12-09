"""Pure COBRApy operations: atomic batch edits, FBA/pFBA, FVA, envelope, sampling, MOMA/ROOM,
deletion screens (with strict solver_status/outcome separation), model QC, flux comparison,
and counterfactual diagnostics.
"""

from __future__ import annotations

import itertools
import math
import re
import time
from typing import Any, Callable, Optional

import cobra
import numpy as np
from cobra import flux_analysis, sampling
from cobra.util.solver import linear_reaction_coefficients

from cobra_mcp.adapter.solver_policy import (
    configure_solver,
    ensure_qp_available,
    normalize_solver_status,
    require_optimal,
    solver_timeout_context,
)
from cobra_mcp.errors import CobraMCPError, ErrorCode

ProgressCallback = Optional[Callable[[float, float, str], None]]

_ARROW_RE = re.compile(r"\s*(<=>|<->|-->|->|=>|<-|<--)\s*")
_TERM_RE = re.compile(r"^(?:(\d+(?:\.\d+)?)\s+)?([A-Za-z0-9_.\[\]-]+)$")
_PSEUDO_RXN_RE = re.compile(r"(biomass|growth|bof|atpm|ngam|gam|demand|sink|^dm_|^sk_|^ex_)", re.IGNORECASE)


def _parse_reaction_formula(formula: str) -> tuple[dict[str, float], bool]:
    """Parse a reaction formula like 'atp_c + 2 glc__D_c -> adp_c + g6p_c' into (stoich, reversible)."""
    m = _ARROW_RE.search(formula.strip())
    if not m:
        raise CobraMCPError(
            ErrorCode.VALIDATION_INVALID_FORMULA,
            f"Reaction formula missing valid arrow ('->', '-->', '<=>', '<->'): {formula!r}",
        )
    arrow = m.group(1)
    reversible = arrow in ("<=>", "<->")
    lhs_str = formula[: m.start()].strip()
    rhs_str = formula[m.end() :].strip()
    if not lhs_str and not rhs_str:
        raise CobraMCPError(
            ErrorCode.VALIDATION_INVALID_FORMULA,
            f"Reaction formula has neither reactants nor products: {formula!r}",
        )

    stoich: dict[str, float] = {}

    def _parse_side(side: str, sign: float) -> None:
        if not side:
            return
        for raw_term in side.split("+"):
            term = raw_term.strip()
            if not term:
                raise CobraMCPError(
                    ErrorCode.VALIDATION_INVALID_FORMULA,
                    f"Empty term in reaction formula: {formula!r}",
                )
            tm = _TERM_RE.match(term)
            if not tm:
                raise CobraMCPError(
                    ErrorCode.VALIDATION_INVALID_FORMULA,
                    f"Cannot parse stoichiometric term {term!r} in formula {formula!r}",
                )
            coeff = float(tm.group(1)) if tm.group(1) else 1.0
            if not math.isfinite(coeff) or coeff <= 0:
                raise CobraMCPError(
                    ErrorCode.VALIDATION_INVALID_FORMULA,
                    f"Non-positive coefficient {coeff} in formula {formula!r}",
                )
            met_id = tm.group(2)
            stoich[met_id] = stoich.get(met_id, 0.0) + sign * coeff

    if arrow in ("<-", "<--"):
        _parse_side(lhs_str, 1.0)
        _parse_side(rhs_str, -1.0)
    else:
        _parse_side(lhs_str, -1.0)
        _parse_side(rhs_str, 1.0)

    stoich = {k: v for k, v in stoich.items() if abs(v) > 1e-12}
    if not stoich:
        raise CobraMCPError(
            ErrorCode.VALIDATION_INVALID_FORMULA,
            f"Formula net stoichiometry is empty: {formula!r}",
        )
    return stoich, reversible


def _check_finite_bounds(lb: float, ub: float, rxn_id: str) -> None:
    if not (math.isfinite(lb) and math.isfinite(ub)):
        raise CobraMCPError(
            ErrorCode.VALIDATION_INVALID_BOUNDS,
            f"Bounds for reaction {rxn_id!r} must be finite (got [{lb}, {ub}]).",
        )
    if lb > ub:
        raise CobraMCPError(
            ErrorCode.VALIDATION_INVALID_BOUNDS,
            f"lower_bound ({lb}) > upper_bound ({ub}) for reaction {rxn_id!r}.",
        )


def _check_objective_nonempty(model: cobra.Model) -> None:
    coeffs = linear_reaction_coefficients(model)
    if not coeffs or all(abs(v) == 0.0 for v in coeffs.values()):
        raise CobraMCPError(
            ErrorCode.MODEL_NO_OBJECTIVE,
            "Model has an empty or all-zero objective expression.",
        )


# ---------------------------------------------------------------------------
# 1. Atomic transactional batch edit (edit_model)
# ---------------------------------------------------------------------------

def apply_batch_edits(
    base_model: cobra.Model,
    *,
    bounds: list[dict[str, Any]] | None = None,
    objective: dict[str, Any] | None = None,
    medium: dict[str, Any] | None = None,
    knockout_genes: list[str] | None = None,
    knockout_reactions: list[str] | None = None,
    add_reactions: list[dict[str, Any]] | None = None,
    remove_reactions: list[str] | None = None,
    max_entities: int = 20_000,
) -> tuple[cobra.Model, dict[str, Any]]:
    """Validate full batch upfront, then apply atomically on a forked copy."""
    bounds = bounds or []
    knockout_genes = knockout_genes or []
    knockout_reactions = knockout_reactions or []
    add_reactions = add_reactions or []
    remove_reactions = remove_reactions or []

    # Pre-validate removals & additions
    existing_rxn_ids = {r.id for r in base_model.reactions}
    existing_met_ids = {m.id for m in base_model.metabolites}
    existing_gene_ids = {g.id for g in base_model.genes}

    remove_set = set(remove_reactions)
    for rid in remove_reactions:
        if rid not in existing_rxn_ids:
            raise CobraMCPError(
                ErrorCode.VALIDATION_UNKNOWN_ENTITY,
                f"Cannot remove unknown reaction {rid!r}.",
            )

    parsed_additions: list[tuple[dict[str, Any], dict[str, float], float, float]] = []
    added_ids: set[str] = set()
    new_met_ids: set[str] = set()
    for spec in add_reactions:
        rid = str(spec["id"]).strip()
        if not rid:
            raise CobraMCPError(ErrorCode.VALIDATION_SCHEMA_ERROR, "Added reaction 'id' cannot be empty.")
        if (rid in existing_rxn_ids and rid not in remove_set) or rid in added_ids:
            raise CobraMCPError(
                ErrorCode.VALIDATION_SCHEMA_ERROR,
                f"Reaction {rid!r} already exists in model or is duplicated in add_reactions.",
            )
        has_formula = spec.get("formula") is not None
        has_stoich = spec.get("stoichiometry") is not None
        if has_formula == has_stoich:
            raise CobraMCPError(
                ErrorCode.VALIDATION_INVALID_FORMULA,
                f"Reaction {rid!r} must provide exactly one of 'formula' or 'stoichiometry'.",
            )
        if has_formula:
            stoich, reversible = _parse_reaction_formula(str(spec["formula"]))
            default_lb = -1000.0 if reversible else 0.0
        else:
            raw_st = spec["stoichiometry"]
            if not isinstance(raw_st, dict) or not raw_st:
                raise CobraMCPError(
                    ErrorCode.VALIDATION_INVALID_FORMULA,
                    f"Reaction {rid!r} stoichiometry must be a non-empty dict.",
                )
            stoich = {}
            for mid, c in raw_st.items():
                cf = float(c)
                if not math.isfinite(cf) or cf == 0.0:
                    raise CobraMCPError(
                        ErrorCode.VALIDATION_INVALID_FORMULA,
                        f"Invalid stoichiometric coefficient {c!r} for metabolite {mid!r} in {rid!r}.",
                    )
                stoich[str(mid)] = cf
            default_lb = 0.0
        lb = float(spec["lower_bound"]) if spec.get("lower_bound") is not None else default_lb
        ub = float(spec["upper_bound"]) if spec.get("upper_bound") is not None else 1000.0
        _check_finite_bounds(lb, ub, rid)
        for mid in stoich:
            if mid not in existing_met_ids:
                new_met_ids.add(mid)
        added_ids.add(rid)
        parsed_additions.append((spec, stoich, lb, ub))

    future_rxn_ids = (existing_rxn_ids - remove_set) | added_ids
    future_entities = len(future_rxn_ids) + len(existing_met_ids | new_met_ids)
    if future_entities > max_entities:
        raise CobraMCPError(
            ErrorCode.MODEL_COMPLEXITY_CAP_EXCEEDED,
            f"Batch edit would yield {future_entities} entities (> {max_entities} cap).",
        )

    for b in bounds:
        rid = str(b["reaction_id"])
        if rid not in future_rxn_ids:
            raise CobraMCPError(ErrorCode.VALIDATION_UNKNOWN_ENTITY, f"Unknown reaction in bounds: {rid!r}")
        cur_lb = base_model.reactions.get_by_id(rid).lower_bound if rid in existing_rxn_ids else 0.0
        cur_ub = base_model.reactions.get_by_id(rid).upper_bound if rid in existing_rxn_ids else 1000.0
        new_lb = float(b["lower_bound"]) if b.get("lower_bound") is not None else cur_lb
        new_ub = float(b["upper_bound"]) if b.get("upper_bound") is not None else cur_ub
        _check_finite_bounds(new_lb, new_ub, rid)

    if medium is not None:
        exchanges = medium.get("exchanges", {})
        mode = medium.get("mode", "patch")
        if mode not in ("patch", "replace"):
            raise CobraMCPError(ErrorCode.VALIDATION_SCHEMA_ERROR, f"Invalid medium mode: {mode!r}")
        for ex_id, uptake in exchanges.items():
            if ex_id not in future_rxn_ids:
                raise CobraMCPError(ErrorCode.VALIDATION_UNKNOWN_ENTITY, f"Unknown exchange reaction {ex_id!r} in medium.")
            val = float(uptake)
            if not math.isfinite(val) or val < 0.0:
                raise CobraMCPError(
                    ErrorCode.VALIDATION_INVALID_BOUNDS,
                    f"Medium uptake for {ex_id!r} must be finite and >= 0 (got {uptake!r}).",
                )

    for gid in knockout_genes:
        if gid not in existing_gene_ids:
            raise CobraMCPError(ErrorCode.VALIDATION_UNKNOWN_ENTITY, f"Unknown gene in knockout_genes: {gid!r}")
    for rid in knockout_reactions:
        if rid not in future_rxn_ids:
            raise CobraMCPError(ErrorCode.VALIDATION_UNKNOWN_ENTITY, f"Unknown reaction in knockout_reactions: {rid!r}")

    if objective is not None:
        coeffs = objective.get("coefficients", {})
        if not coeffs:
            raise CobraMCPError(ErrorCode.VALIDATION_SCHEMA_ERROR, "Objective coefficients cannot be empty.")
        for rid, val in coeffs.items():
            if rid not in future_rxn_ids:
                raise CobraMCPError(ErrorCode.VALIDATION_UNKNOWN_ENTITY, f"Unknown objective reaction {rid!r}.")
            if not math.isfinite(float(val)):
                raise CobraMCPError(ErrorCode.VALIDATION_SCHEMA_ERROR, f"Non-finite objective coefficient for {rid!r}.")

    # All validations passed: fork model and apply atomically
    model = base_model.copy()
    diff: dict[str, Any] = {
        "bounds_changed": [],
        "medium_changed": [],
        "genes_knocked_out": [],
        "reactions_disabled_by_ko": [],
        "reactions_added": [],
        "reactions_removed": [],
        "objective_changed": False,
    }

    if remove_reactions:
        to_rm = [model.reactions.get_by_id(rid) for rid in remove_reactions]
        model.remove_reactions(to_rm)
        diff["reactions_removed"] = list(remove_reactions)

    for spec, stoich, lb, ub in parsed_additions:
        rxn = cobra.Reaction(
            id=str(spec["id"]).strip(),
            name=str(spec.get("name") or ""),
            subsystem=str(spec.get("subsystem") or ""),
            lower_bound=lb,
            upper_bound=ub,
        )
        met_map: dict[cobra.Metabolite, float] = {}
        for mid, coeff in stoich.items():
            if mid in model.metabolites:
                met = model.metabolites.get_by_id(mid)
            else:
                comp = mid.rsplit("_", 1)[1] if "_" in mid else "c"
                met = cobra.Metabolite(id=mid, compartment=comp)
            met_map[met] = coeff
        rxn.add_metabolites(met_map)
        if spec.get("gene_reaction_rule"):
            rxn.gene_reaction_rule = str(spec["gene_reaction_rule"])
        model.add_reactions([rxn])
        diff["reactions_added"].append(rxn.id)

    for b in bounds:
        rxn = model.reactions.get_by_id(str(b["reaction_id"]))
        old_b = [float(rxn.lower_bound), float(rxn.upper_bound)]
        new_lb = float(b["lower_bound"]) if b.get("lower_bound") is not None else old_b[0]
        new_ub = float(b["upper_bound"]) if b.get("upper_bound") is not None else old_b[1]
        _check_finite_bounds(new_lb, new_ub, rxn.id)
        rxn.bounds = (new_lb, new_ub)
        if old_b != [new_lb, new_ub]:
            diff["bounds_changed"].append({"reaction_id": rxn.id, "old_bounds": old_b, "new_bounds": [new_lb, new_ub]})

    if medium is not None:
        old_med = dict(model.medium)
        mode = medium.get("mode", "patch")
        new_med = dict(old_med) if mode == "patch" else {}
        for ex_id, uptake in medium["exchanges"].items():
            new_med[ex_id] = float(uptake)
        model.medium = new_med
        final_med = dict(model.medium)
        for ex_id in sorted(set(old_med) | set(final_med)):
            o = old_med.get(ex_id)
            n = final_med.get(ex_id)
            if o != n:
                diff["medium_changed"].append({"exchange_id": ex_id, "old_uptake": o, "new_uptake": n})

    if knockout_genes or knockout_reactions:
        before_bounds = {r.id: (float(r.lower_bound), float(r.upper_bound)) for r in model.reactions}
        for gid in knockout_genes:
            model.genes.get_by_id(gid).knock_out()
            diff["genes_knocked_out"].append(gid)
        for rid in knockout_reactions:
            model.reactions.get_by_id(rid).knock_out()
        newly_disabled = [
            r.id
            for r in model.reactions
            if r.lower_bound == 0.0 and r.upper_bound == 0.0 and before_bounds[r.id] != (0.0, 0.0)
        ]
        diff["reactions_disabled_by_ko"] = sorted(newly_disabled)

    if objective is not None:
        coeff_map = {model.reactions.get_by_id(rid): float(v) for rid, v in objective["coefficients"].items()}
        model.objective = coeff_map
        model.objective_direction = str(objective.get("direction", "max"))
        diff["objective_changed"] = True

    return model, diff


# ---------------------------------------------------------------------------
# 2. Core Optimization & Flux Analysis
# ---------------------------------------------------------------------------

def op_run_fba(
    model: cobra.Model,
    *,
    method: str = "fba",
    fraction_of_optimum: float = 1.0,
    solver: str = "glpk",
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    _check_objective_nonempty(model)
    active_solver = configure_solver(model, solver)
    t0 = time.perf_counter()
    with model, solver_timeout_context(model, timeout_s):
        try:
            if method == "pfba":
                sol = flux_analysis.pfba(model, fraction_of_optimum=fraction_of_optimum)
            else:
                sol = model.optimize()
        except Exception as exc:
            if "time_limit" in str(exc).lower():
                raise CobraMCPError(ErrorCode.SOLVER_TIMEOUT, f"FBA/pFBA timed out: {exc}") from exc
            raise CobraMCPError(ErrorCode.SOLVER_ERROR, f"FBA/pFBA failed: {exc}") from exc
        require_optimal(sol, context=f"run_fba({method})")
        elapsed = time.perf_counter() - t0
        fluxes = {rid: float(val) for rid, val in sol.fluxes.items()}
        # For pFBA, primary objective value is the biomass/model objective flux; total_flux is L1 sum
        total_flux = float(sum(abs(v) for v in fluxes.values()))
        obj_val = float(sol.objective_value)
        if method == "pfba":
            # Re-extract original linear objective value from fluxes
            orig_coeffs = linear_reaction_coefficients(model)
            obj_val = float(sum(fluxes.get(r.id, 0.0) * float(c) for r, c in orig_coeffs.items()))
        return {
            "solver": active_solver,
            "method": method,
            "status": "optimal",
            "objective_value": obj_val,
            "total_flux": total_flux,
            "elapsed_s": round(elapsed, 4),
            "fluxes": fluxes,
        }


def op_run_fva(
    model: cobra.Model,
    *,
    reaction_ids: Optional[list[str]] = None,
    fraction_of_optimum: float = 1.0,
    loopless: Optional[str] = None,
    pfba_factor: Optional[float] = None,
    solver: str = "glpk",
    timeout_s: float = 300.0,
    progress_cb: ProgressCallback = None,
) -> dict[str, Any]:
    _check_objective_nonempty(model)
    active_solver = configure_solver(model, solver)
    if reaction_ids is not None:
        rxns = []
        for rid in reaction_ids:
            if rid not in model.reactions:
                raise CobraMCPError(ErrorCode.VALIDATION_UNKNOWN_ENTITY, f"Unknown reaction {rid!r} in FVA.")
            rxns.append(model.reactions.get_by_id(rid))
    else:
        rxns = list(model.reactions)

    t0 = time.perf_counter()
    rows: list[dict[str, Any]] = []
    chunk_size = 25 if len(rxns) > 50 else max(1, len(rxns))
    total = len(rxns)

    with model, solver_timeout_context(model, timeout_s):
        # Verify baseline feasibility first
        base_sol = model.optimize()
        require_optimal(base_sol, context="run_fva(baseline)")

        for start in range(0, total, chunk_size):
            chunk = rxns[start : start + chunk_size]
            try:
                df = flux_analysis.flux_variability_analysis(
                    model,
                    reaction_list=chunk,
                    loopless=loopless,
                    fraction_of_optimum=fraction_of_optimum,
                    pfba_factor=pfba_factor,
                    processes=1,
                )
            except Exception as exc:
                msg = str(exc).lower()
                if "time_limit" in msg:
                    raise CobraMCPError(ErrorCode.SOLVER_TIMEOUT, f"FVA timed out: {exc}") from exc
                if "infeasible" in msg:
                    raise CobraMCPError(ErrorCode.SOLVER_INFEASIBLE, f"FVA infeasible: {exc}") from exc
                raise CobraMCPError(ErrorCode.SOLVER_ERROR, f"FVA failed: {exc}") from exc

            for rid, row in df.iterrows():
                lo = float(row["minimum"])
                hi = float(row["maximum"])
                rows.append({"reaction_id": str(rid), "minimum": lo, "maximum": hi, "span": max(0.0, hi - lo)})
            if progress_cb is not None:
                done = min(total, start + len(chunk))
                progress_cb(float(done), float(total), f"FVA solved {done}/{total} reactions")

    elapsed = time.perf_counter() - t0
    tol = 1e-7
    blocked = sum(1 for r in rows if abs(r["minimum"]) <= tol and abs(r["maximum"]) <= tol)
    fixed = sum(1 for r in rows if r["span"] <= tol and not (abs(r["minimum"]) <= tol and abs(r["maximum"]) <= tol))
    flexible = len(rows) - blocked - fixed
    return {
        "solver": active_solver,
        "elapsed_s": round(elapsed, 4),
        "blocked_count": blocked,
        "fixed_count": fixed,
        "flexible_count": flexible,
        "rows": rows,
    }


def op_run_production_envelope(
    model: cobra.Model,
    *,
    reactions: list[str],
    objective: Optional[str] = None,
    carbon_sources: Optional[list[str]] = None,
    points: int = 20,
    solver: str = "glpk",
    timeout_s: float = 120.0,
) -> dict[str, Any]:
    for rid in reactions:
        if rid not in model.reactions:
            raise CobraMCPError(ErrorCode.VALIDATION_UNKNOWN_ENTITY, f"Unknown reaction {rid!r} in production envelope.")
    if objective and objective not in model.reactions:
        raise CobraMCPError(ErrorCode.VALIDATION_UNKNOWN_ENTITY, f"Unknown objective reaction {objective!r}.")
    if carbon_sources:
        for cid in carbon_sources:
            if cid not in model.reactions:
                raise CobraMCPError(ErrorCode.VALIDATION_UNKNOWN_ENTITY, f"Unknown carbon source {cid!r}.")

    active_solver = configure_solver(model, solver)
    t0 = time.perf_counter()
    with model, solver_timeout_context(model, timeout_s):
        base_sol = model.optimize()
        require_optimal(base_sol, context="run_production_envelope(baseline)")
        try:
            df = flux_analysis.production_envelope(
                model,
                reactions=reactions,
                objective=objective,
                carbon_sources=carbon_sources,
                points=points,
            )
        except Exception as exc:
            raise CobraMCPError(ErrorCode.SOLVER_ERROR, f"Production envelope failed: {exc}") from exc

    elapsed = time.perf_counter() - t0
    rows = []
    for rec in df.to_dict(orient="records"):
        clean = {k: (None if (isinstance(v, float) and math.isnan(v)) else float(v) if isinstance(v, (int, float, np.number)) else v) for k, v in rec.items()}
        rows.append(clean)
    return {
        "solver": active_solver,
        "elapsed_s": round(elapsed, 4),
        "rows": rows,
    }


def op_run_flux_sampling(
    model: cobra.Model,
    *,
    n_samples: int = 200,
    method: str = "optgp",
    thinning: int = 100,
    seed: int = 42,
    reaction_ids: Optional[list[str]] = None,
    solver: str = "glpk",
    timeout_s: float = 300.0,
    progress_cb: ProgressCallback = None,
) -> dict[str, Any]:
    if reaction_ids is not None:
        for rid in reaction_ids:
            if rid not in model.reactions:
                raise CobraMCPError(ErrorCode.VALIDATION_UNKNOWN_ENTITY, f"Unknown reaction {rid!r} in flux sampling.")
    active_solver = configure_solver(model, solver)
    t0 = time.perf_counter()
    with model, solver_timeout_context(model, timeout_s):
        base_sol = model.optimize()
        require_optimal(base_sol, context="run_flux_sampling(baseline)")
        if progress_cb is not None:
            progress_cb(0.0, float(n_samples), f"Initializing {method} sampler (seed={seed})")
        try:
            # Always processes=1 inside worker to prevent nested multiprocessing deadlocks on Windows
            df = sampling.sample(
                model,
                n=n_samples,
                method=method,
                thinning=thinning,
                processes=1,
                seed=seed,
            )
        except np.linalg.LinAlgError as exc:
            raise CobraMCPError(
                ErrorCode.SOLVER_NUMERICAL_INSTABILITY,
                f"Flux sampling failed due to numerical instability (SVD/nullspace): {exc}",
            ) from exc
        except Exception as exc:
            if "time_limit" in str(exc).lower():
                raise CobraMCPError(ErrorCode.SOLVER_TIMEOUT, f"Flux sampling timed out: {exc}") from exc
            raise CobraMCPError(ErrorCode.SOLVER_ERROR, f"Flux sampling failed: {exc}") from exc

    if progress_cb is not None:
        progress_cb(float(n_samples), float(n_samples), f"Collected {n_samples} flux samples")

    elapsed = time.perf_counter() - t0
    cols = reaction_ids if reaction_ids is not None else list(df.columns)
    stats: list[dict[str, Any]] = []
    for rid in cols:
        arr = df[rid].to_numpy(dtype=float)
        q25, med, q75 = np.percentile(arr, [25, 50, 75])
        stats.append(
            {
                "reaction_id": str(rid),
                "mean": float(np.mean(arr)),
                "std": float(np.std(arr)),
                "min": float(np.min(arr)),
                "q25": float(q25),
                "median": float(med),
                "q75": float(q75),
                "max": float(np.max(arr)),
            }
        )
    stats.sort(key=lambda s: s["std"], reverse=True)
    return {
        "solver": active_solver,
        "method": method,
        "n_samples": n_samples,
        "thinning": thinning,
        "seed": seed,
        "elapsed_s": round(elapsed, 4),
        "stats": stats,
    }


def op_run_moma_or_room(
    model: cobra.Model,
    *,
    reference_fluxes: dict[str, float],
    method: str = "moma",
    linear: bool = True,
    delta: float = 0.03,
    epsilon: float = 0.001,
    solver: str = "glpk",
    timeout_s: float = 60.0,
) -> dict[str, Any]:
    if method == "moma" and not linear:
        ensure_qp_available()
    active_solver = configure_solver(model, solver)
    ref_series = cobra.core.solution.pd.Series(reference_fluxes)
    ref_sol = cobra.Solution(objective_value=0.0, status="optimal", fluxes=ref_series)

    t0 = time.perf_counter()
    with model, solver_timeout_context(model, timeout_s):
        try:
            if method == "moma":
                sol = flux_analysis.moma(model, solution=ref_sol, linear=linear)
            else:
                sol = flux_analysis.room(model, solution=ref_sol, linear=linear, delta=delta, epsilon=epsilon)
        except cobra.exceptions.SolverNotFound as exc:
            raise CobraMCPError(ErrorCode.SOLVER_QP_UNAVAILABLE, str(exc)) from exc
        except Exception as exc:
            if "time_limit" in str(exc).lower():
                raise CobraMCPError(ErrorCode.SOLVER_TIMEOUT, f"{method.upper()} timed out: {exc}") from exc
            raise CobraMCPError(ErrorCode.SOLVER_ERROR, f"{method.upper()} failed: {exc}") from exc
        require_optimal(sol, context=f"run_moma_or_room({method}, linear={linear})")
        elapsed = time.perf_counter() - t0
        fluxes = {rid: float(val) for rid, val in sol.fluxes.items()}
        deltas = [
            {
                "reaction_id": rid,
                "flux": fluxes[rid],
                "ref_flux": float(reference_fluxes.get(rid, 0.0)),
                "delta": float(fluxes[rid] - reference_fluxes.get(rid, 0.0)),
            }
            for rid in fluxes
        ]
        deltas.sort(key=lambda d: abs(d["delta"]), reverse=True)
        return {
            "solver": active_solver,
            "method": method,
            "linear": linear,
            "status": "optimal",
            "objective_value": float(sol.objective_value),
            "elapsed_s": round(elapsed, 4),
            "fluxes": fluxes,
            "deltas": deltas,
        }


# ---------------------------------------------------------------------------
# 3. Deletion Screen (strict solver_status / outcome separation)
# ---------------------------------------------------------------------------

def op_run_deletion_screen(
    model: cobra.Model,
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
    progress_cb: ProgressCallback = None,
) -> dict[str, Any]:
    _check_objective_nonempty(model)
    if method == "moma":
        ensure_qp_available()
    active_solver = configure_solver(model, solver)

    collection = model.genes if target_type == "gene" else model.reactions
    if target_ids is not None:
        for tid in target_ids:
            if tid not in collection:
                raise CobraMCPError(
                    ErrorCode.VALIDATION_UNKNOWN_ENTITY,
                    f"Unknown {target_type} {tid!r} in deletion screen.",
                )
        targets = list(target_ids)
    else:
        if order == 2:
            raise CobraMCPError(
                ErrorCode.VALIDATION_SCHEMA_ERROR,
                "target_ids (<= 50 items) is required when order=2.",
            )
        targets = [x.id for x in collection]

    combos: list[tuple[str, ...]] = (
        [(t,) for t in targets] if order == 1 else list(itertools.combinations(targets, 2))
    )
    total = len(combos)
    t0 = time.perf_counter()

    with model, solver_timeout_context(model, timeout_s):
        wt_sol = model.optimize()
        require_optimal(wt_sol, context="run_deletion_screen(wildtype)")
        wt_growth = float(wt_sol.objective_value)
        if wt_growth <= 0.0:
            raise CobraMCPError(
                ErrorCode.MODEL_NO_OBJECTIVE,
                f"Wild-type baseline growth must be > 0 before deletion screening (got {wt_growth}).",
            )

        rows: list[dict[str, Any]] = []
        lethal_zero = 0
        lethal_inf = 0
        impaired = 0
        neutral = 0
        solver_failures = 0

        for idx, combo in enumerate(combos, 1):
            with model:
                for tid in combo:
                    if target_type == "gene":
                        model.genes.get_by_id(tid).knock_out()
                    else:
                        model.reactions.get_by_id(tid).knock_out()
                try:
                    if method == "fba":
                        sol = model.optimize()
                    elif method == "linear_moma":
                        sol = flux_analysis.moma(model, solution=wt_sol, linear=True)
                    elif method == "moma":
                        sol = flux_analysis.moma(model, solution=wt_sol, linear=False)
                    else:
                        sol = flux_analysis.room(model, solution=wt_sol)
                    st = normalize_solver_status(sol.status)
                except Exception as exc:
                    msg = str(exc).lower()
                    st = "time_limit" if "time_limit" in msg else "worker_error"
                    sol = None

            if st == "optimal" and sol is not None:
                growth = float(sol.objective_value)
                ratio = growth / wt_growth
                if growth <= growth_threshold:
                    outcome = "lethal"
                    lethal_zero += 1
                elif ratio < impaired_ratio:
                    outcome = "impaired"
                    impaired += 1
                else:
                    outcome = "neutral"
                    neutral += 1
                rows.append({"ids": list(combo), "solver_status": st, "outcome": outcome, "growth": growth, "growth_ratio": ratio})
            elif st == "infeasible":
                if treat_infeasible_as_lethal:
                    outcome = "lethal"
                    lethal_inf += 1
                else:
                    outcome = "solver_failure"
                    solver_failures += 1
                rows.append({"ids": list(combo), "solver_status": st, "outcome": outcome, "growth": None, "growth_ratio": None})
            else:
                # Never classify timeout/unbounded/numeric/worker_error/unknown as lethal!
                solver_failures += 1
                rows.append({"ids": list(combo), "solver_status": st, "outcome": "solver_failure", "growth": None, "growth_ratio": None})

            if progress_cb is not None and (idx % 25 == 0 or idx == total):
                progress_cb(float(idx), float(total), f"Screened {idx}/{total} {target_type} deletions")

    if total > 0 and solver_failures == total:
        raise CobraMCPError(
            ErrorCode.SOLVER_ERROR,
            f"All {total} deletion targets failed with non-optimal solver errors.",
            details={"solver_failure_count": solver_failures},
        )

    elapsed = time.perf_counter() - t0
    lethal_total = lethal_zero + lethal_inf

    # Rank impactful: lethal first, then impaired by ascending growth_ratio
    def _rank_key(r: dict[str, Any]) -> tuple[int, float]:
        if r["outcome"] == "lethal":
            return (0, r["growth_ratio"] if r["growth_ratio"] is not None else -1.0)
        if r["outcome"] == "impaired":
            return (1, r["growth_ratio"] if r["growth_ratio"] is not None else 1.0)
        if r["outcome"] == "neutral":
            return (2, r["growth_ratio"] if r["growth_ratio"] is not None else 1.0)
        return (3, 2.0)

    ranked = sorted(rows, key=_rank_key)
    return {
        "solver": active_solver,
        "target_type": target_type,
        "order": order,
        "method": method,
        "run_status": "completed_with_solver_failures" if solver_failures > 0 else "completed",
        "has_solver_failures": solver_failures > 0,
        "wildtype_growth": wt_growth,
        "growth_threshold": growth_threshold,
        "impaired_ratio": impaired_ratio,
        "treat_infeasible_as_lethal": treat_infeasible_as_lethal,
        "lethal_count": lethal_total,
        "lethal_zero_growth_count": lethal_zero,
        "lethal_infeasible_count": lethal_inf,
        "impaired_count": impaired,
        "neutral_count": neutral,
        "solver_failure_count": solver_failures,
        "elapsed_s": round(elapsed, 4),
        "rows": ranked,
    }


# ---------------------------------------------------------------------------
# 4. Model QC Report, Flux Run Comparison, & Counterfactual Diagnostics
# ---------------------------------------------------------------------------

def op_run_model_qc(
    model: cobra.Model,
    *,
    check_mass_charge_balance: bool = True,
    check_blocked_reactions: bool = True,
    check_dead_end_metabolites: bool = True,
    check_unbounded_without_objective: bool = True,
    zero_cutoff: float = 1e-7,
    solver: str = "glpk",
    timeout_s: float = 120.0,
) -> dict[str, Any]:
    active_solver = configure_solver(model, solver)
    t0 = time.perf_counter()

    imbalanced: list[dict[str, Any]] = []
    mass_imb_count = 0
    charge_imb_count = 0
    pseudo_excluded = 0
    if check_mass_charge_balance:
        for rxn in model.reactions:
            if rxn.boundary or _PSEUDO_RXN_RE.search(rxn.id):
                if not rxn.boundary:
                    pseudo_excluded += 1
                continue
            imb = rxn.check_mass_balance()
            clean_imb = {k: round(float(v), 8) for k, v in imb.items() if abs(float(v)) > zero_cutoff}
            if clean_imb:
                if "charge" in clean_imb:
                    charge_imb_count += 1
                if any(k != "charge" for k in clean_imb):
                    mass_imb_count += 1
                imbalanced.append({"reaction_id": rxn.id, "imbalance": clean_imb})

    dead_ends: list[str] = []
    if check_dead_end_metabolites:
        for met in model.metabolites:
            can_produce = False
            can_consume = False
            for rxn in met.reactions:
                coeff = rxn.metabolites[met]
                if (coeff > 0 and rxn.upper_bound > zero_cutoff) or (coeff < 0 and rxn.lower_bound < -zero_cutoff):
                    can_produce = True
                if (coeff < 0 and rxn.upper_bound > zero_cutoff) or (coeff > 0 and rxn.lower_bound < -zero_cutoff):
                    can_consume = True
            if not (can_produce and can_consume):
                dead_ends.append(met.id)
        dead_ends.sort()

    blocked: list[str] = []
    if check_blocked_reactions:
        with model, solver_timeout_context(model, timeout_s):
            blk = flux_analysis.find_blocked_reactions(model, zero_cutoff=zero_cutoff, processes=1)
            blocked = sorted(str(r) for r in blk)

    unbounded_no_obj: list[str] = []
    if check_unbounded_without_objective:
        with model, solver_timeout_context(model, timeout_s):
            # Close all nutrient uptakes (set exchange lower bounds >= 0) and check internal fluxes hitting bounds
            for ex in model.exchanges:
                if ex.lower_bound < 0:
                    ex.lower_bound = 0.0
            for rxn in model.reactions:
                if rxn.boundary:
                    continue
                if rxn.upper_bound >= 999.0 or rxn.lower_bound <= -999.0:
                    model.objective = rxn
                    model.objective_direction = "max"
                    sol_max = model.optimize()
                    if sol_max.status == "optimal" and sol_max.objective_value >= 999.0:
                        unbounded_no_obj.append(rxn.id)
                        continue
                    if rxn.lower_bound <= -999.0:
                        model.objective_direction = "min"
                        sol_min = model.optimize()
                        if sol_min.status == "optimal" and sol_min.objective_value <= -999.0:
                            unbounded_no_obj.append(rxn.id)
        unbounded_no_obj.sort()

    elapsed = time.perf_counter() - t0
    return {
        "solver": active_solver,
        "elapsed_s": round(elapsed, 4),
        "summary_counts": {
            "mass_imbalanced_internal": mass_imb_count,
            "charge_imbalanced_internal": charge_imb_count,
            "pseudo_reactions_excluded": pseudo_excluded,
            "blocked_reactions": len(blocked),
            "dead_end_metabolites": len(dead_ends),
            "unbounded_without_objective": len(unbounded_no_obj),
        },
        "mass_charge_imbalanced": imbalanced,
        "blocked_reactions": blocked,
        "dead_end_metabolites": dead_ends,
        "unbounded_without_objective": unbounded_no_obj,
    }


def op_compare_flux_runs(
    base_fluxes: dict[str, float],
    target_fluxes: dict[str, float],
    base_obj: float,
    target_obj: float,
    *,
    min_abs_delta: float = 1e-6,
) -> dict[str, Any]:
    all_ids = sorted(set(base_fluxes) | set(target_fluxes))
    deltas: list[dict[str, Any]] = []
    l1 = 0.0
    l2_sq = 0.0
    dot = 0.0
    norm_b_sq = 0.0
    norm_t_sq = 0.0
    activated = 0
    deactivated = 0
    sign_flipped = 0
    zero_tol = 1e-7

    for rid in all_ids:
        in_b = rid in base_fluxes
        in_t = rid in target_fluxes
        bf = float(base_fluxes[rid]) if in_b else 0.0
        tf = float(target_fluxes[rid]) if in_t else 0.0
        diff = tf - bf
        ad = abs(diff)
        l1 += ad
        l2_sq += diff * diff
        dot += bf * tf
        norm_b_sq += bf * bf
        norm_t_sq += tf * tf

        if ad < min_abs_delta:
            continue
        if not in_b:
            sc = "added_in_target"
            activated += 1
        elif not in_t:
            sc = "removed_in_target"
            deactivated += 1
        elif abs(bf) <= zero_tol and abs(tf) > zero_tol:
            sc = "activated"
            activated += 1
        elif abs(bf) > zero_tol and abs(tf) <= zero_tol:
            sc = "deactivated"
            deactivated += 1
        elif (bf > zero_tol and tf < -zero_tol) or (bf < -zero_tol and tf > zero_tol):
            sc = "sign_flipped"
            sign_flipped += 1
        else:
            sc = "changed"

        deltas.append(
            {
                "reaction_id": rid,
                "base_flux": float(base_fluxes[rid]) if in_b else None,
                "target_flux": float(target_fluxes[rid]) if in_t else None,
                "delta_flux": diff,
                "abs_delta": ad,
                "status_change": sc,
            }
        )

    deltas.sort(key=lambda d: d["abs_delta"], reverse=True)
    denom = math.sqrt(norm_b_sq) * math.sqrt(norm_t_sq)
    cosine = float(dot / denom) if denom > 1e-12 else None
    return {
        "objective_delta": float(target_obj - base_obj),
        "l1_distance": float(l1),
        "l2_distance": float(math.sqrt(l2_sq)),
        "cosine_similarity": cosine,
        "activated_count": activated,
        "deactivated_count": deactivated,
        "sign_flipped_count": sign_flipped,
        "deltas": deltas,
    }


def op_diagnose_and_verify_fixes(
    base_model: cobra.Model,
    *,
    diagnosis_mode: str = "auto",
    min_restored_objective: float = 1e-6,
    max_candidates: int = 10,
    solver: str = "glpk",
    timeout_s: float = 120.0,
) -> dict[str, Any]:
    """Diagnose infeasible/unbounded/zero_growth and verify every candidate fix via fork+re-solve."""
    active_solver = configure_solver(base_model, solver)
    t0 = time.perf_counter()

    with base_model, solver_timeout_context(base_model, timeout_s):
        base_sol = base_model.optimize()
        base_status = normalize_solver_status(base_sol.status)
        base_obj = float(base_sol.objective_value) if base_status == "optimal" else None

    if diagnosis_mode == "auto":
        if base_status == "infeasible":
            mode = "infeasible"
        elif base_status == "unbounded":
            mode = "unbounded"
        elif base_status == "optimal" and (base_obj is None or base_obj <= min_restored_objective):
            mode = "zero_growth"
        else:
            return {
                "solver": active_solver,
                "detected_mode": "healthy",
                "baseline_status": base_status,
                "baseline_objective": base_obj,
                "elapsed_s": round(time.perf_counter() - t0, 4),
                "verified_fixes": [],
                "all_trials": [],
                "best_fixed_model": None,
            }
    else:
        mode = diagnosis_mode

    # Build candidate patches: list of (description, edit_kwargs, perturbation_cost)
    candidates: list[tuple[str, dict[str, Any], float]] = []

    if mode == "infeasible":
        # Candidate A: relax individual non-zero forced lower bounds (e.g., ATPM)
        forced = [r for r in base_model.reactions if r.lower_bound > 1e-9]
        forced.sort(key=lambda r: r.lower_bound, reverse=True)
        for r in forced[: max_candidates - 2]:
            candidates.append(
                (
                    f"Relax forced lower_bound of {r.id} from {r.lower_bound} to 0.0",
                    {"bounds": [{"reaction_id": r.id, "lower_bound": 0.0, "upper_bound": float(r.upper_bound)}]},
                    1.0,
                )
            )
        # Candidate B: relax all forced lower bounds together
        if len(forced) > 1:
            candidates.append(
                (
                    f"Relax all {len(forced)} forced positive lower bounds to 0.0",
                    {"bounds": [{"reaction_id": r.id, "lower_bound": 0.0, "upper_bound": float(r.upper_bound)} for r in forced]},
                    float(len(forced)),
                )
            )
        # Candidate C: open closed exchange uptakes
        closed_ex = [ex for ex in base_model.exchanges if ex.lower_bound >= 0.0]
        if closed_ex:
            candidates.append(
                (
                    f"Open {len(closed_ex)} closed exchange uptakes to 10.0 mmol/gDW/h",
                    {"medium": {"mode": "patch", "exchanges": {ex.id: 10.0 for ex in closed_ex[:150]}}},
                    float(len(closed_ex)),
                )
            )

    elif mode == "unbounded":
        extreme = [r for r in base_model.reactions if abs(r.lower_bound) > 1e4 or abs(r.upper_bound) > 1e4 or not math.isfinite(r.lower_bound) or not math.isfinite(r.upper_bound)]
        if extreme:
            candidates.append(
                (
                    f"Clamp {len(extreme)} extreme/infinite bounds to [-1000.0, 1000.0]",
                    {
                        "bounds": [
                            {
                                "reaction_id": r.id,
                                "lower_bound": max(-1000.0, min(1000.0, float(r.lower_bound))) if math.isfinite(r.lower_bound) else -1000.0,
                                "upper_bound": max(-1000.0, min(1000.0, float(r.upper_bound))) if math.isfinite(r.upper_bound) else 1000.0,
                            }
                            for r in extreme[:200]
                        ]
                    },
                    float(len(extreme)),
                )
            )
        open_ex = [ex for ex in base_model.exchanges if ex.lower_bound < -100.0]
        if open_ex:
            candidates.append(
                (
                    f"Cap {len(open_ex)} wide exchange uptakes at 20.0 mmol/gDW/h",
                    {"medium": {"mode": "patch", "exchanges": {ex.id: 20.0 for ex in open_ex[:150]}}},
                    float(len(open_ex)),
                )
            )

    elif mode == "zero_growth":
        closed_ex = [ex for ex in base_model.exchanges if ex.lower_bound >= 0.0]
        # Try common essential nutrients individually first
        priority_tokens = ("glc", "o2", "nh4", "pi", "so4", "h2o", "h_e", "co2")
        prioritized = sorted(
            closed_ex,
            key=lambda ex: (0 if any(tok in ex.id.lower() for tok in priority_tokens) else 1, ex.id),
        )
        for ex in prioritized[: max(1, max_candidates - 2)]:
            candidates.append(
                (
                    f"Enable uptake on closed exchange {ex.id} (10.0 mmol/gDW/h)",
                    {"medium": {"mode": "patch", "exchanges": {ex.id: 10.0}}},
                    1.0,
                )
            )
        if len(closed_ex) > 1:
            candidates.append(
                (
                    f"Open all {min(len(closed_ex), 150)} closed exchanges to 10.0 mmol/gDW/h",
                    {"medium": {"mode": "patch", "exchanges": {ex.id: 10.0 for ex in closed_ex[:150]}}},
                    float(min(len(closed_ex), 150)),
                )
            )

    # Counterfactual verification loop: apply each candidate to a forked copy and re-solve!
    all_trials: list[dict[str, Any]] = []
    verified_fixes: list[dict[str, Any]] = []
    best_fixed_model: Optional[cobra.Model] = None
    best_edit_kwargs: Optional[dict[str, Any]] = None
    best_score: tuple[float, float] = (float("inf"), -1.0)

    for desc, edit_kwargs, cost in candidates[:max_candidates]:
        try:
            forked, _ = apply_batch_edits(base_model, **edit_kwargs)
            configure_solver(forked, active_solver)
            with solver_timeout_context(forked, min(timeout_s, 15.0)):
                sol = forked.optimize()
            st = normalize_solver_status(sol.status)
            obj = float(sol.objective_value) if st == "optimal" else None
            ok = st == "optimal" and obj is not None and obj >= min_restored_objective
        except Exception as exc:
            st = "worker_error"
            obj = None
            ok = False
            desc = f"{desc} (trial error: {exc})"
            forked = None

        trial = {
            "description": desc,
            "edit_patch": edit_kwargs,
            "perturbation_cost": cost,
            "new_status": st,
            "new_objective_value": obj,
            "verified": ok,
        }
        all_trials.append(trial)
        if ok and forked is not None and obj is not None:
            verified_fixes.append(trial)
            score = (cost, -obj)
            if score < best_score:
                best_score = score
                best_fixed_model = forked
                best_edit_kwargs = edit_kwargs

    verified_fixes.sort(key=lambda x: (x["perturbation_cost"], -(x["new_objective_value"] or 0.0)))
    return {
        "solver": active_solver,
        "detected_mode": mode,
        "baseline_status": base_status,
        "baseline_objective": base_obj,
        "elapsed_s": round(time.perf_counter() - t0, 4),
        "verified_fixes": verified_fixes,
        "all_trials": all_trials,
        "best_fixed_model": best_fixed_model,
        "best_edit_kwargs": best_edit_kwargs,
    }
