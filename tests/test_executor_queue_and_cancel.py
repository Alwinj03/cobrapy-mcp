"""Regression tests for worker queueing, fast-lane routing, and cancellation semantics."""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from cobra_mcp.config import RuntimeConfig
from cobra_mcp.executor import in_process, router
from cobra_mcp.executor.worker_pool import WorkerPool, _WorkerHandle


class _Pipe:
    def close(self) -> None:
        pass


class _Process:
    def __init__(self, *, dies_on_kill: bool = True) -> None:
        self.pid = 12345
        self.alive = True
        self.dies_on_kill = dies_on_kill
        self.stdin = _Pipe()
        self.stdout = _Pipe()
        self.stderr = _Pipe()

    def poll(self) -> int | None:
        return None if self.alive else 0

    def kill(self) -> None:
        if self.dies_on_kill:
            self.alive = False

    def wait(self, timeout: float | None = None) -> int | None:
        return self.poll()


def test_worker_pool_queues_calls_when_single_worker_is_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        pool = WorkerPool(pool_size=1)
        handle = _WorkerHandle(proc=_Process())  # type: ignore[arg-type]
        monkeypatch.setattr(pool, "_spawn_worker", lambda: handle)
        active = 0
        peak_active = 0

        async def fake_send(_handle: _WorkerHandle, frame: dict[str, Any], **_: Any) -> dict[str, Any]:
            nonlocal active, peak_active
            if frame["type"] == "load_revision":
                return {"type": "revision_ready"}
            active += 1
            peak_active = max(peak_active, active)
            await asyncio.sleep(0.01)
            active -= 1
            return {"type": "result", "result": {"ok": True}}

        monkeypatch.setattr(pool, "_send_and_read", fake_send)
        results = await asyncio.wait_for(
            asyncio.gather(
                *(
                    pool.run_op(
                        revision_id="rev",
                        model_json="{}",
                        op="run_fba",
                        params={},
                        timeout_s=1.0,
                    )
                    for _ in range(4)
                )
            ),
            timeout=5.0,
        )
        assert results == [{"ok": True}] * 4
        assert peak_active == 1
        pool.shutdown_sync()

    asyncio.run(scenario())


def test_worker_cancellation_propagates_and_worker_is_reaped(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        pool = WorkerPool(pool_size=1)
        proc = _Process()
        handle = _WorkerHandle(proc=proc, cached_revisions=deque(["rev"]))  # type: ignore[arg-type]
        pool._workers.append(handle)
        started = asyncio.Event()

        async def block_send(_handle: _WorkerHandle, _frame: dict[str, Any], **_: Any) -> dict[str, Any]:
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(pool, "_send_and_read", block_send)
        task = asyncio.create_task(
            pool.run_op(revision_id="rev", model_json="{}", op="run_fba", params={}, timeout_s=1.0)
        )
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert proc.poll() is not None
        assert handle not in pool._workers

    asyncio.run(scenario())


def test_worker_kill_returns_false_when_reap_cannot_be_confirmed() -> None:
    pool = WorkerPool(pool_size=1)
    handle = _WorkerHandle(proc=_Process(dies_on_kill=False))  # type: ignore[arg-type]
    assert pool._kill_worker(handle) is False


def test_default_fba_uses_fast_lane(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        config = RuntimeConfig()
        lock = asyncio.Lock()
        revision_store = SimpleNamespace(get_async_lock=lambda _revision_id: lock)
        executor = router.HybridExecutor(config, revision_store)  # type: ignore[arg-type]
        run_fast = AsyncMock(return_value={"objective_value": 1.0})
        monkeypatch.setattr(router, "run_in_process_fba", run_fast)
        entry = SimpleNamespace(revision_id="rev", entity_count=100)

        result = await executor.execute(entry, op="run_fba", params={}, timeout_s=30.0)

        assert result["objective_value"] == 1.0
        run_fast.assert_awaited_once()
        executor.shutdown()

    asyncio.run(scenario())


def test_in_process_fba_propagates_asyncio_cancellation(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        started = threading.Event()
        release = threading.Event()

        def blocking_solve(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            started.set()
            release.wait(timeout=2.0)
            return {"objective_value": 1.0}

        from cobra_mcp.adapter import ops

        monkeypatch.setattr(ops, "op_run_fba", blocking_solve)
        task = asyncio.create_task(
            in_process.run_in_process_fba(
                SimpleNamespace(model=object()),  # type: ignore[arg-type]
                asyncio.Lock(),
                timeout_s=1.0,
            )
        )
        assert await asyncio.to_thread(started.wait, 1.0)
        task.cancel()
        try:
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            release.set()

    asyncio.run(scenario())
