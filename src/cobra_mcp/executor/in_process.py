"""Fast in-process execution lane guarded by per-revision asyncio.Lock."""

from __future__ import annotations

import asyncio
from typing import Any

from cobra_mcp.errors import CobraMCPError, ErrorCode
from cobra_mcp.store.revision_store import RevisionEntry


async def run_in_process_fba(
    entry: RevisionEntry,
    lock: asyncio.Lock,
    *,
    method: str = "fba",
    fraction_of_optimum: float = 1.0,
    solver: str = "glpk",
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    """Run fast FBA/pFBA in-process under per-revision lock and cooperative solver timeout."""
    from cobra_mcp.adapter.ops import op_run_fba

    try:
        async with lock:
            return await asyncio.to_thread(
                op_run_fba,
                entry.model,
                method=method,
                fraction_of_optimum=fraction_of_optimum,
                solver=solver,
                timeout_s=timeout_s,
            )
    except asyncio.CancelledError as exc:
        raise CobraMCPError(
            ErrorCode.EXECUTION_CANCELLED,
            "In-process FBA was cancelled.",
        ) from exc
