"""Runtime configuration for cobra-mcp (immutable defaults + env/CLI overrides)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return int(raw.strip())


def _env_csv(name: str) -> list[str]:
    raw = os.getenv(name, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass(slots=True)
class RuntimeConfig:
    """Validated runtime settings for the cobra-mcp server."""

    workspace_root: Optional[Path] = None
    store_dir: Optional[Path] = None
    allow_network: bool = False
    bigg_base_url: str = "https://bigg.ucsd.edu"
    default_solver: str = "glpk"

    # Hard wire-envelope & model/file caps
    max_response_bytes: int = 32_768
    max_compressed_bytes: int = 25 * 1024 * 1024  # 25 MiB
    max_decompressed_bytes: int = 100 * 1024 * 1024  # 100 MiB
    max_model_entities: int = 20_000  # len(reactions) + len(metabolites)

    # Store caps
    max_total_revisions: int = 64
    max_total_entities: int = 200_000
    max_runs: int = 256
    max_run_bytes: int = 256 * 1024 * 1024  # 256 MiB
    run_ttl_seconds: int = 3600
    max_disk_bytes: int = 512 * 1024 * 1024  # 512 MiB

    # Hybrid execution & worker pool
    worker_pool_size: int = field(default_factory=lambda: min(4, max(1, (os.cpu_count() or 2) - 1)))
    prewarm_workers: int = 0
    max_models_per_worker: int = 8
    max_entities_per_worker: int = 40_000
    in_process_entity_limit: int = 5_000
    # Small-model FBA uses the fast lane with the public default timeout.
    in_process_timeout_limit_s: float = 30.0

    # HTTP transport settings
    http_host: str = "127.0.0.1"
    http_port: int = 8000
    allow_non_localhost_http: bool = False
    allowed_hosts: list[str] = field(default_factory=list)
    allowed_origins: list[str] = field(default_factory=list)
    max_http_request_body_size: int = 4 * 1024 * 1024

    # Logging
    log_level: str = "INFO"

    def __post_init__(self) -> None:
        if isinstance(self.prewarm_workers, bool) or not isinstance(self.prewarm_workers, int):
            raise ValueError("prewarm_workers must be a non-negative integer")
        if self.prewarm_workers < 0:
            raise ValueError("prewarm_workers must be a non-negative integer")
        if self.prewarm_workers > self.worker_pool_size:
            raise ValueError("prewarm_workers cannot exceed worker_pool_size")

    @classmethod
    def from_env(cls) -> "RuntimeConfig":
        """Build configuration from COBRA_MCP_* environment variables."""
        ws = os.getenv("COBRA_MCP_WORKSPACE_ROOT")
        sd = os.getenv("COBRA_MCP_STORE_DIR")
        return cls(
            workspace_root=Path(ws).resolve() if ws and ws.strip() else None,
            store_dir=Path(sd).resolve() if sd and sd.strip() else None,
            allow_network=_env_bool("COBRA_MCP_ALLOW_NETWORK", False),
            bigg_base_url=os.getenv("COBRA_MCP_BIGG_BASE_URL", "https://bigg.ucsd.edu").rstrip("/"),
            default_solver=os.getenv("COBRA_MCP_DEFAULT_SOLVER", "glpk"),
            max_response_bytes=_env_int("COBRA_MCP_MAX_RESPONSE_BYTES", 32_768),
            max_total_revisions=_env_int("COBRA_MCP_MAX_REVISIONS", 64),
            max_runs=_env_int("COBRA_MCP_MAX_RUNS", 256),
            run_ttl_seconds=_env_int("COBRA_MCP_RUN_TTL_SECONDS", 3600),
            worker_pool_size=_env_int(
                "COBRA_MCP_WORKER_POOL_SIZE",
                min(4, max(1, (os.cpu_count() or 2) - 1)),
            ),
            prewarm_workers=_env_int("COBRA_MCP_PREWARM_WORKERS", 0),
            http_host=os.getenv("COBRA_MCP_HTTP_HOST", "127.0.0.1"),
            http_port=_env_int("COBRA_MCP_HTTP_PORT", 8000),
            allow_non_localhost_http=_env_bool("COBRA_MCP_ALLOW_NON_LOCALHOST_HTTP", False),
            allowed_hosts=_env_csv("COBRA_MCP_ALLOWED_HOSTS"),
            allowed_origins=_env_csv("COBRA_MCP_ALLOWED_ORIGINS"),
            log_level=os.getenv("COBRA_MCP_LOG_LEVEL", "INFO").upper(),
        )
