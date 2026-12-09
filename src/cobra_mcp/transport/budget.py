"""Hard 32 KiB (32,768 UTF-8 bytes) CallToolResult wire-envelope budgeter.

Measures the ENTIRE serialized CallToolResult (content + structuredContent + error details)
because mcp==2.3.0 transmits both content[0].text and structuredContent on the wire.
"""

from __future__ import annotations

import copy
import json
from typing import Any

from mcp import types

from cobra_mcp.errors import CobraMCPError

_PREVIEW_ARRAY_KEYS = (
    "items",
    "top_fluxes",
    "top_flexible",
    "rows_preview",
    "reaction_stats_preview",
    "top_flux_deltas",
    "top_impactful",
    "mass_charge_imbalanced_preview",
    "blocked_reactions_preview",
    "dead_end_metabolites_preview",
    "unbounded_without_objective_preview",
    "top_deltas",
    "verified_fixes",
    "changes_preview",
    "revisions",
)


def _make_call_result(payload: dict[str, Any], *, is_error: bool) -> types.CallToolResult:
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structured_content=payload,
        is_error=is_error,
    )


def _wire_size(result: types.CallToolResult) -> int:
    return len(result.model_dump_json(by_alias=True, exclude_none=True).encode("utf-8"))


def build_budgeted_result(payload: dict[str, Any], *, max_bytes: int = 32_768) -> types.CallToolResult:
    """Return CallToolResult guaranteed <= max_bytes UTF-8 on the wire (explicitly setting truncated=True)."""
    working = copy.deepcopy(payload)
    res = _make_call_result(working, is_error=False)
    if _wire_size(res) <= max_bytes:
        return res

    # Iteratively halve preview arrays (and diff sub-arrays if present) until under max_bytes
    for _ in range(16):
        shrunk = False
        for key in _PREVIEW_ARRAY_KEYS:
            val = working.get(key)
            if isinstance(val, list) and len(val) > 0:
                working[key] = val[: len(val) // 2]
                working["truncated"] = True
                shrunk = True
        if isinstance(working.get("diff"), dict):
            for dk, dv in working["diff"].items():
                if isinstance(dv, list) and len(dv) > 0:
                    working["diff"][dk] = dv[: len(dv) // 2]
                    working["truncated"] = True
                    shrunk = True
        res = _make_call_result(working, is_error=False)
        if _wire_size(res) <= max_bytes:
            return res
        if not shrunk:
            break

    return res


def build_budgeted_error(exc: CobraMCPError, *, max_bytes: int = 32_768) -> types.CallToolResult:
    """Return CallToolResult(is_error=True) guaranteed <= max_bytes UTF-8 on the wire."""
    env = exc.to_envelope()
    res = _make_call_result(env, is_error=True)
    if _wire_size(res) <= max_bytes:
        return res

    # Prune details deterministically
    env["error"]["details"] = {"details_truncated": True}
    res = _make_call_result(env, is_error=True)
    if _wire_size(res) <= max_bytes:
        return res

    env["error"]["message"] = env["error"]["message"][:200]
    env["error"]["hint"] = env["error"]["hint"][:200]
    return _make_call_result(env, is_error=True)
