"""Pre-warmed subprocess.Popen worker pool with sticky LRU routing, progress relay, and hard kill."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from cobra_mcp.errors import CobraMCPError, ErrorCode
from cobra_mcp.executor.protocol import decode_frame, encode_frame
from cobra_mcp.logging_utils import get_logger

logger = get_logger(__name__)

AsyncProgressCallback = Optional[Callable[[float, float, str], Awaitable[None]]]


@dataclass
class _WorkerHandle:
    proc: subprocess.Popen[bytes]
    cached_revisions: deque[str] = field(default_factory=lambda: deque(maxlen=8))
    busy: bool = False

    def is_alive(self) -> bool:
        return self.proc.poll() is None


class WorkerPool:
    """Zero-pickle subprocess.Popen pool supporting Windows TerminateProcess kill & respawn."""

    def __init__(self, *, pool_size: int = 2, max_models_per_worker: int = 8) -> None:
        self._pool_size = max(1, pool_size)
        self._max_models_per_worker = max_models_per_worker
        self._workers: list[_WorkerHandle] = []
        self._pool_lock = asyncio.Lock()
        self._worker_slots = asyncio.Semaphore(self._pool_size)
        self._closed = False

    def _spawn_worker(self) -> _WorkerHandle:
        proc = subprocess.Popen(
            [sys.executable, "-m", "cobra_mcp.executor.worker_main"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        return _WorkerHandle(proc=proc, cached_revisions=deque(maxlen=self._max_models_per_worker))

    async def prewarm(self, count: int = 1) -> None:
        """Spawn up to count idle workers, without changing pool capacity or worker state."""
        if isinstance(count, bool) or not isinstance(count, int):
            raise ValueError("prewarm worker count must be an integer")
        if count < 0:
            raise ValueError("prewarm worker count must be non-negative")
        if self._closed or count == 0:
            return

        async with self._pool_lock:
            if self._closed:
                return

            alive: list[_WorkerHandle] = []
            dead: list[_WorkerHandle] = []
            for handle in self._workers:
                if handle.is_alive():
                    alive.append(handle)
                else:
                    dead.append(handle)
            self._workers = alive

            capacity = max(0, self._pool_size - len(alive))
            spawn_count = min(count, capacity)
            try:
                for _ in range(spawn_count):
                    handle = self._spawn_worker()
                    handle.busy = False
                    self._workers.append(handle)
                    if self._closed:
                        if handle in self._workers:
                            self._workers.remove(handle)
                        await asyncio.to_thread(self._kill_worker, handle)
                        break
            except BaseException:
                if dead:
                    await asyncio.gather(*(asyncio.to_thread(self._kill_worker, handle) for handle in dead))
                raise

        if dead:
            await asyncio.gather(*(asyncio.to_thread(self._kill_worker, handle) for handle in dead))

    def _kill_worker(self, handle: _WorkerHandle) -> bool:
        """Hard-kill a worker and report whether its process was actually reaped."""
        proc = handle.proc
        try:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=2.0)
        except Exception as exc:
            logger.error("Error reaping worker pid=%s: %s", proc.pid, exc)
        finally:
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except Exception:
                        pass
        reaped = proc.poll() is not None
        if not reaped:
            logger.critical("Worker pid=%s is still running after kill and wait.", proc.pid)
        return reaped

    async def _acquire_worker(self, revision_id: str, *, timeout_s: float) -> _WorkerHandle:
        """Queue for capacity without holding the pool lock; timeout includes queue time."""
        try:
            await asyncio.wait_for(self._worker_slots.acquire(), timeout=max(0.0, timeout_s))
        except TimeoutError as exc:
            raise CobraMCPError(
                ErrorCode.SOLVER_TIMEOUT,
                "Timed out waiting for worker capacity.",
                details={"phase": "queue_wait", "timeout_s": timeout_s},
            ) from exc

        try:
            async with self._pool_lock:
                if self._closed:
                    raise CobraMCPError(ErrorCode.EXECUTION_WORKER_CRASHED, "WorkerPool is shut down.")
                self._workers = [w for w in self._workers if w.is_alive()]

                # A semaphore permit guarantees an idle slot or room to spawn.
                worker = next(
                    (w for w in self._workers if not w.busy and revision_id in w.cached_revisions),
                    None,
                )
                if worker is None:
                    worker = next((w for w in self._workers if not w.busy), None)
                if worker is None:
                    if len(self._workers) >= self._pool_size:
                        raise RuntimeError("Worker semaphore and pool state diverged.")
                    worker = self._spawn_worker()
                    self._workers.append(worker)
                    if self._closed:
                        self._workers.remove(worker)
                        await asyncio.to_thread(self._kill_worker, worker)
                        raise CobraMCPError(ErrorCode.EXECUTION_WORKER_CRASHED, "WorkerPool is shut down.")
                worker.busy = True
                return worker
        except BaseException:
            self._worker_slots.release()
            raise

    async def _release_worker(self, handle: _WorkerHandle, *, healthy: bool) -> None:
        try:
            if not healthy:
                async with self._pool_lock:
                    if handle in self._workers:
                        self._workers.remove(handle)
                # Process.wait(timeout=...) is blocking; keep it off the event loop.
                await asyncio.to_thread(self._kill_worker, handle)
            else:
                async with self._pool_lock:
                    if handle in self._workers:
                        handle.busy = False
        finally:
            self._worker_slots.release()

    async def _send_and_read(
        self,
        handle: _WorkerHandle,
        frame: dict[str, Any],
        *,
        hard_deadline_s: float,
        progress_cb: AsyncProgressCallback = None,
    ) -> dict[str, Any]:
        assert handle.proc.stdin is not None and handle.proc.stdout is not None
        encoded = encode_frame(frame)

        def _write() -> None:
            assert handle.proc.stdin is not None
            handle.proc.stdin.write(encoded)
            handle.proc.stdin.flush()

        await asyncio.to_thread(_write)

        loop = asyncio.get_running_loop()
        deadline = loop.time() + hard_deadline_s

        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError("Stage-2 worker hard deadline exceeded")
            raw_line = await asyncio.wait_for(
                asyncio.to_thread(handle.proc.stdout.readline),
                timeout=remaining,
            )
            if not raw_line:
                raise EOFError("Worker closed stdout unexpectedly")
            msg = decode_frame(raw_line)
            if msg.get("type") == "progress":
                if progress_cb is not None:
                    await progress_cb(
                        float(msg.get("progress", 0.0)),
                        float(msg.get("total", 0.0)),
                        str(msg.get("message", "")),
                    )
                continue
            return msg

    async def run_op(
        self,
        *,
        revision_id: str,
        model_json: str,
        op: str,
        params: dict[str, Any],
        timeout_s: float,
        progress_cb: AsyncProgressCallback = None,
    ) -> dict[str, Any]:
        """Submit an operation to a worker with two-stage timeout and MCP cancellation handling."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, float(timeout_s))
        handle = await self._acquire_worker(revision_id, timeout_s=timeout_s)
        healthy = True
        try:
            # Ensure revision is cached in worker
            if revision_id not in handle.cached_revisions:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise TimeoutError("Operation deadline expired while queued for worker capacity")
                load_resp = await self._send_and_read(
                    handle,
                    {"type": "load_revision", "job_id": uuid.uuid4().hex[:8], "revision_id": revision_id, "model_json": model_json},
                    hard_deadline_s=remaining,
                )
                if load_resp.get("type") != "revision_ready":
                    healthy = False
                    raise CobraMCPError(
                        ErrorCode.EXECUTION_WORKER_CRASHED,
                        f"Worker failed to hydrate revision {revision_id}: {load_resp.get('message')}",
                    )
                handle.cached_revisions.append(revision_id)

            # Stage-2 hard-kill deadline incorporates verified ~2x GLPK tm_lim headroom
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError("Operation deadline expired before worker execution")
            effective_params = {**params, "timeout_s": remaining}
            # Stage-2 gets bounded cleanup headroom after the caller's solver deadline.
            hard_deadline = max(2.5 * remaining + 2.0, remaining + 5.0)
            resp = await self._send_and_read(
                handle,
                {"type": "run_op", "job_id": uuid.uuid4().hex[:8], "revision_id": revision_id, "op": op, "params": effective_params},
                hard_deadline_s=hard_deadline,
                progress_cb=progress_cb,
            )
            if resp.get("type") == "result":
                return dict(resp["result"])
            if resp.get("type") == "error":
                code_str = resp.get("code", ErrorCode.EXECUTION_WORKER_CRASHED.value)
                try:
                    code = ErrorCode(code_str)
                except ValueError:
                    code = ErrorCode.EXECUTION_WORKER_CRASHED
                raise CobraMCPError(
                    code,
                    str(resp.get("message", "Worker returned an error.")),
                    hint=resp.get("hint"),
                    retryable=resp.get("retryable"),
                    details=resp.get("details"),
                )
            healthy = False
            raise CobraMCPError(ErrorCode.EXECUTION_WORKER_CRASHED, f"Unexpected worker frame: {resp!r}")

        except asyncio.CancelledError:
            healthy = False
            logger.info("MCP cancellation received for op=%s rev=%s; terminating worker.", op, revision_id)
            raise
        except TimeoutError as exc:
            healthy = False
            raise CobraMCPError(
                ErrorCode.EXECUTION_WORKER_KILLED,
                f"Operation {op!r} exceeded Stage-2 hard deadline and worker was terminated.",
                details={"op": op, "timeout_s": timeout_s},
            ) from exc
        except EOFError as exc:
            healthy = False
            raise CobraMCPError(
                ErrorCode.EXECUTION_WORKER_CRASHED,
                f"Worker process terminated unexpectedly during {op!r}.",
            ) from exc
        finally:
            cleanup = asyncio.create_task(self._release_worker(handle, healthy=healthy))
            cleanup_interrupted = False
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    # Keep waiting through repeated caller cancellations. The
                    # pool slot is returned only after the worker is safe.
                    cleanup_interrupted = True
            if cleanup_interrupted:
                # Surface cancellation after mandatory cleanup has completed.
                raise asyncio.CancelledError
            cleanup.result()

    def shutdown_sync(self) -> None:
        """Terminate and reap all worker processes cleanly on server shutdown."""
        if self._closed:
            return
        self._closed = True
        for w in list(self._workers):
            self._kill_worker(w)
        self._workers.clear()

    async def shutdown(self) -> None:
        """Async shutdown variant that keeps process waits off the event loop."""
        async with self._pool_lock:
            if self._closed:
                workers = []
            else:
                self._closed = True
                workers = list(self._workers)
                self._workers.clear()
        await asyncio.gather(*(asyncio.to_thread(self._kill_worker, w) for w in workers))
