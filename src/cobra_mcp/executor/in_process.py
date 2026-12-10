"""Fast in-process execution lane guarded by per-revision asyncio.Lock."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any

from cobra_mcp.errors import CobraMCPError, ErrorCode
from cobra_mcp.store.revision_store import RevisionEntry

_IN_PROCESS_SOLVER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cobra-mcp-fba")


async def _wait_for_thread_completion(future: asyncio.Future[Any]) -> bool:
    """Wait for a solver thread to finish without forcing release of the revision lock."""
    interrupted = False
    while not future.done():
        try:
            await asyncio.shield(future)
        except asyncio.CancelledError:
            interrupted = True
    try:
        future.result()
    except BaseException:
        pass
    return interrupted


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

    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.0, float(timeout_s))
    solve: asyncio.Future[dict[str, Any]] | None = None
    acquired = False

    try:
        remaining = max(0.0, deadline - loop.time())
        acquire_task = asyncio.create_task(lock.acquire())
        try:
            await asyncio.wait_for(asyncio.shield(acquire_task), timeout=remaining)
            acquired = True
        except TimeoutError as exc:
            acquire_task.cancel()
            try:
                await acquire_task
            except asyncio.CancelledError:
                pass
            if acquire_task.done() and not acquire_task.cancelled():
                try:
                    if acquire_task.result():
                        lock.release()
                except BaseException:
                    pass
            raise CobraMCPError(
                ErrorCode.SOLVER_TIMEOUT,
                "Timed out waiting for the in-process revision lock.",
                details={"phase": "in_process_queue_wait", "timeout_s": timeout_s},
            ) from exc
        except asyncio.CancelledError:
            if acquire_task.done() and not acquire_task.cancelled():
                try:
                    if acquire_task.result():
                        lock.release()
                except BaseException:
                    pass
            else:
                acquire_task.cancel()
                try:
                    await acquire_task
                except asyncio.CancelledError:
                    pass
            raise

        remaining = max(0.0, deadline - loop.time())
        solve = loop.run_in_executor(
                _IN_PROCESS_SOLVER,
                partial(
                    op_run_fba,
                    entry.model,
                    method=method,
                    fraction_of_optimum=fraction_of_optimum,
                    solver=solver,
                    timeout_s=remaining,
                ),
            )
        try:
            return await asyncio.wait_for(asyncio.shield(solve), timeout=remaining)
        except TimeoutError as exc:
            interrupted = await _wait_for_thread_completion(solve)
            if interrupted:
                raise asyncio.CancelledError
            raise CobraMCPError(
                ErrorCode.SOLVER_TIMEOUT,
                "Timed out waiting for the in-process solver or completing the solve.",
                details={"phase": "in_process_queue_or_solve", "timeout_s": timeout_s},
            ) from exc
    except TimeoutError as exc:
        raise CobraMCPError(
            ErrorCode.SOLVER_TIMEOUT,
            "Timed out waiting for the in-process solver or completing the solve.",
            details={"phase": "in_process_queue_or_solve", "timeout_s": timeout_s},
        ) from exc
    except asyncio.CancelledError:
        if solve is not None:
            await _wait_for_thread_completion(solve)
        raise
    finally:
        if acquired:
            lock.release()
