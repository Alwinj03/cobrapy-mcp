"""Shared pytest fixtures for cobra-mcp Phase 4 verification."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from cobra_mcp.config import RuntimeConfig
from cobra_mcp.services.app_state import AppState
from cobra_mcp.transport.server import create_server


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "network: tests requiring external network access (BiGG)")
    config.addinivalue_line("markers", "slow: genome-scale or subprocess tests")


@pytest.fixture
def tmp_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    return ws


@pytest.fixture
def app_state(tmp_workspace: Path) -> AppState:
    cfg = RuntimeConfig(workspace_root=tmp_workspace, allow_network=False)
    state = AppState(cfg)
    yield state
    state.shutdown()


@pytest.fixture
async def textbook_state(app_state: AppState) -> tuple[AppState, str]:
    res = await app_state.load_bundled("textbook")
    return app_state, res["revision_id"]


@pytest.fixture(scope="module")
def salmonella_bundled_state() -> tuple[AppState, str]:
    """Module-scoped salmonella genome-scale model (~2545 rxns) to avoid repeated SBML loads."""
    import asyncio

    cfg = RuntimeConfig(allow_network=False)
    state = AppState(cfg)
    res = asyncio.run(state.load_bundled("salmonella"))
    yield state, res["revision_id"]
    state.shutdown()


@pytest.fixture
def mcp_server_and_state(tmp_workspace: Path) -> tuple[Any, AppState]:
    cfg = RuntimeConfig(workspace_root=tmp_workspace, allow_network=False)
    server, state = create_server(cfg)
    yield server, state
    state.shutdown()
