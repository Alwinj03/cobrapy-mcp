"""Opt-in HTTPS client strictly pinned to https://bigg.ucsd.edu."""

from __future__ import annotations

import re
import urllib.error
import urllib.request

from cobra_mcp.errors import CobraMCPError, ErrorCode
from cobra_mcp.security.network_guard import validate_bigg_url

_BIGG_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class _PinnedBiGGRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-validates every HTTP 3xx redirect target against the hardcoded BiGG HTTPS allowlist."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_bigg_url(newurl, allow_network=True)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_bigg_model_bytes(
    bigg_id: str,
    *,
    fmt: str = "xml_gz",
    allow_network: bool = False,
    base_url: str = "https://bigg.ucsd.edu",
    max_bytes: int = 25 * 1024 * 1024,
    timeout_s: float = 30.0,
) -> bytes:
    """Download a BiGG model over HTTPS when opt-in network access is enabled."""
    if not _BIGG_ID_RE.match(bigg_id):
        raise CobraMCPError(
            ErrorCode.VALIDATION_SCHEMA_ERROR,
            f"Invalid BiGG model ID: {bigg_id!r}",
        )
    ext = {"xml_gz": "xml.gz", "xml": "xml", "json": "json"}.get(fmt)
    if ext is None:
        raise CobraMCPError(
            ErrorCode.VALIDATION_SCHEMA_ERROR,
            f"Unsupported BiGG format {fmt!r}. Use 'xml_gz', 'xml', or 'json'.",
        )

    url = f"{base_url.rstrip('/')}/static/models/{bigg_id}.{ext}"
    # Always enforce the hardcoded BiGG HTTPS host allowlist (never trust caller-supplied base_url)
    validate_bigg_url(url, allow_network=allow_network)

    req = urllib.request.Request(url, headers={"User-Agent": "cobra-mcp/0.1.1"})
    opener = urllib.request.build_opener(_PinnedBiGGRedirectHandler())
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = resp.read(65_536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise CobraMCPError(
                        ErrorCode.SECURITY_XML_COMPRESSED_CAP_EXCEEDED,
                        f"BiGG download exceeded {max_bytes} bytes.",
                    )
                chunks.append(chunk)
            return b"".join(chunks)
    except CobraMCPError:
        raise
    except urllib.error.HTTPError as exc:
        raise CobraMCPError(
            ErrorCode.VALIDATION_UNKNOWN_ENTITY if exc.code == 404 else ErrorCode.SOLVER_ERROR,
            f"BiGG download failed for {bigg_id!r}: HTTP {exc.code}",
        ) from exc
    except Exception as exc:
        raise CobraMCPError(
            ErrorCode.SOLVER_ERROR,
            f"BiGG download failed for {bigg_id!r}: {exc}",
        ) from exc
