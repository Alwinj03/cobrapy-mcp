"""Standalone, runnable, commented COBRApy replay script generator (zero pickle).

Supports both revision-level replay (`script://{revision_id}/replay.py`) and all 9 run types
(`script://{run_id}/replay.py`):
  1. run_fba
  2. run_fva
  3. run_production_envelope
  4. run_flux_sampling
  5. run_moma_or_room
  6. run_deletion_screen
  7. run_model_qc
  8. compare_flux_runs
  9. diagnose_and_verify_fixes
"""

from __future__ import annotations

import json
from typing import Optional

from cobra_mcp.store.revision_store import RevisionEntry, RevisionStore
from cobra_mcp.store.run_store import RunEntry, RunStore


def _emit_lineage_function(fn_name: str, lineage: list[RevisionEntry]) -> list[str]:
    """Emit a self-contained Python helper that reconstructs a revision from root + edits."""
    root = lineage[0]
    lines: list[str] = [
        f"def {fn_name}() -> cobra.Model:",
        f'    """Reconstruct revision {lineage[-1].revision_id} from its stored lineage."""',
    ]
    if root.source.startswith("bundled:"):
        bname = root.source.split(":", 1)[1]
        lines.append(f"    # Load offline bundled COBRApy model '{bname}'")
        lines.append(f"    model = cobra.io.load_model({bname!r}, repositories=[Cobrapy()])")
    else:
        # Embed canonical COBRA JSON string directly so the replay script is 100% standalone & offline
        lines.append(f"    # Hydrate root revision {root.revision_id} from embedded COBRA JSON (zero pickle)")
        lines.append(f"    model = cobra.io.from_json({root.model_json!r})")

    for step_idx, entry in enumerate(lineage[1:], 1):
        op = entry.op_record
        # User-provided edit comments are metadata, never executable source. Keep generated
        # comments static so newlines or quotes in a comment cannot escape into Python code.
        lines.append(f"    # Apply recorded edit step {step_idx}")
        if op.get("remove_reactions"):
            lines.append(f"    model.remove_reactions([model.reactions.get_by_id(rid) for rid in {op['remove_reactions']!r}])")
        for add_spec in op.get("add_reactions") or []:
            rid = add_spec["id"]
            lines.append(f"    _rxn = cobra.Reaction({rid!r}, name={add_spec.get('name', '')!r}, subsystem={add_spec.get('subsystem', '')!r})")
            if add_spec.get("formula"):
                lines.append(f"    # Parse formula: {add_spec['formula']!r}")
                lines.append(f"    _rxn.build_reaction_from_string({add_spec['formula']!r})")
            elif add_spec.get("stoichiometry"):
                lines.append(f"    _mets = {{}}")
                for mid, coeff in add_spec["stoichiometry"].items():
                    comp = mid.rsplit("_", 1)[1] if "_" in mid else "c"
                    lines.append(
                        f"    _mets[model.metabolites.get_by_id({mid!r}) if {mid!r} in model.metabolites else cobra.Metabolite({mid!r}, compartment={comp!r})] = {float(coeff)!r}"
                    )
                lines.append("    _rxn.add_metabolites(_mets)")
            if add_spec.get("lower_bound") is not None:
                lines.append(f"    _rxn.lower_bound = {float(add_spec['lower_bound'])!r}")
            if add_spec.get("upper_bound") is not None:
                lines.append(f"    _rxn.upper_bound = {float(add_spec['upper_bound'])!r}")
            if add_spec.get("gene_reaction_rule"):
                lines.append(f"    _rxn.gene_reaction_rule = {add_spec['gene_reaction_rule']!r}")
            lines.append("    model.add_reactions([_rxn])")
        for b in op.get("bounds") or []:
            rid = b["reaction_id"]
            if b.get("lower_bound") is not None:
                lines.append(f"    model.reactions.get_by_id({rid!r}).lower_bound = {float(b['lower_bound'])!r}")
            if b.get("upper_bound") is not None:
                lines.append(f"    model.reactions.get_by_id({rid!r}).upper_bound = {float(b['upper_bound'])!r}")
        if op.get("medium"):
            med = op["medium"]
            mode = med.get("mode", "patch")
            ex = med.get("exchanges", {})
            lines.append(f"    # Update medium (mode={mode!r}; positive uptake magnitudes)")
            if mode == "patch":
                lines.append("    _med = dict(model.medium)")
                lines.append(f"    _med.update({ex!r})")
                lines.append("    model.medium = _med")
            else:
                lines.append(f"    model.medium = {ex!r}")
        for gid in op.get("knockout_genes") or []:
            lines.append(f"    model.genes.get_by_id({gid!r}).knock_out()")
        for rid in op.get("knockout_reactions") or []:
            lines.append(f"    model.reactions.get_by_id({rid!r}).knock_out()")
        if op.get("objective"):
            obj = op["objective"]
            coeffs = obj.get("coefficients", {})
            direction = obj.get("direction", "max")
            lines.append(f"    model.objective = {{model.reactions.get_by_id(k): float(v) for k, v in {coeffs!r}.items()}}")
            lines.append(f"    model.objective_direction = {direction!r}")

    lines.append("    return model")
    return lines


def generate_revision_script(revision_store: RevisionStore, revision_id: str) -> str:
    """Generate a standalone, runnable, commented COBRApy script for revision_id."""
    lineage = revision_store.get_lineage(revision_id)
    target = lineage[-1]
    lines: list[str] = [
        "#!/usr/bin/env python3",
        f'"""Standalone COBRApy replay script for revision {target.revision_id}.',
        f"Target SHA-256: {target.sha256}",
        'Generated by cobra-mcp (zero pickle)."""',
        "",
        "import json",
        "import cobra",
        "from cobra.io.web.cobrapy_repository import Cobrapy",
        "",
    ]
    lines.extend(_emit_lineage_function("build_model", lineage))
    lines.extend(
        [
            "",
            "if __name__ == '__main__':",
            "    # Build model and print structural summary",
            "    model = build_model()",
            "    print(json.dumps({",
            "        'model_id': model.id,",
            "        'reactions': len(model.reactions),",
            "        'metabolites': len(model.metabolites),",
            "        'genes': len(model.genes),",
            "        'objective_direction': model.objective_direction,",
            "    }, indent=2))",
            "",
        ]
    )
    return "\n".join(lines)


def generate_run_script(
    revision_store: RevisionStore,
    run_store: RunStore,
    run_id: str,
) -> str:
    """Generate a standalone, runnable, commented COBRApy script reproducing any of the 9 run types."""
    run = run_store.get(run_id)
    lineage = revision_store.get_lineage(run.revision_id)
    params = run.parameters
    rt = run.run_type

    lines: list[str] = [
        "#!/usr/bin/env python3",
        f'"""Standalone COBRApy replay script for run {run.run_id} (type={rt}).',
        f"Model revision: {run.revision_id} | Solver: {run.solver} | Seed: {run.seed}",
        f"Recorded COBRApy: {run.cobra_version} | Optlang: {run.optlang_version}",
        'Generated by cobra-mcp (zero pickle)."""',
        "",
        "import json",
        "import math",
        "import cobra",
        "from cobra import flux_analysis, sampling",
        "from cobra.io.web.cobrapy_repository import Cobrapy",
        "",
    ]
    lines.extend(_emit_lineage_function("build_model", lineage))

    # For compare_flux_runs or run_moma_or_room with a separate reference revision, emit second builder
    if rt == "compare_flux_runs":
        base_run = run_store.get(params["base_run_id"])
        targ_run = run_store.get(params["target_run_id"])
        lines.append("")
        lines.extend(_emit_lineage_function("build_base_model", revision_store.get_lineage(base_run.revision_id)))
        lines.append("")
        lines.extend(_emit_lineage_function("build_target_model", revision_store.get_lineage(targ_run.revision_id)))
    elif rt == "run_moma_or_room" and params.get("reference_revision_id"):
        ref_rev = params["reference_revision_id"]
        lines.append("")
        lines.extend(_emit_lineage_function("build_reference_model", revision_store.get_lineage(ref_rev)))

    lines.append("")
    lines.append("def run_analysis() -> dict:")
    lines.append(f"    # Configure solver ({run.solver!r}) and execute {rt} with explicit status verification")

    if rt == "run_fba":
        method = params.get("method", "fba")
        frac = params.get("fraction_of_optimum", 1.0)
        lines.extend(
            [
                "    from cobra.util.solver import linear_reaction_coefficients",
                "    model = build_model()",
                f"    model.solver = {run.solver!r}",
                "    orig_coeffs = {r.id: float(c) for r, c in linear_reaction_coefficients(model).items()}",
                f"    sol = flux_analysis.pfba(model, fraction_of_optimum={frac!r}) if {method!r} == 'pfba' else model.optimize()",
                "    # Explicit solver-status check: never accept non-optimal objective values",
                "    assert sol.status == 'optimal', f'Non-optimal status: {sol.status}'",
                f"    obj_val = float(sum(float(sol.fluxes.get(rid, 0.0)) * c for rid, c in orig_coeffs.items())) if {method!r} == 'pfba' else float(sol.objective_value)",
                "    return {'run_type': 'run_fba', 'status': sol.status, 'objective_value': obj_val, 'total_flux': float(sol.fluxes.abs().sum())}",
            ]
        )
    elif rt == "run_fva":
        lines.extend(
            [
                "    model = build_model()",
                f"    model.solver = {run.solver!r}",
                f"    rxn_ids = {params.get('reaction_ids')!r}",
                f"    df = flux_analysis.flux_variability_analysis(model, reaction_list=rxn_ids, loopless={params.get('loopless')!r}, fraction_of_optimum={params.get('fraction_of_optimum', 1.0)!r}, pfba_factor={params.get('pfba_factor')!r}, processes=1)",
                "    return {'run_type': 'run_fva', 'rows': len(df), 'intervals': {str(k): [float(r['minimum']), float(r['maximum'])] for k, r in df.iterrows()}}",
            ]
        )
    elif rt == "run_production_envelope":
        lines.extend(
            [
                "    model = build_model()",
                f"    model.solver = {run.solver!r}",
                f"    df = flux_analysis.production_envelope(model, reactions={params.get('reactions')!r}, objective={params.get('objective')!r}, carbon_sources={params.get('carbon_sources')!r}, points={params.get('points', 20)!r})",
                "    return {'run_type': 'run_production_envelope', 'rows': len(df)}",
            ]
        )
    elif rt == "run_flux_sampling":
        lines.extend(
            [
                "    model = build_model()",
                f"    model.solver = {run.solver!r}",
                f"    # Explicit RNG seed={params.get('seed', 42)!r} for reproducibility on pinned numpy/cobra/OS",
                f"    df = sampling.sample(model, n={params.get('n_samples', 200)!r}, method={params.get('method', 'optgp')!r}, thinning={params.get('thinning', 100)!r}, processes=1, seed={params.get('seed', 42)!r})",
                "    return {'run_type': 'run_flux_sampling', 'n_samples': len(df), 'n_reactions': len(df.columns)}",
            ]
        )
    elif rt == "run_moma_or_room":
        method = params.get("method", "moma")
        linear = params.get("linear", True)
        lines.extend(
            [
                "    model = build_model()",
                f"    model.solver = {run.solver!r}",
                "    ref_model = build_reference_model() if 'build_reference_model' in globals() else build_model()",
                f"    ref_model.solver = {run.solver!r}",
                "    ref_sol = flux_analysis.pfba(ref_model)",
                "    assert ref_sol.status == 'optimal', f'Reference solve failed: {ref_sol.status}'",
                f"    sol = flux_analysis.moma(model, solution=ref_sol, linear={linear!r}) if {method!r} == 'moma' else flux_analysis.room(model, solution=ref_sol, linear={linear!r})",
                "    assert sol.status == 'optimal', f'MOMA/ROOM failed: {sol.status}'",
                "    return {'run_type': 'run_moma_or_room', 'status': sol.status, 'objective_value': float(sol.objective_value)}",
            ]
        )
    elif rt == "run_deletion_screen":
        lines.extend(
            [
                "    import itertools",
                "    model = build_model()",
                f"    model.solver = {run.solver!r}",
                "    wt = model.optimize()",
                "    assert wt.status == 'optimal' and wt.objective_value > 0, 'Wild-type baseline must be optimal'",
                f"    target_type = {params.get('target_type', 'gene')!r}",
                f"    order = {params.get('order', 1)!r}",
                f"    target_ids = {params.get('target_ids')!r} or [x.id for x in (model.genes if target_type == 'gene' else model.reactions)]",
                f"    growth_threshold = {params.get('growth_threshold', 1e-6)!r}",
                f"    impaired_ratio = {params.get('impaired_ratio', 0.95)!r}",
                f"    treat_infeasible_as_lethal = {params.get('treat_infeasible_as_lethal', True)!r}",
                "    combos = [(t,) for t in target_ids] if order == 1 else list(itertools.combinations(target_ids, 2))",
                "    counts = {'lethal_zero_growth': 0, 'lethal_infeasible': 0, 'impaired': 0, 'neutral': 0, 'solver_failure': 0}",
                "    for combo in combos:",
                "        with model:",
                "            for tid in combo:",
                "                (model.genes if target_type == 'gene' else model.reactions).get_by_id(tid).knock_out()",
                "            sol = model.optimize()",
                "            if sol.status == 'optimal':",
                "                if sol.objective_value <= growth_threshold: counts['lethal_zero_growth'] += 1",
                "                elif (sol.objective_value / wt.objective_value) < impaired_ratio: counts['impaired'] += 1",
                "                else: counts['neutral'] += 1",
                "            elif sol.status == 'infeasible':",
                "                counts['lethal_infeasible' if treat_infeasible_as_lethal else 'solver_failure'] += 1",
                "            else:",
                "                # Never classify timeout/unbounded/numeric/unknown as lethal",
                "                counts['solver_failure'] += 1",
                "    return {'run_type': 'run_deletion_screen', 'wildtype_growth': float(wt.objective_value), 'counts': counts}",
            ]
        )
    elif rt == "run_model_qc":
        lines.extend(
            [
                "    model = build_model()",
                f"    model.solver = {run.solver!r}",
                f"    blocked = flux_analysis.find_blocked_reactions(model, zero_cutoff={params.get('zero_cutoff', 1e-7)!r}, processes=1)",
                "    return {'run_type': 'run_model_qc', 'blocked_reactions': len(blocked)}",
            ]
        )
    elif rt == "compare_flux_runs":
        base_run = run_store.get(params["base_run_id"])
        targ_run = run_store.get(params["target_run_id"])
        bm = base_run.parameters.get("method", "fba")
        tm = targ_run.parameters.get("method", "fba")
        t_linear = bool(targ_run.parameters.get("linear", True))
        lines.extend(
            [
                "    # Reconstruct and solve both source models to reproduce compare_flux_runs",
                "    from cobra.util.solver import linear_reaction_coefficients",
                "    def _primary_obj(m, sol, is_pfba):",
                "        if not is_pfba: return float(sol.objective_value)",
                "        return float(sum(float(sol.fluxes[r.id]) * float(c) for r, c in linear_reaction_coefficients(m).items()))",
                "    base_model = build_base_model()",
                f"    base_model.solver = {base_run.solver!r}",
                f"    base_sol = flux_analysis.pfba(base_model) if {bm!r} == 'pfba' else base_model.optimize()",
                "    assert base_sol.status == 'optimal'",
                f"    base_obj = _primary_obj(base_model, base_sol, {bm!r} == 'pfba')",
                "    target_model = build_target_model()",
                f"    target_model.solver = {targ_run.solver!r}",
            ]
        )
        if targ_run.run_type == "run_moma_or_room":
            lines.extend(
                [
                    f"    target_sol = flux_analysis.moma(target_model, solution=base_sol, linear={t_linear!r}) if {tm!r} == 'moma' else flux_analysis.room(target_model, solution=base_sol, linear={t_linear!r})",
                    "    assert target_sol.status == 'optimal'",
                    "    target_obj = float(target_sol.objective_value)",
                ]
            )
        else:
            lines.extend(
                [
                    f"    target_sol = flux_analysis.pfba(target_model) if {tm!r} == 'pfba' else target_model.optimize()",
                    "    assert target_sol.status == 'optimal'",
                    f"    target_obj = _primary_obj(target_model, target_sol, {tm!r} == 'pfba')",
                ]
            )
        lines.extend(
            [
                "    obj_delta = float(target_obj - base_obj)",
                "    return {'run_type': 'compare_flux_runs', 'objective_delta': obj_delta}",
            ]
        )
    elif rt == "diagnose_and_verify_fixes":
        trials = run.artifacts.get("all_trials", [])
        lines.extend(
            [
                "    model = build_model()",
                f"    model.solver = {run.solver!r}",
                "    base_sol = model.optimize()",
                f"    # Replay recorded counterfactual candidate trials ({len(trials)} trials)",
                f"    trials = {trials!r}",
                "    verified_count = sum(1 for t in trials if t.get('verified'))",
                "    return {'run_type': 'diagnose_and_verify_fixes', 'baseline_status': base_sol.status, 'verified_fixes_count': verified_count}",
            ]
        )
    else:
        lines.append(f"    return {{'run_type': {rt!r}}}")

    lines.extend(
        [
            "",
            "if __name__ == '__main__':",
            "    result = run_analysis()",
            "    print(json.dumps(result, indent=2))",
            "",
        ]
    )
    return "\n".join(lines)
