"""Thread-safe immutable revision tree with content-hash dedup, collision check, & LRU."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Optional

from cobra_mcp.errors import CobraMCPError, ErrorCode
from cobra_mcp.logging_utils import get_logger
from cobra_mcp.store.disk_store import DiskStore

if TYPE_CHECKING:
    import cobra

logger = get_logger(__name__)


@dataclass(slots=True)
class RevisionEntry:
    revision_id: str
    sha256: str
    parent_revision_id: Optional[str]
    source: str
    label: str
    created_at: float
    model: cobra.Model
    model_json: str
    canonical_dict: dict[str, Any]
    canonical_bytes: bytes
    op_record: dict[str, Any] = field(default_factory=dict)

    @property
    def entity_count(self) -> int:
        return len(self.model.reactions) + len(self.model.metabolites)


class RevisionStore:
    """Immutable content-addressed revision tree with exact-equality collision check & LRU."""

    def __init__(
        self,
        *,
        max_revisions: int = 64,
        max_total_entities: int = 200_000,
        disk_store: Optional[DiskStore] = None,
    ) -> None:
        self._max_revisions = max_revisions
        self._max_total_entities = max_total_entities
        self._disk = disk_store
        self._lock = threading.RLock()
        self._entries: OrderedDict[str, RevisionEntry] = OrderedDict()
        self._async_locks: dict[str, asyncio.Lock] = {}

        if self._disk is not None:
            self._recover_from_disk()

    def _recover_from_disk(self) -> None:
        assert self._disk is not None
        pairs = self._disk.iter_stored_revisions()
        if not pairs:
            return
        from cobra.io import from_json

        from cobra_mcp.store.canonical import canonicalize_model

        for model_path, meta_path in pairs:
            try:
                model_json = model_path.read_text(encoding="utf-8")
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                model = from_json(model_json)
                snap = canonicalize_model(model)
                expected_rev = meta.get("revision_id")
                expected_sha = meta.get("sha256")
                if snap.revision_id != expected_rev or snap.sha256 != expected_sha:
                    self._disk.quarantine(model_path, "SHA-256 mismatch on recovery")
                    self._disk.quarantine(meta_path, "SHA-256 mismatch on recovery")
                    continue
                entry = RevisionEntry(
                    revision_id=snap.revision_id,
                    sha256=snap.sha256,
                    parent_revision_id=meta.get("parent_revision_id"),
                    source=str(meta.get("source", "disk_recovery")),
                    label=str(meta.get("label", model.id or snap.revision_id)),
                    created_at=float(meta.get("created_at", time.time())),
                    model=model,
                    model_json=model_json,
                    canonical_dict=snap.canonical_dict,
                    canonical_bytes=snap.canonical_bytes,
                    op_record=dict(meta.get("op_record", {})),
                )
                self._entries[entry.revision_id] = entry
                self._evict_if_needed()
            except Exception as exc:
                self._disk.quarantine(model_path, f"recovery error: {exc}")
                self._disk.quarantine(meta_path, f"recovery error: {exc}")

    def register(
        self,
        model: "cobra.Model",
        *,
        parent_revision_id: Optional[str] = None,
        source: str = "loaded",
        label: str = "",
        op_record: Optional[dict[str, Any]] = None,
        persist: bool = True,
    ) -> RevisionEntry:
        """Compute canonical hash, verify exact equality on hit, and store immutable revision."""
        from cobra.io import to_json

        from cobra_mcp.store.canonical import canonicalize_model

        snap = canonicalize_model(model)
        with self._lock:
            existing = self._entries.get(snap.revision_id)
            if existing is not None:
                if existing.sha256 != snap.sha256 or existing.canonical_bytes != snap.canonical_bytes:
                    raise CobraMCPError(
                        ErrorCode.MODEL_HASH_COLLISION,
                        f"Revision ID {snap.revision_id} matched an existing entry with non-equal canonical structure.",
                    )
                self._entries.move_to_end(snap.revision_id)
                return existing

            model_json = to_json(model)
            entry = RevisionEntry(
                revision_id=snap.revision_id,
                sha256=snap.sha256,
                parent_revision_id=parent_revision_id,
                source=source,
                label=label or model.id or snap.revision_id,
                created_at=time.time(),
                model=model,
                model_json=model_json,
                canonical_dict=snap.canonical_dict,
                canonical_bytes=snap.canonical_bytes,
                op_record=dict(op_record or {}),
            )
            self._entries[entry.revision_id] = entry
            self._evict_if_needed()

            if persist and self._disk is not None:
                meta = {
                    "revision_id": entry.revision_id,
                    "sha256": entry.sha256,
                    "parent_revision_id": entry.parent_revision_id,
                    "source": entry.source,
                    "label": entry.label,
                    "created_at": entry.created_at,
                    "op_record": entry.op_record,
                }
                self._disk.save_revision(entry.revision_id, model_json, meta)
            return entry

    def get(self, revision_id: str) -> RevisionEntry:
        with self._lock:
            entry = self._entries.get(revision_id)
            if entry is None:
                raise CobraMCPError(
                    ErrorCode.MODEL_REVISION_NOT_FOUND,
                    f"Revision {revision_id!r} not found in RevisionStore.",
                )
            self._entries.move_to_end(revision_id)
            return entry

    def get_async_lock(self, revision_id: str) -> asyncio.Lock:
        """Per-revision asyncio.Lock for in-process context-manager solves."""
        lock = self._async_locks.get(revision_id)
        if lock is None:
            lock = asyncio.Lock()
            self._async_locks[revision_id] = lock
        return lock

    def get_lineage(self, revision_id: str) -> list[RevisionEntry]:
        """Return ordered ancestor chain [root, ..., revision_id]."""
        chain: list[RevisionEntry] = []
        seen: set[str] = set()
        curr_id: Optional[str] = revision_id
        with self._lock:
            while curr_id is not None and curr_id not in seen:
                seen.add(curr_id)
                entry = self._entries.get(curr_id)
                if entry is None:
                    break
                chain.append(entry)
                curr_id = entry.parent_revision_id
        chain.reverse()
        return chain

    def list_entries(self) -> list[RevisionEntry]:
        with self._lock:
            return list(self._entries.values())

    def release(self, revision_id: str) -> bool:
        with self._lock:
            removed = self._entries.pop(revision_id, None) is not None
            self._async_locks.pop(revision_id, None)
            if removed and self._disk is not None:
                self._disk.delete_revision(revision_id)
            return removed

    def clear(self) -> int:
        with self._lock:
            n = len(self._entries)
            self._entries.clear()
            self._async_locks.clear()
            return n

    def _evict_if_needed(self) -> None:
        total_entities = sum(e.entity_count for e in self._entries.values())
        while (
            len(self._entries) > self._max_revisions
            or (total_entities > self._max_total_entities and len(self._entries) > 1)
        ):
            evicted_id, evicted = self._entries.popitem(last=False)
            self._async_locks.pop(evicted_id, None)
            total_entities -= evicted.entity_count
            logger.info("Evicted LRU revision %s (%d entities)", evicted_id, evicted.entity_count)
