"""Solver policy, GLPK positive-int timeout coercion, QP checks, and non-optimal gate."""

from __future__ import annotations

import contextlib
import math
from typing import Iterator, Optional

import cobra
import optlang
from cobra.util.solver import qp_solvers as cobra_qp_solvers
from cobra.util.solver import solvers as cobra_solvers

from cobra_mcp.errors import CobraMCPError, ErrorCode

_SOLVER_MAP = {
    "glpk": "glpk",
    "highs": "highs",
    "scipy": "scipy",
    "gurobi": "gurobi",
    "cplex": "cplex",
    "hybrid": "hybrid",
}


def available_solvers() -> list[str]:
    """Return sorted list of installed, usable COBRApy solver keys."""
    avail: list[str] = []
    for key in ("glpk", "highs", "hybrid", "gurobi", "cplex", "scipy"):
        if key in cobra_solvers:
            avail.append(key)
        elif key == "highs" and optlang.available_solvers.get("HIGHS"):
            avail.append(key)
    return sorted(set(avail))


def has_qp_solver() -> bool:
    """Return True if a QP-capable solver (hybrid=osqp+highspy, gurobi, or cplex) is installed."""
    for name in cobra_qp_solvers:
        if name in cobra_solvers:
            return True
    return bool(
        (optlang.available_solvers.get("OSQP") and optlang.available_solvers.get("HIGHS"))
        or optlang.available_solvers.get("GUROBI")
        or optlang.available_solvers.get("CPLEX")
    )


def ensure_qp_available() -> None:
    if not has_qp_solver():
        raise CobraMCPError(
            ErrorCode.SOLVER_QP_UNAVAILABLE,
            "Quadratic MOMA (linear=False) requires a QP-capable solver (cobra-mcp[qp] = osqp + highspy, or gurobi/cplex).",
        )


def configure_solver(model: cobra.Model, solver_name: str = "glpk") -> str:
    """Select solver on model, failing cleanly with SOLVER_UNAVAILABLE if missing."""
    norm = solver_name.lower().strip()
    if norm not in _SOLVER_MAP:
        raise CobraMCPError(
            ErrorCode.SOLVER_UNAVAILABLE,
            f"Unknown solver {solver_name!r}. Available: {available_solvers()}",
        )
    if norm == "highs" and "highs" not in cobra_solvers:
        if optlang.available_solvers.get("HIGHS"):
            norm = "hybrid" if "hybrid" in cobra_solvers else "highs"
        else:
            raise CobraMCPError(
                ErrorCode.SOLVER_UNAVAILABLE,
                "Solver 'highs' is not installed. Install with: pip install cobra-mcp[highs]",
            )
    if norm not in cobra_solvers:
        raise CobraMCPError(
            ErrorCode.SOLVER_UNAVAILABLE,
            f"Solver {solver_name!r} is not installed. Available: {available_solvers()}",
        )
    try:
        model.solver = norm
    except Exception as exc:
        raise CobraMCPError(
            ErrorCode.SOLVER_UNAVAILABLE,
            f"Failed to activate solver {solver_name!r}: {exc}",
        ) from exc
    return norm


@contextlib.contextmanager
def solver_timeout_context(model: cobra.Model, timeout_s: Optional[float]) -> Iterator[Optional[int]]:
    """Apply positive-integer cooperative timeout on GLPK/supported solvers and always reset."""
    if timeout_s is None:
        yield None
        return
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        raise CobraMCPError(
            ErrorCode.VALIDATION_SCHEMA_ERROR,
            f"timeout_s must be a positive finite number, got {timeout_s!r}.",
        )
    int_seconds = max(1, int(math.ceil(timeout_s)))
    iface_name = getattr(model.solver.interface, "__name__", "")
    # VERIFIED in Probe 1/2: optlang.scipy_interface raises ValueError on timeout setter
    if "scipy" in iface_name:
        yield None
        return

    prev_timeout = getattr(model.solver.configuration, "timeout", None)
    try:
        model.solver.configuration.timeout = int_seconds
        yield int_seconds
    finally:
        try:
            model.solver.configuration.timeout = prev_timeout if prev_timeout is not None else None
        except Exception:
            pass


def require_optimal(solution: cobra.Solution, *, context: str = "optimization") -> cobra.Solution:
    """Gate every optimization result on status == 'optimal' (never return garbage objective)."""
    status = str(getattr(solution, "status", "unknown") or "unknown").lower()
    if status == "optimal":
        return solution
    if status in ("infeasible", "infeasible_or_unbounded"):
        raise CobraMCPError(
            ErrorCode.SOLVER_INFEASIBLE,
            f"{context} returned solver status '{status}'.",
            details={"solver_status": status},
        )
    if status == "unbounded":
        raise CobraMCPError(
            ErrorCode.SOLVER_UNBOUNDED,
            f"{context} returned solver status 'unbounded'.",
            details={"solver_status": status},
        )
    if status in ("time_limit", "timeout"):
        raise CobraMCPError(
            ErrorCode.SOLVER_TIMEOUT,
            f"{context} exceeded cooperative solver time limit (status='{status}').",
            details={"solver_status": status},
        )
    if status in ("numeric", "numerical_error"):
        raise CobraMCPError(
            ErrorCode.SOLVER_NUMERICAL_INSTABILITY,
            f"{context} failed with numerical instability (status='{status}').",
            details={"solver_status": status},
        )
    raise CobraMCPError(
        ErrorCode.SOLVER_ERROR,
        f"{context} returned non-optimal solver status '{status}'.",
        details={"solver_status": status},
    )


def normalize_solver_status(raw_status: Optional[str]) -> str:
    """Normalize COBRApy/optlang status into the normative deletion-screen status enum."""
    s = str(raw_status or "unknown").strip().lower()
    if s == "optimal":
        return "optimal"
    if s in ("infeasible", "infeasible_or_unbounded"):
        return "infeasible"
    if s == "unbounded":
        return "unbounded"
    if s in ("time_limit", "timeout"):
        return "time_limit"
    if s in ("numeric", "numerical_error", "singular"):
        return "numeric"
    if s in ("worker_error", "error"):
        return "worker_error"
    return "unknown"
