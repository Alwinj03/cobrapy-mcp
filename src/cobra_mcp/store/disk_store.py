"""Optional on-disk JSON store (--store-dir) with atomic writes & SHA-256 startup recovery.

Strictly zero pickle. Filenames are validated against ^(rev|run)_[0-9a-f]{12}$.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

from cobra_mcp.errors import CobraMCPError, ErrorCode
from cobra_mcp.logging_utils import get_logger

logger = get_logger(__name__)

_REV_ID_RE = re.compile(r"^rev_[0-9a-f]{12}$")
_RUN_ID_RE = re.compile(r"^run_[0-9a-f]{12}$")


class DiskStore:
    """Zero-pickle canonical JSON persistence for revisions and runs."""

    def __init__(self, store_dir: Path, *, max_disk_bytes: int = 512 * 1024 * 1024) -> None:
        resolved = store_dir.resolve()
        if resolved.exists() and not resolved.is_dir():
            raise CobraMCPError(
                ErrorCode.VALIDATION_SCHEMA_ERROR,
                f"store_dir is not a directory: {resolved}",
            )
        self.root = resolved
        self.max_disk_bytes = max_disk_bytes
        self.revisions_dir = self.root / "revisions"
        self.runs_dir = self.root / "runs"
        self.corrupt_dir = self.root / "corrupt"
        self.revisions_dir.mkdir(parents=True, exist_ok=True)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.corrupt_dir.mkdir(parents=True, exist_ok=True)

    def _atomic_write_text(self, target: Path, text: str) -> None:
        tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
        try:
            with tmp.open("w", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)

    def save_revision(self, revision_id: str, model_json: str, meta: dict[str, Any]) -> None:
        if not _REV_ID_RE.match(revision_id):
            raise CobraMCPError(ErrorCode.VALIDATION_SCHEMA_ERROR, f"Invalid revision_id: {revision_id!r}")
        self._atomic_write_text(self.revisions_dir / f"{revision_id}.json", model_json)
        self._atomic_write_text(
            self.revisions_dir / f"{revision_id}.meta.json",
            json.dumps(meta, sort_keys=True, ensure_ascii=False),
        )
        self._enforce_quota()

    def delete_revision(self, revision_id: str) -> None:
        if not _REV_ID_RE.match(revision_id):
            return
        (self.revisions_dir / f"{revision_id}.json").unlink(missing_ok=True)
        (self.revisions_dir / f"{revision_id}.meta.json").unlink(missing_ok=True)

    def save_run(self, run_id: str, payload: dict[str, Any]) -> None:
        if not _RUN_ID_RE.match(run_id):
            raise CobraMCPError(ErrorCode.VALIDATION_SCHEMA_ERROR, f"Invalid run_id: {run_id!r}")
        self._atomic_write_text(
            self.runs_dir / f"{run_id}.json",
            json.dumps(payload, ensure_ascii=False),
        )
        self._enforce_quota()

    def quarantine(self, path: Path, reason: str) -> None:
        logger.warning("Quarantining corrupt store file %s: %s", path.name, reason)
        dest = self.corrupt_dir / f"{path.name}.{uuid.uuid4().hex[:6]}"
        try:
            shutil.move(str(path), str(dest))
        except Exception:
            path.unlink(missing_ok=True)

    def iter_stored_revisions(self) -> list[tuple[Path, Path]]:
        pairs: list[tuple[Path, Path]] = []
        for meta_path in sorted(self.revisions_dir.glob("rev_*.meta.json")):
            rev_id = meta_path.name.removesuffix(".meta.json")
            model_path = self.revisions_dir / f"{rev_id}.json"
            if not _REV_ID_RE.match(rev_id) or not model_path.exists():
                self.quarantine(meta_path, "missing paired model json or invalid id")
                continue
            pairs.append((model_path, meta_path))
        return pairs

    def iter_stored_runs(self) -> list[Path]:
        result: list[Path] = []
        for run_path in sorted(self.runs_dir.glob("run_*.json")):
            run_id = run_path.stem
            if not _RUN_ID_RE.match(run_id):
                self.quarantine(run_path, "invalid run_id filename")
                continue
            result.append(run_path)
        return result

    def _enforce_quota(self) -> None:
        files = [
            p for d in (self.runs_dir, self.revisions_dir) for p in d.glob("*.json") if p.is_file()
        ]
        total = sum(p.stat().st_size for p in files)
        if total <= self.max_disk_bytes:
            return
        # Prune oldest run files first
        run_files = sorted(self.runs_dir.glob("run_*.json"), key=lambda p: p.stat().st_mtime)
        for rf in run_files:
            if total <= self.max_disk_bytes:
                break
            sz = rf.stat().st_size
            rf.unlink(missing_ok=True)
            total -= sz
