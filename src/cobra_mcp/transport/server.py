"""MCPServer factory, lifespan management, and worker cleanup."""

from __future__ import annotations

import atexit
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

from mcp.server.mcpserver import MCPServer

from cobra_mcp import __version__
from cobra_mcp.config import RuntimeConfig
from cobra_mcp.logging_utils import get_logger
from cobra_mcp.prompts.workflows import register_prompts
from cobra_mcp.resources.register import register_resources
from cobra_mcp.services.app_state import AppState
from cobra_mcp.tools.register import register_tools

logger = get_logger(__name__)


def create_server(config: Optional[RuntimeConfig] = None) -> tuple[MCPServer, AppState]:
    """Instantiate and wire MCPServer + AppState with graceful shutdown cleanup."""
    cfg = config or RuntimeConfig.from_env()
    state = AppState(cfg)

    @asynccontextmanager
    async def _lifespan(_srv: MCPServer) -> AsyncIterator[dict[str, object]]:
        logger.info("cobra-mcp %s starting (default_solver=%s)", __version__, cfg.default_solver)
        try:
            await state.prewarm()
            yield {"state": state}
        finally:
            logger.info("cobra-mcp shutting down worker pool...")
            await state.shutdown_async()
            logger.info("cobra-mcp shutdown complete.")

    atexit.register(state.shutdown)

    server = MCPServer(
        name="cobra-mcp",
        version=__version__,
        instructions=(
            "COBRApy constraint-based metabolic modeling MCP server. Models are immutable content-addressed "
            "revisions (rev_...). Use load_bundled_model, load_model_from_file, or load_model_from_string first, "
            "apply changes atomically with edit_model, analyze with run_fba/run_fva/run_flux_sampling/run_deletion_screen/"
            "run_model_qc/compare_flux_runs, diagnose non-optimal models with diagnose_and_verify_fixes, and verify "
            "reproducibility via verify_replay and script://{run_id}/replay.py."
        ),
        lifespan=_lifespan,
    )

    register_tools(server, state)
    register_resources(server, state)
    register_prompts(server)
    return server, state
