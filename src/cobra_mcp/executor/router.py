"""Hybrid cost-class router: fast in-process lane vs pre-warmed worker pool."""

from __future__ import annotations

from typing import Any

from cobra_mcp.config import RuntimeConfig
from cobra_mcp.executor.in_process import run_in_process_fba
from cobra_mcp.executor.worker_pool import AsyncProgressCallback, WorkerPool
from cobra_mcp.store.revision_store import RevisionEntry, RevisionStore


class HybridExecutor:
    """Routes small/fast LP ops in-process and heavy/cancellable ops to WorkerPool."""

    def __init__(self, config: RuntimeConfig, revision_store: RevisionStore) -> None:
        self._config = config
        self._revisions = revision_store
        self._pool = WorkerPool(
            pool_size=config.worker_pool_size,
            max_models_per_worker=config.max_models_per_worker,
        )

    async def execute(
        self,
        entry: RevisionEntry,
        *,
        op: str,
        params: dict[str, Any],
        timeout_s: float,
        progress_cb: AsyncProgressCallback = None,
    ) -> dict[str, Any]:
        solver = str(params.get("solver", self._config.default_solver)).lower()
        use_fast_lane = (
            op == "run_fba"
            and entry.entity_count <= self._config.in_process_entity_limit
            and float(timeout_s) <= self._config.in_process_timeout_limit_s
            and solver != "scipy"
        )
        if use_fast_lane:
            lock = self._revisions.get_async_lock(entry.revision_id)
            return await run_in_process_fba(
                entry,
                lock,
                method=str(params.get("method", "fba")),
                fraction_of_optimum=float(params.get("fraction_of_optimum", 1.0)),
                solver=solver,
                timeout_s=timeout_s,
            )

        return await self._pool.run_op(
            revision_id=entry.revision_id,
            model_json=entry.model_json,
            op=op,
            params={**params, "timeout_s": timeout_s},
            timeout_s=timeout_s,
            progress_cb=progress_cb,
        )

    def shutdown(self) -> None:
        self._pool.shutdown_sync()

    async def shutdown_async(self) -> None:
        await self._pool.shutdown()

    async def prewarm(self, count: int = 1) -> None:
        await self._pool.prewarm(count)
