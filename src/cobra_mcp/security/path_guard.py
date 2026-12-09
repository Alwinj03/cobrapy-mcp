"""Canonical path containment, symlink escape, and Windows UNC/ADS/device checks."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Sequence

from cobra_mcp.errors import CobraMCPError, ErrorCode

_WINDOWS_RESERVED_RE = re.compile(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\.|$)", re.IGNORECASE)


def _check_raw_path_safety(raw: str) -> None:
    if not raw or "\x00" in raw:
        raise CobraMCPError(
            ErrorCode.SECURITY_PATH_TRAVERSAL,
            "Path is empty or contains null bytes.",
        )
    # Reject UNC / extended device prefixes (\\server\share, \\?\..., //server/share)
    if raw.startswith("\\\\") or raw.startswith("//"):
        raise CobraMCPError(
            ErrorCode.SECURITY_PATH_TRAVERSAL,
            f"UNC or device paths are forbidden: {raw!r}",
        )
    # Treat both separator spellings as separators for traversal detection so a
    # Windows-style '..\\' path cannot evade checks when the server runs on POSIX.
    if any(part == ".." for part in raw.replace("\\", "/").split("/")):
        raise CobraMCPError(ErrorCode.SECURITY_PATH_TRAVERSAL, f"Parent traversal is forbidden: {raw!r}")

    if os.name == "nt":
        # Alternate data streams and reserved device names are Windows-specific.
        check_part = raw[2:] if (len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha()) else raw
        if ":" in check_part:
            raise CobraMCPError(
                ErrorCode.SECURITY_PATH_TRAVERSAL,
                f"Alternate data streams are forbidden: {raw!r}",
            )
        for part in Path(raw).parts:
            if _WINDOWS_RESERVED_RE.match(part):
                raise CobraMCPError(
                    ErrorCode.SECURITY_PATH_TRAVERSAL,
                    f"Reserved device filename is forbidden: {part!r}",
                )


def resolve_in_workspace(
    raw_path: str,
    roots: Sequence[Path],
    *,
    must_exist: bool = True,
) -> Path:
    """Resolve raw_path canonically and verify containment under at least one active root."""
    if not roots:
        raise CobraMCPError(
            ErrorCode.SECURITY_WORKSPACE_DISABLED,
            "Local filesystem access is disabled because no workspace root is active.",
        )
    _check_raw_path_safety(raw_path)

    candidate = Path(raw_path)
    resolved_candidates: list[Path] = []
    if candidate.is_absolute():
        resolved_candidates.append(candidate.resolve(strict=False))
    else:
        for root in roots:
            resolved_candidates.append((root / candidate).resolve(strict=False))

    for resolved in resolved_candidates:
        for root in roots:
            canonical_root = root.resolve(strict=False)
            try:
                resolved.relative_to(canonical_root)
            except ValueError:
                continue
            # Also verify realpath (resolves symlinks on all platforms)
            real_resolved = Path(os.path.realpath(resolved))
            real_root = Path(os.path.realpath(canonical_root))
            try:
                real_resolved.relative_to(real_root)
            except ValueError:
                raise CobraMCPError(
                    ErrorCode.SECURITY_PATH_TRAVERSAL,
                    f"Symlink escape detected outside workspace root for {raw_path!r}.",
                )
            if must_exist and not real_resolved.exists():
                continue
            return real_resolved

    if must_exist:
        # Distinguish traversal outside root from non-existent file inside root
        if candidate.is_absolute():
            raise CobraMCPError(
                ErrorCode.SECURITY_PATH_TRAVERSAL,
                f"Path {raw_path!r} is outside the active workspace root.",
            )
        # Check if relative path stays inside first root but simply does not exist
        first_root = roots[0].resolve(strict=False)
        target = (first_root / candidate).resolve(strict=False)
        try:
            target.relative_to(first_root)
        except ValueError:
            raise CobraMCPError(
                ErrorCode.SECURITY_PATH_TRAVERSAL,
                f"Path {raw_path!r} escapes the active workspace root.",
            )
        raise CobraMCPError(
            ErrorCode.VALIDATION_SCHEMA_ERROR,
            f"File not found inside workspace root: {raw_path!r}",
        )

    raise CobraMCPError(
        ErrorCode.SECURITY_PATH_TRAVERSAL,
        f"Path {raw_path!r} is outside the active workspace root.",
    )
