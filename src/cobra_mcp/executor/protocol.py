"""Zero-pickle UTF-8 NDJSON framing helpers for worker IPC."""

from __future__ import annotations

import json
from typing import Any


def encode_frame(payload: dict[str, Any]) -> bytes:
    """Encode a JSON dict as a single UTF-8 newline-delimited frame."""
    return (json.dumps(payload, ensure_ascii=True, separators=(",", ":")) + "\n").encode("utf-8")


def decode_frame(line: bytes) -> dict[str, Any]:
    """Decode a single UTF-8 NDJSON frame."""
    return json.loads(line.decode("utf-8"))
