"""Workspace root resolution via MCP roots capability or explicit config."""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import unquote, urlparse

from cobra_mcp.errors import CobraMCPError, ErrorCode


def _file_uri_to_path(uri: str) -> Optional[Path]:
    parsed = urlparse(uri)
    if parsed.scheme != "file":
        return None
    raw_path = unquote(parsed.path)
    # Windows file:///C:/... -> C:/...
    if len(raw_path) >= 3 and raw_path[0] == "/" and raw_path[2] == ":":
        raw_path = raw_path[1:]
    if parsed.netloc and parsed.netloc not in ("", "localhost"):
        # Reject UNC network roots
        return None
    return Path(raw_path).resolve()


class WorkspacePolicy:
    """Tracks active workspace roots; fails closed when none are configured."""

    def __init__(self, explicit_root: Optional[Path] = None) -> None:
        self._explicit_root: Optional[Path] = explicit_root.resolve() if explicit_root else None
        self._mcp_roots: list[Path] = []

    def update_mcp_roots(self, root_uris: Iterable[str]) -> None:
        resolved: list[Path] = []
        for uri in root_uris:
            p = _file_uri_to_path(uri)
            if p is not None and p.exists() and p.is_dir():
                resolved.append(p)
        self._mcp_roots = resolved

    @property
    def active_roots(self) -> list[Path]:
        if self._mcp_roots:
            return list(self._mcp_roots)
        if self._explicit_root is not None:
            return [self._explicit_root]
        return []

    def require_roots(self) -> list[Path]:
        roots = self.active_roots
        if not roots:
            raise CobraMCPError(
                ErrorCode.SECURITY_WORKSPACE_DISABLED,
                "Local filesystem access is disabled because neither MCP roots nor --workspace-root is configured.",
            )
        return roots
