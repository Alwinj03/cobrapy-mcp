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
        self._pool_available = asyncio.Event()
        self._closed = False

    def _spawn_worker(self) -> _WorkerHandle:
        proc = subprocess.Popen(
            [sys.executable, "-m", "cobra_mcp.executor.worker_main"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        return _WorkerHandle(proc=proc, cached_revisions=deque(maxlen=self._max_models_per_worker))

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

    async def _acquire_worker(self, revision_id: str) -> _WorkerHandle:
        while True:
            async with self._pool_lock:
                if self._closed:
                    raise CobraMCPError(ErrorCode.EXECUTION_WORKER_CRASHED, "WorkerPool is shut down.")
                self._workers = [w for w in self._workers if w.is_alive()]

                # Prefer idle workers with this revision already cached.
                for worker in self._workers:
                    if not worker.busy and revision_id in worker.cached_revisions:
                        worker.busy = True
                        return worker
                for worker in self._workers:
                    if not worker.busy:
                        worker.busy = True
                        return worker
                if len(self._workers) < self._pool_size:
                    try:
                        worker = self._spawn_worker()
                    except Exception:
                        self._pool_available.set()
                        raise
                    worker.busy = True
                    self._workers.append(worker)
                    return worker

                # Clear while holding the same lock used by _release_worker so a
                # release cannot be lost between checking capacity and waiting.
                self._pool_available.clear()
            await self._pool_available.wait()

    async def _release_worker(self, handle: _WorkerHandle, *, healthy: bool) -> None:
        async with self._pool_lock:
            if not healthy:
                self._kill_worker(handle)
                if handle in self._workers:
                    self._workers.remove(handle)
            else:
                handle.busy = False
            self._pool_available.set()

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
        handle = await self._acquire_worker(revision_id)
        healthy = True
        try:
            # Ensure revision is cached in worker
            if revision_id not in handle.cached_revisions:
                load_resp = await self._send_and_read(
                    handle,
                    {"type": "load_revision", "job_id": uuid.uuid4().hex[:8], "revision_id": revision_id, "model_json": model_json},
                    hard_deadline_s=30.0,
                )
                if load_resp.get("type") != "revision_ready":
                    healthy = False
                    raise CobraMCPError(
                        ErrorCode.EXECUTION_WORKER_CRASHED,
                        f"Worker failed to hydrate revision {revision_id}: {load_resp.get('message')}",
                    )
                handle.cached_revisions.append(revision_id)

            # Stage-2 hard-kill deadline incorporates verified ~2x GLPK tm_lim headroom
            hard_deadline = max(2.5 * float(timeout_s) + 2.0, float(timeout_s) + 5.0)
            resp = await self._send_and_read(
                handle,
                {"type": "run_op", "job_id": uuid.uuid4().hex[:8], "revision_id": revision_id, "op": op, "params": params},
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
            await self._release_worker(handle, healthy=healthy)

    def shutdown_sync(self) -> None:
        """Terminate and reap all worker processes cleanly on server shutdown."""
        self._closed = True
        self._pool_available.set()
        for w in list(self._workers):
            self._kill_worker(w)
        self._workers.clear()
