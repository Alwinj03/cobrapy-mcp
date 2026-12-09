"""Fast in-process execution lane guarded by per-revision asyncio.Lock."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any

from cobra_mcp.errors import CobraMCPError, ErrorCode
from cobra_mcp.store.revision_store import RevisionEntry

_IN_PROCESS_SOLVER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cobra-mcp-fba")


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
            loop = asyncio.get_running_loop()
            solve = loop.run_in_executor(
                _IN_PROCESS_SOLVER,
                partial(
                    op_run_fba,
                    entry.model,
                    method=method,
                    fraction_of_optimum=fraction_of_optimum,
                    solver=solver,
                    timeout_s=timeout_s,
                ),
            )
            return await asyncio.wait_for(solve, timeout=max(0.0, timeout_s))
    except TimeoutError as exc:
        raise CobraMCPError(
            ErrorCode.SOLVER_TIMEOUT,
            "Timed out waiting for the in-process solver or completing the solve.",
            details={"phase": "in_process_queue_or_solve", "timeout_s": timeout_s},
        ) from exc
    except asyncio.CancelledError:
        # Preserve asyncio semantics for gather/TaskGroup and caller cancellation.
        # The solver thread is bounded by timeout_s and cannot be force-stopped safely.
        raise
