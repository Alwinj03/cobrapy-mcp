"""CLI entrypoint for cobra-mcp (`cobra-mcp` console script and `python -m cobra_mcp`)."""

from __future__ import annotations

import argparse
import os
import signal
import sys
from pathlib import Path

from cobra_mcp.config import RuntimeConfig
from cobra_mcp.errors import CobraMCPError
from cobra_mcp.logging_utils import configure_stderr_logging, get_logger
from cobra_mcp.transport.http_security import build_http_security_settings
from cobra_mcp.transport.server import create_server


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="cobra-mcp",
        description="Production MCP server for COBRApy constraint-based metabolic modeling.",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
        help="MCP transport (default: stdio).",
    )
    parser.add_argument("--host", default=None, help="HTTP bind host (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=None, help="HTTP bind port (default: 8000).")
    parser.add_argument("--workspace-root", default=None, help="Explicit workspace root for local file I/O.")
    parser.add_argument("--store-dir", default=None, help="Optional on-disk JSON store directory (zero pickle).")
    parser.add_argument("--allow-network", action="store_true", help="Enable opt-in HTTPS BiGG model downloads.")
    parser.add_argument(
        "--allow-non-localhost-http",
        action="store_true",
        help="Explicitly allow non-localhost HTTP bind (requires --allowed-hosts and --allowed-origins behind TLS+auth).",
    )
    parser.add_argument("--allowed-hosts", default="", help="Comma-separated allowed Host headers for HTTP.")
    parser.add_argument("--allowed-origins", default="", help="Comma-separated allowed Origin headers for HTTP.")
    parser.add_argument("--log-level", default=None, help="Stderr log level (DEBUG, INFO, WARNING, ERROR).")
    parser.add_argument(
        "--prewarm-workers",
        type=int,
        default=None,
        help="Number of idle worker processes to start before accepting requests (default: 0).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    cfg = RuntimeConfig.from_env()
    if args.workspace_root:
        cfg.workspace_root = Path(args.workspace_root).resolve()
    if args.store_dir:
        cfg.store_dir = Path(args.store_dir).resolve()
    if args.allow_network:
        cfg.allow_network = True
    if args.host:
        cfg.http_host = args.host
    if args.port is not None:
        cfg.http_port = args.port
    if args.allow_non_localhost_http:
        cfg.allow_non_localhost_http = True
    if args.allowed_hosts:
        cfg.allowed_hosts = [h.strip() for h in args.allowed_hosts.split(",") if h.strip()]
    if args.allowed_origins:
        cfg.allowed_origins = [o.strip() for o in args.allowed_origins.split(",") if o.strip()]
    if args.log_level:
        cfg.log_level = args.log_level.upper()
    if args.prewarm_workers is not None:
        cfg.prewarm_workers = args.prewarm_workers
        cfg.__post_init__()

    # Configure stderr-only structured logging BEFORE touching anything else
    configure_stderr_logging(cfg.log_level)
    logger = get_logger("cobra_mcp.cli")
    logger.info(
        "cobra-mcp CLI initialized (transport=%s, pid=%d, python=%s)",
        args.transport,
        os.getpid(),
        sys.executable,
    )
    sys.stderr.flush()

    server, state = create_server(cfg)

    def _handle_signal(signum: int, _frame: object) -> None:
        logger.info("Received signal %s; shutting down workers.", signum)
        state.shutdown()
        sys.exit(0)

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    try:
        if args.transport == "stdio":
            server.run(transport="stdio")
        else:
            import uvicorn

            sec = build_http_security_settings(cfg)
            app = server.streamable_http_app(
                host=cfg.http_host,
                transport_security=sec,
                max_request_body_size=cfg.max_http_request_body_size,
            )
            uvicorn.run(app, host=cfg.http_host, port=cfg.http_port, log_level=cfg.log_level.lower())
    except CobraMCPError as exc:
        logger.error("Startup rejected [%s]: %s | Hint: %s", exc.code.value, exc.message, exc.hint)
        state.shutdown()
        return 2
    except KeyboardInterrupt:
        state.shutdown()
        return 0
    finally:
        state.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
