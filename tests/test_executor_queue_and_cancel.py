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
from cobra_mcp.errors import CobraMCPError, ErrorCode
from cobra_mcp.executor import in_process, router
from cobra_mcp.executor.worker_pool import WorkerPool, _WorkerHandle
from cobra_mcp.services.app_state import AppState
from cobra_mcp.transport.server import create_server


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


def test_worker_queue_wait_is_bounded_by_timeout() -> None:
    async def scenario() -> None:
        pool = WorkerPool(pool_size=1)
        proc = _Process()
        busy_handle = _WorkerHandle(proc=proc, busy=True)  # type: ignore[arg-type]
        pool._workers.append(busy_handle)
        await pool._worker_slots.acquire()

        with pytest.raises(CobraMCPError) as exc:
            await pool.run_op(
                revision_id="rev",
                model_json="{}",
                op="run_fba",
                params={},
                timeout_s=0.02,
            )
        assert exc.value.code == ErrorCode.SOLVER_TIMEOUT
        assert exc.value.details["phase"] == "queue_wait"
        assert busy_handle.busy is True
        pool._worker_slots.release()
        pool.shutdown_sync()

    asyncio.run(scenario())


def test_cancelled_worker_waiter_does_not_consume_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        pool = WorkerPool(pool_size=1)
        handle = _WorkerHandle(proc=_Process())  # type: ignore[arg-type]
        monkeypatch.setattr(pool, "_spawn_worker", lambda: handle)
        await pool._worker_slots.acquire()
        waiter = asyncio.create_task(pool._acquire_worker("rev", timeout_s=10.0))
        await asyncio.sleep(0)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        pool._worker_slots.release()

        handle = await asyncio.wait_for(pool._acquire_worker("rev", timeout_s=0.5), timeout=1.0)
        assert handle.busy
        await pool._release_worker(handle, healthy=True)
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


def test_prewarm_one_worker_and_keep_it_idle(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        pool = WorkerPool(pool_size=2)
        handle = _WorkerHandle(proc=_Process())  # type: ignore[arg-type]
        monkeypatch.setattr(pool, "_spawn_worker", lambda: handle)

        await pool.prewarm(1)

        assert pool._workers == [handle]
        assert handle.busy is False
        assert handle.is_alive()
        pool.shutdown_sync()

    asyncio.run(scenario())


def test_prewarm_multiple_workers_repeated_calls_and_capacity(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        pool = WorkerPool(pool_size=3)
        handles = [_WorkerHandle(proc=_Process()) for _ in range(3)]  # type: ignore[arg-type]
        spawned: list[_WorkerHandle] = []

        def spawn() -> _WorkerHandle:
            handle = handles[len(spawned)]
            spawned.append(handle)
            return handle

        monkeypatch.setattr(pool, "_spawn_worker", spawn)

        await pool.prewarm(2)
        await pool.prewarm(2)
        await pool.prewarm(2)

        assert len(pool._workers) == 3
        assert len(spawned) == 3
        assert all(not handle.busy for handle in pool._workers)
        pool.shutdown_sync()

    asyncio.run(scenario())


def test_prewarm_zero_and_after_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        pool = WorkerPool(pool_size=2)
        spawn_count = 0

        def spawn() -> _WorkerHandle:
            nonlocal spawn_count
            spawn_count += 1
            return _WorkerHandle(proc=_Process())  # type: ignore[arg-type]

        monkeypatch.setattr(pool, "_spawn_worker", spawn)
        await pool.prewarm(0)
        assert spawn_count == 0

        pool.shutdown_sync()
        await pool.prewarm(2)
        assert spawn_count == 0

    asyncio.run(scenario())


def test_shutdown_during_prewarm_spawn_cleans_new_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        pool = WorkerPool(pool_size=1)
        handle = _WorkerHandle(proc=_Process())  # type: ignore[arg-type]

        def spawn_during_shutdown() -> _WorkerHandle:
            pool.shutdown_sync()
            return handle

        monkeypatch.setattr(pool, "_spawn_worker", spawn_during_shutdown)
        await pool.prewarm(1)

        assert pool._workers == []
        assert handle.proc.poll() is not None

    asyncio.run(scenario())


def test_shutdown_during_acquisition_spawn_releases_capacity(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        pool = WorkerPool(pool_size=1)
        handle = _WorkerHandle(proc=_Process())  # type: ignore[arg-type]

        def spawn_during_shutdown() -> _WorkerHandle:
            pool.shutdown_sync()
            return handle

        monkeypatch.setattr(pool, "_spawn_worker", spawn_during_shutdown)

        with pytest.raises(CobraMCPError) as exc:
            await pool._acquire_worker("rev", timeout_s=1.0)

        assert exc.value.code == ErrorCode.EXECUTION_WORKER_CRASHED
        assert pool._workers == []
        assert handle.proc.poll() is not None

    asyncio.run(scenario())


def test_prewarm_removes_dead_workers(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        pool = WorkerPool(pool_size=2)
        dead = _WorkerHandle(proc=_Process())  # type: ignore[arg-type]
        dead.proc.alive = False
        pool._workers.append(dead)
        replacement = _WorkerHandle(proc=_Process())  # type: ignore[arg-type]
        monkeypatch.setattr(pool, "_spawn_worker", lambda: replacement)

        await pool.prewarm(1)

        assert pool._workers == [replacement]
        pool.shutdown_sync()

    asyncio.run(scenario())


def test_prewarmed_worker_supports_acquisition(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        pool = WorkerPool(pool_size=1)
        handle = _WorkerHandle(proc=_Process(), busy=False)  # type: ignore[arg-type]
        monkeypatch.setattr(pool, "_spawn_worker", lambda: handle)
        await pool.prewarm(1)

        acquired = await pool._acquire_worker("rev", timeout_s=1.0)

        assert acquired is handle
        assert acquired.busy is True
        await pool._release_worker(acquired, healthy=True)
        assert acquired.busy is False
        pool.shutdown_sync()

    asyncio.run(scenario())


def test_hybrid_executor_prewarm_forwards_count(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        config = RuntimeConfig(prewarm_workers=2)
        revision_store = SimpleNamespace()
        executor = router.HybridExecutor(config, revision_store)  # type: ignore[arg-type]
        prewarm = AsyncMock()
        monkeypatch.setattr(executor._pool, "prewarm", prewarm)

        await executor.prewarm(2)

        prewarm.assert_awaited_once_with(2)
        executor.shutdown()

    asyncio.run(scenario())


def test_app_state_prewarm_uses_configured_count(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        state = AppState(RuntimeConfig(prewarm_workers=2))
        prewarm = AsyncMock()
        monkeypatch.setattr(state.executor, "prewarm", prewarm)

        await state.prewarm()

        prewarm.assert_awaited_once_with(2)
        state.shutdown()

    asyncio.run(scenario())


def test_server_lifespan_prewarms_before_accepting_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        config = RuntimeConfig(prewarm_workers=1)
        server, state = create_server(config)
        prewarm = AsyncMock()
        shutdown_async = AsyncMock()
        monkeypatch.setattr(state, "prewarm", prewarm)
        monkeypatch.setattr(state, "shutdown_async", shutdown_async)

        async with server._lowlevel_server.lifespan(server):
            prewarm.assert_awaited_once_with()

        shutdown_async.assert_awaited_once_with()

    asyncio.run(scenario())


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


def test_large_model_default_fba_keeps_worker_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        config = RuntimeConfig()
        lock = asyncio.Lock()
        revision_store = SimpleNamespace(get_async_lock=lambda _revision_id: lock)
        executor = router.HybridExecutor(config, revision_store)  # type: ignore[arg-type]
        run_worker = AsyncMock(return_value={"objective_value": 1.0})
        monkeypatch.setattr(executor._pool, "run_op", run_worker)
        entry = SimpleNamespace(revision_id="large", entity_count=config.in_process_entity_limit + 1, model_json="{}")

        await executor.execute(entry, op="run_fba", params={}, timeout_s=30.0)

        assert run_worker.await_args.kwargs["timeout_s"] == 30.0
        assert run_worker.await_args.kwargs["params"]["timeout_s"] == 30.0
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


def test_in_process_fba_serializes_solver_calls_globally(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        active = 0
        peak_active = 0
        guard = threading.Lock()

        from cobra_mcp.adapter import ops

        def fake_solve(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            nonlocal active, peak_active
            with guard:
                active += 1
                peak_active = max(peak_active, active)
            threading.Event().wait(0.02)
            with guard:
                active -= 1
            return {"objective_value": 1.0}

        monkeypatch.setattr(ops, "op_run_fba", fake_solve)
        first = SimpleNamespace(model=object())
        second = SimpleNamespace(model=object())

        results = await asyncio.gather(
            in_process.run_in_process_fba(first, asyncio.Lock(), timeout_s=1.0),  # type: ignore[arg-type]
            in_process.run_in_process_fba(second, asyncio.Lock(), timeout_s=1.0),  # type: ignore[arg-type]
        )

        assert results == [{"objective_value": 1.0}, {"objective_value": 1.0}]
        assert peak_active == 1

    asyncio.run(scenario())
