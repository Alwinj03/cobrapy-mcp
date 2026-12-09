"""Milestone 1: GLPK cooperative timeout interruption empirical probe.

Verifies empirically against installed cobra / optlang / swiglpk:
1. Float vs int `timeout` contract on `optlang.glpk_interface.Configuration`.
2. Deterministic slow MILP baseline (`baseline_elapsed_s >= 3.0`).
3. Mid-run timeout interruption (`timeout=1`) yielding `status == "time_limit"`
   and `0.5 <= elapsed_s <= 2.5`.
4. `raise_error=True` raising `cobra.exceptions.OptimizationError` on `time_limit`,
   plus clean `timeout = None` reset restoring `_max_time` and solving `textbook`
   to `optimal` (~0.8739).
5. Bonus: Direct sub-second `_smcp.tm_lim = 200` / `_iocp.tm_lim = 200`
   cooperative interruption timing on the slow MILP.
"""

from __future__ import annotations

import importlib.metadata
import json
import random
import sys
import time
import warnings

import cobra
import optlang
import swiglpk
from cobra.exceptions import OptimizationError


def make_hard_milp(n: int = 26, k_constraints: int = 4, seed: int = 42) -> cobra.Model:
    """Construct a deterministic hard binary market-split MILP in COBRApy."""
    model = cobra.Model(f"hard_market_split_milp_n{n}")
    rng = random.Random(seed)

    x_rxns = [cobra.Reaction(f"x_{i}", lower_bound=0.0, upper_bound=1.0) for i in range(n)]
    extra_rxns: list[cobra.Reaction] = []

    for k in range(k_constraints):
        met = cobra.Metabolite(f"c_{k}")
        weights = [rng.randint(1, 200) for _ in range(n)]
        rhs = sum(weights) // 2
        for rxn, w in zip(x_rxns, weights):
            rxn.add_metabolites({met: float(w)})

        sp = cobra.Reaction(f"sp_{k}", lower_bound=0.0, upper_bound=10000.0)
        sn = cobra.Reaction(f"sn_{k}", lower_bound=0.0, upper_bound=10000.0)
        fix = cobra.Reaction(f"fix_{k}", lower_bound=float(rhs), upper_bound=float(rhs))
        sp.add_metabolites({met: 1.0})
        sn.add_metabolites({met: -1.0})
        fix.add_metabolites({met: -1.0})
        extra_rxns.extend([sp, sn, fix])

    model.add_reactions(x_rxns + extra_rxns)

    for rxn in x_rxns:
        rxn.forward_variable.type = "binary"

    objective_terms = {}
    for k in range(k_constraints):
        objective_terms[model.reactions.get_by_id(f"sp_{k}")] = -1.0
        objective_terms[model.reactions.get_by_id(f"sn_{k}")] = -1.0
    model.objective = objective_terms
    model.objective_direction = "max"
    return model


def check_1_timeout_contract() -> dict:
    """Verify swiglpk int enforcement vs float TypeError and ms conversion."""
    model = cobra.io.load_model("textbook")
    cfg = model.solver.configuration
    assert "glpk" in type(model.solver).__module__.lower(), f"Expected GLPK solver, got {type(model.solver)}"

    float_error: str | None = None
    try:
        cfg.timeout = 0.05
    except TypeError as exc:
        float_error = f"{type(exc).__qualname__}: {exc}"
    else:
        raise AssertionError("Expected TypeError when assigning float timeout=0.05 to GLPK Configuration")

    cfg.timeout = 1
    smcp_lim = int(cfg._smcp.tm_lim)
    iocp_lim = int(cfg._iocp.tm_lim)
    assert smcp_lim == 1000, f"Expected _smcp.tm_lim == 1000, got {smcp_lim}"
    assert iocp_lim == 1000, f"Expected _iocp.tm_lim == 1000, got {iocp_lim}"

    return {
        "check": "1_float_vs_int_timeout_contract",
        "passed": True,
        "float_0_05_error": float_error,
        "int_1_smcp_tm_lim_ms": smcp_lim,
        "int_1_iocp_tm_lim_ms": iocp_lim,
    }


def check_2_slow_baseline() -> dict:
    """Run deterministic slow MILP without timeout and verify >= 3.0s."""
    model = make_hard_milp(n=26, k_constraints=4, seed=42)
    assert model.solver.configuration.timeout is None

    t0 = time.perf_counter()
    sol = model.optimize(raise_error=False)
    elapsed_s = time.perf_counter() - t0

    assert elapsed_s >= 3.0, f"Expected baseline_elapsed_s >= 3.0s, got {elapsed_s:.3f}s"
    assert sol.status == "optimal", f"Expected baseline status 'optimal', got {sol.status!r}"

    return {
        "check": "2_slow_milp_baseline",
        "passed": True,
        "status": sol.status,
        "objective_value": float(sol.objective_value),
        "baseline_elapsed_s": round(elapsed_s, 4),
    }


def check_3_mid_run_timeout_interruption(baseline_elapsed_s: float) -> dict:
    """Verify timeout=1 interrupts the slow MILP mid-run with status=='time_limit'."""
    model = make_hard_milp(n=26, k_constraints=4, seed=42)
    model.solver.configuration.timeout = 1

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        t0 = time.perf_counter()
        sol = model.optimize(raise_error=False)
        elapsed_s = time.perf_counter() - t0

    assert sol.status == "time_limit", f"Expected status == 'time_limit', got {sol.status!r}"
    assert 0.5 <= elapsed_s <= 2.5, (
        f"Expected 0.5 <= elapsed_s <= 2.5s for timeout=1, got {elapsed_s:.3f}s"
    )
    assert elapsed_s < baseline_elapsed_s, (
        f"Interrupted solve ({elapsed_s:.3f}s) was not faster than baseline ({baseline_elapsed_s:.3f}s)"
    )

    return {
        "check": "3_mid_run_timeout_1s",
        "passed": True,
        "status": sol.status,
        "elapsed_s": round(elapsed_s, 4),
        "speedup_vs_baseline": round(baseline_elapsed_s / elapsed_s, 2),
        "warnings": [str(w.message) for w in caught],
    }


def check_4_raise_error_and_clean_reset() -> dict:
    """Verify raise_error=True raises OptimizationError and timeout=None resets cleanly."""
    model = make_hard_milp(n=26, k_constraints=4, seed=42)
    model.solver.configuration.timeout = 1

    raised_class: str | None = None
    raised_msg: str | None = None
    t0 = time.perf_counter()
    try:
        model.optimize(raise_error=True)
    except OptimizationError as exc:
        elapsed_raise_s = time.perf_counter() - t0
        raised_class = f"{type(exc).__module__}.{type(exc).__qualname__}"
        raised_msg = str(exc)
    else:
        raise AssertionError("Expected OptimizationError when optimize(raise_error=True) hits time_limit")

    assert 0.5 <= elapsed_raise_s <= 2.5, f"Unexpected elapsed_raise_s: {elapsed_raise_s:.3f}s"

    # Clean reset on the timed-out model configuration
    cfg = model.solver.configuration
    cfg.timeout = None
    assert cfg.timeout is None
    assert int(cfg._smcp.tm_lim) == int(cfg._max_time), (
        f"Expected _smcp.tm_lim == _max_time ({cfg._max_time}), got {cfg._smcp.tm_lim}"
    )
    assert int(cfg._iocp.tm_lim) == int(cfg._max_time), (
        f"Expected _iocp.tm_lim == _max_time ({cfg._max_time}), got {cfg._iocp.tm_lim}"
    )

    # Also verify timeout=1 -> timeout=None reset on textbook solves to optimal ~0.8739
    tb = cobra.io.load_model("textbook")
    tb.solver.configuration.timeout = 1
    tb.solver.configuration.timeout = None
    assert int(tb.solver.configuration._smcp.tm_lim) == int(tb.solver.configuration._max_time)
    assert int(tb.solver.configuration._iocp.tm_lim) == int(tb.solver.configuration._max_time)

    t1 = time.perf_counter()
    tb_sol = tb.optimize(raise_error=True)
    tb_elapsed_s = time.perf_counter() - t1
    assert tb_sol.status == "optimal", f"Expected 'optimal' for textbook, got {tb_sol.status!r}"
    assert abs(tb_sol.objective_value - 0.8739215069684305) < 1e-3, (
        f"Unexpected textbook objective_value: {tb_sol.objective_value}"
    )

    return {
        "check": "4_raise_error_and_clean_reset",
        "passed": True,
        "raised_exception_class": raised_class,
        "raised_exception_message": raised_msg,
        "elapsed_raise_s": round(elapsed_raise_s, 4),
        "reset_max_time": int(cfg._max_time),
        "reset_smcp_tm_lim": int(cfg._smcp.tm_lim),
        "reset_iocp_tm_lim": int(cfg._iocp.tm_lim),
        "textbook_status": tb_sol.status,
        "textbook_objective_value": round(float(tb_sol.objective_value), 6),
        "textbook_elapsed_s": round(tb_elapsed_s, 4),
    }


def check_5_bonus_subsecond_direct_tm_lim() -> dict:
    """Bonus: Verify direct sub-second _smcp/_iocp tm_lim=200ms cooperative interruption."""
    model = make_hard_milp(n=26, k_constraints=4, seed=42)
    cfg = model.solver.configuration
    cfg._smcp.tm_lim = 200
    cfg._iocp.tm_lim = 200

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        t0 = time.perf_counter()
        sol = model.optimize(raise_error=False)
        elapsed_s = time.perf_counter() - t0

    assert sol.status == "time_limit", f"Expected status == 'time_limit', got {sol.status!r}"
    assert 0.05 <= elapsed_s < 1.0, (
        f"Expected sub-second interruption (0.05 <= elapsed_s < 1.0s), got {elapsed_s:.3f}s"
    )

    return {
        "check": "5_bonus_subsecond_direct_tm_lim_200ms",
        "passed": True,
        "status": sol.status,
        "elapsed_s": round(elapsed_s, 4),
        "warnings": [str(w.message) for w in caught],
    }


def main() -> int:
    versions = {
        "python": sys.version.split()[0],
        "cobra": importlib.metadata.version("cobra"),
        "optlang": importlib.metadata.version("optlang"),
        "swiglpk": importlib.metadata.version("swiglpk"),
    }

    r1 = check_1_timeout_contract()
    r2 = check_2_slow_baseline()
    r3 = check_3_mid_run_timeout_interruption(r2["baseline_elapsed_s"])
    r4 = check_4_raise_error_and_clean_reset()
    r5 = check_5_bonus_subsecond_direct_tm_lim()

    report = {
        "milestone": "M1_glpk_cooperative_timeout",
        "versions": versions,
        "checks": [r1, r2, r3, r4, r5],
        "all_passed": True,
    }
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
