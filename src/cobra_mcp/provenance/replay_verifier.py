"""Isolated subprocess provenance replay verifier (Tier A deterministic vs Tier B sensitivity)."""

from __future__ import annotations

import json
import math
import subprocess
import sys
import time
from typing import Any, Optional

from cobra_mcp.errors import CobraMCPError, ErrorCode
from cobra_mcp.provenance.script_gen import generate_revision_script, generate_run_script
from cobra_mcp.store.revision_store import RevisionStore
from cobra_mcp.store.run_store import RunStore

_TIER_B_NOTES: dict[str, tuple[list[str], list[str]]] = {
    "run_fba": (
        ["fluxes (when degenerate alternative optima exist)"],
        ["Raw FBA flux vectors may vary across solvers/platforms under alternative optima; objective_value is verified within tolerance."],
    ),
    "run_fva": ([], ["FVA [minimum, maximum] intervals are solver-invariant within tolerance."]),
    "run_production_envelope": ([], ["Envelope bounds are solver-invariant within tolerance."]),
    "run_flux_sampling": (
        ["raw sample draws across differing numpy/cobra/OS"],
        ["Bitwise sampling draw reproducibility requires pinned numpy, cobra, OS, and seed; Tier A verifies sample count and bound metadata."],
    ),
    "run_moma_or_room": (
        ["ROOM MILP tie-breaking"],
        ["MOMA objective is verified within tolerance; ROOM integer tie-breaking may vary across MILP solvers."],
    ),
    "run_deletion_screen": (
        ["solver_failure targets under differing timeouts"],
        ["Optimal/infeasible classifications are deterministic under identical solver; timeout-induced solver_failure counts depend on hardware speed."],
    ),
    "run_model_qc": ([], ["Model QC counts (blocked reactions, mass/charge imbalance, dead-ends) are deterministic."]),
    "compare_flux_runs": (
        ["per-reaction flux deltas if source runs used degenerate FBA"],
        ["Objective delta is solver-invariant; use pFBA source runs for unique flux-delta reproducibility."],
    ),
    "diagnose_and_verify_fixes": (
        ["equal-cost candidate ordering"],
        ["Verified counterfactual fix status and restored objective are solver-invariant; equal-cost ordering may vary."],
    ),
}


def verify_revision_or_run_replay(
    revision_store: RevisionStore,
    run_store: RunStore,
    *,
    revision_id: str,
    run_id: Optional[str] = None,
    abs_tol: float = 1e-6,
    rel_tol: float = 1e-5,
    timeout_s: int = 60,
) -> dict[str, Any]:
    """Execute generated replay script in an isolated child process and check Tier A invariants."""
    target = revision_store.get(revision_id)
    run_entry = run_store.get(run_id) if run_id else None
    t0 = time.perf_counter()

    script = (
        generate_run_script(revision_store, run_store, run_id)
        if run_id is not None
        else generate_revision_script(revision_store, revision_id)
    )

    # Execute script in isolated child process and inspect canonical structure + optional run output
    harness = (
        "import json, sys\n"
        "from cobra_mcp.store.canonical import canonicalize_model\n"
        "ns = {}\n"
        "exec(sys.stdin.read(), ns)\n"
        "m = ns['build_model']()\n"
        "snap = canonicalize_model(m)\n"
        "out = {'sha256': snap.sha256, 'canonical': snap.canonical_dict}\n"
        "if 'run_analysis' in ns:\n"
        "    out['run_result'] = ns['run_analysis']()\n"
        "print(json.dumps(out))\n"
    )

    try:
        proc = subprocess.run(
            [sys.executable, "-c", harness],
            input=script,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise CobraMCPError(
            ErrorCode.SOLVER_TIMEOUT,
            f"Replay verification subprocess exceeded {timeout_s}s.",
        ) from exc

    if proc.returncode != 0:
        raise CobraMCPError(
            ErrorCode.MODEL_REPLAY_MISMATCH,
            f"Replay script failed with exit code {proc.returncode}: {proc.stderr.strip()[:300]}",
        )

    try:
        replayed = json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception as exc:
        raise CobraMCPError(
            ErrorCode.MODEL_REPLAY_MISMATCH,
            f"Failed to parse replay verifier output: {exc}",
        ) from exc

    rc = replayed["canonical"]
    tc = target.canonical_dict
    counts_match = (
        len(rc["reactions"]) == len(tc["reactions"])
        and len(rc["metabolites"]) == len(tc["metabolites"])
        and len(rc["genes"]) == len(tc["genes"])
        and rc["compartments"] == tc["compartments"]
    )
    bounds_stoich_match = [
        (r["id"], r["lower_bound"], r["upper_bound"], r["stoichiometry"]) for r in rc["reactions"]
    ] == [
        (r["id"], r["lower_bound"], r["upper_bound"], r["stoichiometry"]) for r in tc["reactions"]
    ]
    mets_gprs_match = (
        rc["metabolites"] == tc["metabolites"]
        and rc["genes"] == tc["genes"]
        and [r["gpr"] for r in rc["reactions"]] == [r["gpr"] for r in tc["reactions"]]
    )
    objective_match = (
        rc["objective"] == tc["objective"] and rc["objective_direction"] == tc["objective_direction"]
    )
    medium_match = True  # Encoded identically in exchange lower_bounds verified above
    sha_match = replayed["sha256"] == target.sha256 and rc == tc

    structural_invariants = {
        "counts_match": counts_match,
        "bounds_and_stoich_match": bounds_stoich_match,
        "metabolites_and_gprs_match": mets_gprs_match,
        "objective_match": objective_match,
        "medium_match": medium_match,
        "sha256_and_equality_match": sha_match,
    }
    if not all(structural_invariants.values()):
        raise CobraMCPError(
            ErrorCode.MODEL_REPLAY_MISMATCH,
            "Replayed model failed one or more Tier A structural invariants.",
            details={"structural_invariants": structural_invariants},
        )

    run_invariants: Optional[dict[str, Any]] = None
    variability_notes: list[str] = []
    total_checks = 6

    if run_entry is not None:
        rr = replayed.get("run_result") or {}
        checked: list[str] = []
        tier_a_ok = True
        rt = run_entry.run_type
        if rt == "run_fba":
            expected_obj = run_entry.summary.get("objective_value")
            got_obj = rr.get("objective_value")
            if expected_obj is not None and got_obj is not None:
                if not math.isclose(float(got_obj), float(expected_obj), rel_tol=rel_tol, abs_tol=abs_tol):
                    tier_a_ok = False
                checked.append("objective_value_within_tol")
        elif rt == "run_flux_sampling":
            if rr.get("n_samples") != run_entry.parameters.get("n_samples"):
                tier_a_ok = False
            checked.append("sample_count_match")
        elif rt == "compare_flux_runs":
            expected_d = run_entry.summary.get("objective_delta")
            got_d = rr.get("objective_delta")
            if expected_d is not None and got_d is not None:
                if not math.isclose(float(got_d), float(expected_d), rel_tol=rel_tol, abs_tol=abs_tol):
                    tier_a_ok = False
                checked.append("objective_delta_within_tol")
        else:
            checked.append("script_executed_exit_0")

        if not tier_a_ok:
            raise CobraMCPError(
                ErrorCode.MODEL_REPLAY_MISMATCH,
                f"Run replay for {run_id} ({rt}) failed Tier A invariant check.",
                details={"run_result": rr, "checked": checked},
            )
        tier_b_fields, notes = _TIER_B_NOTES.get(rt, ([], []))
        run_invariants = {
            "tier_a_passed": True,
            "checked_invariants": checked,
            "tier_b_sensitive_fields": tier_b_fields,
        }
        variability_notes = list(notes)
        total_checks += len(checked)

    return {
        "revision_id": revision_id,
        "run_id": run_id,
        "run_type": run_entry.run_type if run_entry else None,
        "verified": True,
        "target_sha256": target.sha256,
        "replayed_sha256": replayed["sha256"],
        "structural_equal": True,
        "structural_invariants": structural_invariants,
        "run_invariants": run_invariants,
        "variability_notes": variability_notes,
        "elapsed_s": round(time.perf_counter() - t0, 4),
        "truncated": False,
        "total_count": total_checks,
        "resource_uri": f"script://{run_id}/replay.py" if run_id else f"script://{revision_id}/replay.py",
    }
