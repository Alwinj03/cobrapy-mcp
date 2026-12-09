"""Schema conformance and MCP annotations verification for all 20 tools, 14 resources, and 5 prompts."""

from __future__ import annotations

import pytest
from jsonschema import Draft202012Validator

from cobra_mcp.services.app_state import AppState

EXPECTED_TOOLS = {
    "load_bundled_model",
    "load_model_from_file",
    "load_model_from_string",
    "load_model_from_bigg",
    "manage_revisions",
    "get_model_summary",
    "query_model_entities",
    "diff_revisions",
    "edit_model",
    "run_fba",
    "run_fva",
    "run_production_envelope",
    "run_flux_sampling",
    "run_moma_or_room",
    "run_deletion_screen",
    "run_model_qc",
    "compare_flux_runs",
    "diagnose_and_verify_fixes",
    "verify_replay",
    "export_model_or_script",
}

READ_ONLY_TOOLS = {
    "get_model_summary",
    "query_model_entities",
    "diff_revisions",
    "run_fba",
    "run_fva",
    "run_production_envelope",
    "run_flux_sampling",
    "run_moma_or_room",
    "run_deletion_screen",
    "run_model_qc",
    "compare_flux_runs",
    "verify_replay",
}

EXPECTED_PROMPTS = {
    "knockout_screen",
    "media_optimization",
    "infeasibility_diagnosis",
    "model_baseline_qc",
    "flux_variability_comparison",
}


@pytest.mark.asyncio
async def test_all_tools_schemas_and_annotations(mcp_server_and_state: tuple[object, AppState]) -> None:
    server, _ = mcp_server_and_state
    tools = await server.list_tools()
    names = {t.name for t in tools}
    assert len(tools) == 20
    assert names == EXPECTED_TOOLS

    for t in tools:
        assert t.description and len(t.description) >= 20
        assert isinstance(t.input_schema, dict)
        # Validate that every tool's inputSchema is a valid JSON Schema Draft 2020-12
        Draft202012Validator.check_schema(t.input_schema)
        ann = t.annotations
        assert ann is not None, f"Missing annotations on {t.name}"
        assert isinstance(ann.read_only_hint, bool)
        assert isinstance(ann.destructive_hint, bool)
        assert isinstance(ann.idempotent_hint, bool)
        assert isinstance(ann.open_world_hint, bool)
        if t.name in READ_ONLY_TOOLS:
            assert ann.read_only_hint is True, f"{t.name} must be read_only_hint=True"
        if t.name == "load_model_from_bigg":
            assert ann.open_world_hint is True
        else:
            assert ann.open_world_hint is False
        if t.name == "manage_revisions":
            assert ann.destructive_hint is True
        else:
            assert ann.destructive_hint is False


@pytest.mark.asyncio
async def test_all_resource_templates_and_prompts_registered(mcp_server_and_state: tuple[object, AppState]) -> None:
    server, _ = mcp_server_and_state
    templates = await server.list_resource_templates()
    uris = {str(r.uri_template) for r in templates}
    assert len(templates) == 14
    assert any(u.startswith("model://") for u in uris)
    assert any(u.startswith("run://") for u in uris)
    assert any(u.startswith("script://") for u in uris)

    prompts = await server.list_prompts()
    pnames = {p.name for p in prompts}
    assert len(prompts) == 5
    assert pnames == EXPECTED_PROMPTS


@pytest.mark.asyncio
async def test_tool_output_envelope_conformance(mcp_server_and_state: tuple[object, AppState]) -> None:
    server, _ = mcp_server_and_state

    # Call a valid tool via MCPServer and verify CallToolResult + structuredContent keys
    res = await server.call_tool("load_bundled_model", {"model_name": "textbook"})
    assert res.is_error is False
    sc = res.structured_content
    assert sc is not None
    for key in ("revision_id", "sha256", "reactions_count", "metabolites_count", "truncated", "total_count", "resource_uri"):
        assert key in sc

    # Call an invalid tool request and verify ErrorEnvelope conformance
    err_res = await server.call_tool("get_model_summary", {"revision_id": "rev_000000000000"})
    assert err_res.is_error is True
    esc = err_res.structured_content
    assert esc is not None and "error" in esc
    for key in ("code", "message", "hint", "retryable"):
        assert key in esc["error"]
    assert esc["error"]["code"] == "MODEL_REVISION_NOT_FOUND"
