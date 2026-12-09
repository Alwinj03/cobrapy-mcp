"""Bounded FIFO + TTL artifact store for run://{run_id}/... payloads."""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Optional

from cobra_mcp.errors import CobraMCPError, ErrorCode
from cobra_mcp.store.disk_store import DiskStore


@dataclass(slots=True)
class RunEntry:
    run_id: str
    run_type: str
    revision_id: str
    solver: str
    parameters: dict[str, Any]
    created_at: float
    summary: dict[str, Any]
    artifacts: dict[str, Any] = field(default_factory=dict)
    size_bytes: int = 0
    cobra_version: str = ""
    optlang_version: str = ""
    seed: Optional[int] = None


class RunStore:
    """Thread-safe bounded FIFO + TTL store for analysis run results."""

    def __init__(
        self,
        *,
        max_runs: int = 256,
        max_bytes: int = 256 * 1024 * 1024,
        ttl_seconds: int = 3600,
        disk_store: Optional[DiskStore] = None,
    ) -> None:
        self._max_runs = max_runs
        self._max_bytes = max_bytes
        self._ttl_seconds = ttl_seconds
        self._disk = disk_store
        self._lock = threading.RLock()
        self._entries: OrderedDict[str, RunEntry] = OrderedDict()
        self._evicted_ids: set[str] = set()
        self._total_bytes = 0

        if self._disk is not None:
            self._recover_from_disk()

    def _recover_from_disk(self) -> None:
        assert self._disk is not None
        now = time.time()
        for run_path in self._disk.iter_stored_runs():
            try:
                raw = run_path.read_text(encoding="utf-8")
                data = json.loads(raw)
                created = float(data["created_at"])
                if now - created > self._ttl_seconds:
                    run_path.unlink(missing_ok=True)
                    continue
                entry = RunEntry(
                    run_id=data["run_id"],
                    run_type=data["run_type"],
                    revision_id=data["revision_id"],
                    solver=data["solver"],
                    parameters=data.get("parameters", {}),
                    created_at=created,
                    summary=data.get("summary", {}),
                    artifacts=data.get("artifacts", {}),
                    size_bytes=len(raw.encode("utf-8")),
                    cobra_version=data.get("cobra_version", ""),
                    optlang_version=data.get("optlang_version", ""),
                    seed=data.get("seed"),
                )
                self._entries[entry.run_id] = entry
                self._total_bytes += entry.size_bytes
            except Exception as exc:
                self._disk.quarantine(run_path, f"run recovery error: {exc}")

    def create(
        self,
        *,
        run_type: str,
        revision_id: str,
        solver: str,
        parameters: dict[str, Any],
        summary: dict[str, Any],
        artifacts: dict[str, Any],
        cobra_version: str = "",
        optlang_version: str = "",
        seed: Optional[int] = None,
    ) -> RunEntry:
        raw_id = hashlib.sha256(f"{run_type}:{revision_id}:{time.time_ns()}:{uuid.uuid4().hex}".encode()).hexdigest()[:12]
        run_id = f"run_{raw_id}"
        serialized = json.dumps(
            {
                "run_id": run_id,
                "run_type": run_type,
                "revision_id": revision_id,
                "solver": solver,
                "parameters": parameters,
                "created_at": time.time(),
                "summary": summary,
                "artifacts": artifacts,
                "cobra_version": cobra_version,
                "optlang_version": optlang_version,
                "seed": seed,
            },
            ensure_ascii=False,
        )
        size_bytes = len(serialized.encode("utf-8"))
        entry = RunEntry(
            run_id=run_id,
            run_type=run_type,
            revision_id=revision_id,
            solver=solver,
            parameters=parameters,
            created_at=time.time(),
            summary=summary,
            artifacts=artifacts,
            size_bytes=size_bytes,
            cobra_version=cobra_version,
            optlang_version=optlang_version,
            seed=seed,
        )
        with self._lock:
            self._prune_expired()
            self._entries[run_id] = entry
            self._total_bytes += size_bytes
            self._evict_if_needed()
            if self._disk is not None:
                self._disk.save_run(
                    run_id,
                    {
                        "run_id": entry.run_id,
                        "run_type": entry.run_type,
                        "revision_id": entry.revision_id,
                        "solver": entry.solver,
                        "parameters": entry.parameters,
                        "created_at": entry.created_at,
                        "summary": entry.summary,
                        "artifacts": entry.artifacts,
                        "cobra_version": entry.cobra_version,
                        "optlang_version": entry.optlang_version,
                        "seed": entry.seed,
                    },
                )
        return entry

    def get(self, run_id: str) -> RunEntry:
        with self._lock:
            self._prune_expired()
            entry = self._entries.get(run_id)
            if entry is not None:
                return entry
            if run_id in self._evicted_ids:
                raise CobraMCPError(
                    ErrorCode.RESOURCE_RUN_EXPIRED,
                    f"Run {run_id!r} expired or was evicted from RunStore.",
                )
            raise CobraMCPError(
                ErrorCode.RESOURCE_RUN_NOT_FOUND,
                f"Run {run_id!r} not found in RunStore.",
            )

    def _prune_expired(self) -> None:
        cutoff = time.time() - self._ttl_seconds
        expired = [rid for rid, e in self._entries.items() if e.created_at < cutoff]
        for rid in expired:
            e = self._entries.pop(rid)
            self._total_bytes -= e.size_bytes
            self._evicted_ids.add(rid)

    def _evict_if_needed(self) -> None:
        while (
            len(self._entries) > self._max_runs
            or (self._total_bytes > self._max_bytes and len(self._entries) > 1)
        ):
            rid, e = self._entries.popitem(last=False)
            self._total_bytes -= e.size_bytes
            self._evicted_ids.add(rid)
