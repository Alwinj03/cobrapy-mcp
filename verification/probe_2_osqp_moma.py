"""Milestone 2 Probe: Isolated .venv, OSQP/[qp]/hybrid MOMA, and MCP SDK inspection.

Verifies:
1. Execution inside isolated `.venv` (not global Python) and exact installed versions.
2. `optlang==1.9.1` metadata extras (`qp` absent) and Phase A MOMA (`osqp` without `highspy`).
3. Phase B MOMA (`osqp` + `highspy` via `optlang.hybrid_interface`) vs GLPK linear MOMA control.
4. `mcp` Python SDK surface (`MCPServer` / `FastMCP` rename, `Server`, `ToolAnnotations`,
   `structuredContent`/`content` serialization, `Resource`/`Prompt` templates, `list_roots`,
   and Streamable HTTP `TransportSecuritySettings`).
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.metadata as importlib_metadata
import inspect
import json
import math
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any

from pydantic import BaseModel


EXPECTED_VENV_DIR = Path(__file__).resolve().parent.parent / ".venv"


def _dist_version(dist_name: str) -> str:
    try:
        return importlib_metadata.version(dist_name)
    except importlib_metadata.PackageNotFoundError:
        return "NOT INSTALLED"


def check_environment_isolation() -> None:
    print("=== 1. Environment Isolation & Installed Versions ===")
    prefix_path = Path(sys.prefix).resolve()
    base_prefix_path = Path(sys.base_prefix).resolve()
    expected_path = EXPECTED_VENV_DIR.resolve()

    print(f"sys.executable: {sys.executable}")
    print(f"sys.prefix:     {prefix_path}")
    print(f"sys.base_prefix:{base_prefix_path}")

    assert prefix_path != base_prefix_path, (
        f"Expected isolated venv, but sys.prefix == sys.base_prefix ({prefix_path})"
    )
    assert prefix_path == expected_path, (
        f"Expected sys.prefix={expected_path}, got {prefix_path}"
    )

    packages = [
        "cobra",
        "optlang",
        "swiglpk",
        "scipy",
        "python-libsbml",
        "pydantic",
        "lxml",
        "osqp",
        "mcp",
        "mcp-types",
        "highspy",
    ]
    for pkg in packages:
        print(f"  {pkg:<16} == {_dist_version(pkg)}")

    optlang_meta = importlib_metadata.metadata("optlang")
    provides_extras = optlang_meta.get_all("Provides-Extra") or []
    print(f"optlang=={_dist_version('optlang')} Provides-Extra: {provides_extras}")
    assert "qp" not in provides_extras, "Unexpected 'qp' extra found in optlang metadata"


def _run_moma_probe_inprocess(linear: bool) -> dict[str, Any]:
    import cobra
    from cobra.flux_analysis import add_moma, moma, pfba
    from cobra.util import solver as sutil

    wt_model = cobra.io.load_model("textbook")
    wt_sol = pfba(wt_model)

    ko_model = wt_model.copy()
    ko_model.reactions.get_by_id("PFK").knock_out()

    result: dict[str, Any] = {
        "linear": linear,
        "initial_solver_type": str(type(ko_model.solver)),
        "initial_interface": sutil.interface_to_str(ko_model.problem),
    }

    try:
        # Inspect the solver actually selected inside `with model:` during MOMA
        ko_ctx = ko_model.copy()
        with ko_ctx:
            add_moma(ko_ctx, solution=wt_sol, linear=linear)
            active_solver_type = str(type(ko_ctx.solver))
            active_interface = sutil.interface_to_str(ko_ctx.problem)
            ctx_sol = ko_ctx.optimize()

        sol = moma(ko_model, solution=wt_sol, linear=linear)
        key_rxns = ["Biomass_Ecoli_core", "PFK", "PYK", "EX_glc__D_e"]
        result.update(
            {
                "ok": True,
                "status": sol.status,
                "objective_value": float(sol.objective_value),
                "ctx_objective_value": float(ctx_sol.objective_value),
                "active_solve_solver_type": active_solver_type,
                "active_solve_interface": active_interface,
                "post_moma_solver_type": str(type(ko_model.solver)),
                "post_moma_interface": sutil.interface_to_str(ko_model.problem),
                "fluxes": {r: float(sol.fluxes[r]) for r in key_rxns},
            }
        )
    except Exception as exc:  # noqa: BLE001
        result.update(
            {
                "ok": False,
                "post_moma_solver_type": str(type(ko_model.solver)),
                "post_moma_interface": sutil.interface_to_str(ko_model.problem),
                "error_type": f"{type(exc).__module__}.{type(exc).__name__}",
                "error_message": str(exc),
                "traceback": traceback.format_exc(),
            }
        )
    return result


def run_phase_a_without_highspy() -> None:
    print("\n=== 2. Phase A: osqp without highspy ===")
    highspy_present = _dist_version("highspy") != "NOT INSTALLED"

    if not highspy_present:
        print("Mode: NATIVE (highspy is NOT installed in .venv)")
        import cobra.util.solver as sutil
        import optlang

        print(f"optlang.available_solvers: {optlang.available_solvers}")
        print(f"cobra.util.solver.solvers: {sorted(sutil.solvers.keys())}")
        print(f"cobra.util.solver.qp_solvers: {sutil.qp_solvers}")

        res_qp = _run_moma_probe_inprocess(linear=False)
        print("moma(linear=False) result:", json.dumps(res_qp, indent=2))
        assert not res_qp["ok"], "Expected quadratic MOMA without highspy to fail"
        return

    print("Mode: ISOLATED SUBPROCESS (highspy installed in .venv; blocking highspy import prior to optlang)")
    child_code = """
import importlib.abc, json, sys, traceback

class BlockHighspyFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname == "highspy" or fullname.startswith("highspy."):
            raise ModuleNotFoundError("Blocked highspy for Phase A probe", name=fullname)
        return None

sys.meta_path.insert(0, BlockHighspyFinder())

import optlang
import cobra
from cobra.flux_analysis import moma, pfba
from cobra.util import solver as sutil

wt_model = cobra.io.load_model("textbook")
wt_sol = pfba(wt_model)
ko_model = wt_model.copy()
ko_model.reactions.get_by_id("PFK").knock_out()

payload = {
    "optlang_available_solvers": optlang.available_solvers,
    "cobra_solvers": sorted(sutil.solvers.keys()),
    "cobra_qp_solvers": list(sutil.qp_solvers),
}
try:
    sol = moma(ko_model, solution=wt_sol, linear=False)
    payload["moma_ok"] = True
    payload["status"] = sol.status
    payload["objective_value"] = float(sol.objective_value)
except Exception as exc:
    payload["moma_ok"] = False
    payload["error_type"] = f"{type(exc).__module__}.{type(exc).__name__}"
    payload["error_message"] = str(exc)

print(json.dumps(payload, indent=2))
"""
    proc = subprocess.run(
        [sys.executable, "-c", child_code],
        capture_output=True,
        text=True,
        check=True,
    )
    print(proc.stdout.strip())
    data = json.loads(proc.stdout)
    assert data["optlang_available_solvers"]["OSQP"] is True
    assert data["optlang_available_solvers"]["HIGHS"] is False
    assert data["moma_ok"] is False


def run_glpk_linear_moma_control() -> dict[str, Any]:
    print("\n=== 3. Positive Control: Linear MOMA on GLPK (linear=True) ===")
    res_lin = _run_moma_probe_inprocess(linear=True)
    print(json.dumps(res_lin, indent=2))
    assert res_lin["ok"], f"Linear MOMA control failed: {res_lin}"
    assert res_lin["status"] == "optimal"
    assert math.isfinite(res_lin["objective_value"])
    return res_lin


def run_phase_b_with_highspy(linear_ctrl: dict[str, Any]) -> None:
    print("\n=== 4. Phase B: osqp + highspy (optlang.hybrid_interface) ===")
    if _dist_version("highspy") == "NOT INSTALLED":
        print("Phase B: SKIPPED (highspy is not installed in .venv)")
        return

    import cobra.util.solver as sutil
    import optlang

    print(f"highspy version:           {_dist_version('highspy')}")
    print(f"optlang.available_solvers: {optlang.available_solvers}")
    print(f"cobra.util.solver.solvers: {sorted(sutil.solvers.keys())}")
    print(f"cobra.util.solver.qp_solvers: {sutil.qp_solvers}")

    assert optlang.available_solvers["OSQP"] is True
    assert optlang.available_solvers["HIGHS"] is True
    assert "hybrid" in sutil.solvers

    res_qp = _run_moma_probe_inprocess(linear=False)
    print("moma(linear=False) result:", json.dumps(res_qp, indent=2))

    if res_qp["ok"]:
        assert res_qp["active_solve_interface"] == "hybrid", (
            f"Expected active 'hybrid' interface inside moma(), got {res_qp['active_solve_interface']}"
        )
        assert res_qp["post_moma_interface"] == "glpk", (
            f"Expected context-manager restoration to 'glpk', got {res_qp['post_moma_interface']}"
        )
        assert res_qp["status"] == "optimal", f"Unexpected status: {res_qp['status']}"
        assert math.isfinite(res_qp["objective_value"]), "Non-finite QP objective"
        assert math.isclose(
            res_qp["objective_value"],
            res_qp["ctx_objective_value"],
            rel_tol=1e-6,
            abs_tol=1e-6,
        ), "moma() vs add_moma()+optimize() objective mismatch"
        print("Comparison vs GLPK linear MOMA control:")
        print(
            f"  linear=True  (glpk):   obj={linear_ctrl['objective_value']:.6f}, "
            f"Biomass={linear_ctrl['fluxes']['Biomass_Ecoli_core']:.6f}, "
            f"PYK={linear_ctrl['fluxes']['PYK']:.6f}"
        )
        print(
            f"  linear=False (hybrid): obj={res_qp['objective_value']:.6f}, "
            f"Biomass={res_qp['fluxes']['Biomass_Ecoli_core']:.6f}, "
            f"PYK={res_qp['fluxes']['PYK']:.6f}"
        )
    else:
        print(
            f"Phase B quadratic MOMA failed cleanly with {res_qp['error_type']}: "
            f"{res_qp['error_message']}"
        )


class _ProbeOutput(BaseModel):
    revision_id: str
    objective_value: float
    truncated: bool = False


async def _inspect_mcp_async() -> None:
    import mcp
    import mcp.types as types
    from mcp.server import MCPServer, Server
    from mcp.server.session import ServerSession
    from mcp.server.transport_security import TransportSecuritySettings

    print(f"mcp version:       {_dist_version('mcp')}")
    print(f"mcp-types version: {_dist_version('mcp-types')}")

    # Check FastMCP vs MCPServer rename in mcp 2.x
    try:
        importlib.import_module("mcp.server.fastmcp")
        fastmcp_status = "present"
    except ModuleNotFoundError as exc:
        fastmcp_status = f"ModuleNotFoundError: {exc}"
    print(f"mcp.server.fastmcp: {fastmcp_status}")
    print(f"mcp.server.MCPServer: {MCPServer}")
    print(f"mcp.server.Server:    {Server}")

    print("ToolAnnotations fields:")
    for fname, finfo in types.ToolAnnotations.model_fields.items():
        print(f"  {fname} (alias={finfo.alias}): {finfo.annotation}")

    srv = MCPServer("probe-cobrapy-mcp")

    @srv.tool(
        name="probe_fba",
        description="Run probe FBA",
        annotations=types.ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    )
    def probe_fba(revision_id: str) -> _ProbeOutput:
        return _ProbeOutput(revision_id=revision_id, objective_value=0.873922)

    @srv.resource("model://{revision_id}/summary", mime_type="application/json")
    def model_summary(revision_id: str) -> str:
        return json.dumps({"revision_id": revision_id, "reactions": 95})

    @srv.prompt(description="Diagnose infeasibility")
    def infeasibility_diagnosis(revision_id: str) -> str:
        return f"Inspect model://{revision_id}/summary and run counterfactual checks."

    tools = await srv.list_tools()
    assert len(tools) == 1
    tool_dump = tools[0].model_dump(by_alias=True, exclude_none=True)
    print("Registered tool schema + annotations:", json.dumps(tool_dump, indent=2))

    call_res = await srv.call_tool("probe_fba", {"revision_id": "rev_0001"})
    wire_json = call_res.model_dump_json(by_alias=True, exclude_none=True)
    print("CallToolResult type:", type(call_res).__name__)
    print("CallToolResult content:", call_res.content)
    print("CallToolResult structuredContent:", call_res.structured_content)
    print(f"CallToolResult serialized wire bytes (UTF-8): {len(wire_json.encode('utf-8'))}")

    templates = await srv.list_resource_templates()
    print(
        "Resource templates:",
        json.dumps([t.model_dump(by_alias=True, exclude_none=True) for t in templates], indent=2),
    )
    read_res = await srv.read_resource("model://rev_0001/summary")
    print("read_resource result:", read_res)

    prompts = await srv.list_prompts()
    print(
        "Prompts:",
        json.dumps([p.model_dump(by_alias=True, exclude_none=True) for p in prompts], indent=2),
    )
    prompt_res = await srv.get_prompt("infeasibility_diagnosis", {"revision_id": "rev_0001"})
    print("get_prompt result:", prompt_res)

    # Roots capability & ServerSession.list_roots
    print("RootsCapability fields:", types.RootsCapability.model_fields)
    print("ListRootsResult fields:", types.ListRootsResult.model_fields)
    print("ServerSession.list_roots sig:", inspect.signature(ServerSession.list_roots))

    # Streamable HTTP & DNS-rebinding security
    default_ts = TransportSecuritySettings()
    print("TransportSecuritySettings defaults:", default_ts.model_dump())
    print(
        "MCPServer.streamable_http_app sig:",
        inspect.signature(MCPServer.streamable_http_app),
    )
    # Check MCPServer default ResourceSecurity
    print(
        "MCPServer.__init__ resource_security default:",
        inspect.signature(MCPServer.__init__).parameters["resource_security"].default,
    )
    assert default_ts.enable_dns_rebinding_protection is True


def inspect_mcp_sdk() -> None:
    print("\n=== 5. MCP Python SDK Inspection ===")
    asyncio.run(_inspect_mcp_async())


def main() -> int:
    check_environment_isolation()
    run_phase_a_without_highspy()
    linear_ctrl = run_glpk_linear_moma_control()
    run_phase_b_with_highspy(linear_ctrl)
    inspect_mcp_sdk()
    print("\nPROBE_2_STATUS: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
