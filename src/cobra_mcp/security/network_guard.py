"""Default-deny network egress guard with strict HTTPS BiGG allowlist."""

from __future__ import annotations

from urllib.parse import urlparse

from cobra_mcp.errors import CobraMCPError, ErrorCode


def validate_bigg_url(url: str, *, allow_network: bool, allowed_base_url: str = "https://bigg.ucsd.edu") -> str:
    """Validate that network is enabled and url targets the allowed HTTPS BiGG host."""
    if not allow_network:
        raise CobraMCPError(
            ErrorCode.SECURITY_NETWORK_DISABLED,
            "Outbound network access is disabled by default.",
        )
    parsed = urlparse(url)
    allowed = urlparse(allowed_base_url)
    if parsed.scheme != "https" or allowed.scheme != "https":
        raise CobraMCPError(
            ErrorCode.SECURITY_NETWORK_HOST_FORBIDDEN,
            f"Non-HTTPS URL is forbidden: {url!r}",
        )
    if (parsed.hostname or "").lower() != (allowed.hostname or "").lower():
        raise CobraMCPError(
            ErrorCode.SECURITY_NETWORK_HOST_FORBIDDEN,
            f"Host {parsed.hostname!r} is outside the allowed host {allowed.hostname!r}.",
        )
    if parsed.port not in (None, 443, allowed.port):
        raise CobraMCPError(
            ErrorCode.SECURITY_NETWORK_HOST_FORBIDDEN,
            f"Non-standard port {parsed.port!r} is forbidden.",
        )
    return url
