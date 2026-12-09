"""HTTP transport security: 127.0.0.1 default, explicit Host/Origin DNS-rebinding guard."""

from __future__ import annotations

from mcp.server.transport_security import TransportSecuritySettings

from cobra_mcp.config import RuntimeConfig
from cobra_mcp.errors import CobraMCPError, ErrorCode
from cobra_mcp.logging_utils import get_logger

logger = get_logger(__name__)

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def build_http_security_settings(config: RuntimeConfig) -> TransportSecuritySettings:
    """Validate HTTP bind host and build explicit TransportSecuritySettings."""
    host = config.http_host.strip().lower()
    port = config.http_port

    if host in _LOOPBACK_HOSTS:
        allowed_hosts = config.allowed_hosts or [
            f"127.0.0.1:{port}",
            f"localhost:{port}",
            f"[::1]:{port}",
        ]
        allowed_origins = config.allowed_origins or [
            f"http://127.0.0.1:{port}",
            f"http://localhost:{port}",
            f"http://[::1]:{port}",
        ]
        return TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts,
            allowed_origins=allowed_origins,
        )

    # Non-localhost bind requires explicit opt-in AND explicit non-wildcard allowlists
    if not config.allow_non_localhost_http:
        raise CobraMCPError(
            ErrorCode.SECURITY_HTTP_UNSAFE_BIND,
            f"Refusing to bind HTTP to non-localhost host {config.http_host!r} without --allow-non-localhost-http.",
        )
    if not config.allowed_hosts or not config.allowed_origins:
        raise CobraMCPError(
            ErrorCode.SECURITY_HTTP_UNSAFE_BIND,
            "Non-localhost HTTP binding requires explicit --allowed-hosts and --allowed-origins (never '*').",
        )
    if "*" in config.allowed_hosts or "*" in config.allowed_origins:
        raise CobraMCPError(
            ErrorCode.SECURITY_HTTP_UNSAFE_BIND,
            "Wildcard '*' is forbidden in allowed_hosts / allowed_origins.",
        )

    logger.warning(
        "Non-localhost HTTP bind enabled (%s:%d). Ensure deployment is behind TLS + OAuth 2.1 / Bearer auth.",
        config.http_host,
        port,
    )
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=list(config.allowed_hosts),
        allowed_origins=list(config.allowed_origins),
    )
