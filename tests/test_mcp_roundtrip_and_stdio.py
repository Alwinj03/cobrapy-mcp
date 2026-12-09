"""In-process MCPServer round-trip tests and real stdio subprocess JSON-RPC tests."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from cobra_mcp.services.app_state import AppState


def _kill_tree(pid: int) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], stdin=subprocess.DEVNULL, capture_output=True, timeout=5, check=False)
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


@pytest.mark.asyncio
async def test_in_process_mcp_roundtrip_tools_resources_prompts(mcp_server_and_state: tuple[object, AppState]) -> None:
    server, _ = mcp_server_and_state

    # Load model via MCP tool
    r_load = await server.call_tool("load_bundled_model", {"model_name": "textbook"})
    assert r_load.is_error is False
    rev0 = r_load.structured_content["revision_id"]

    # Run pFBA via MCP tool
    r_fba = await server.call_tool("run_fba", {"revision_id": rev0, "method": "pfba"})
    assert r_fba.is_error is False
    run_id = r_fba.structured_content["run_id"]
    assert abs(r_fba.structured_content["objective_value"] - 0.873922) < 1e-4

    # Read MCP resources: model://, run://, script://
    for uri in (
        f"model://{rev0}/summary",
        f"model://{rev0}/reactions",
        f"model://{rev0}/metabolites",
        f"model://{rev0}/genes",
        f"model://{rev0}/media",
        f"run://{run_id}/summary",
        f"run://{run_id}/fluxes",
        f"script://{rev0}/replay.py",
        f"script://{run_id}/replay.py",
    ):
        res_contents = await server.read_resource(uri)
        assert res_contents, f"Empty resource for {uri}"

    # Render all 5 guided prompts
    for pname, pargs in [
        ("knockout_screen", {"revision_id": rev0}),
        ("media_optimization", {"revision_id": rev0, "target_reaction_id": "EX_etoh_e"}),
        ("infeasibility_diagnosis", {"revision_id": rev0}),
        ("model_baseline_qc", {"revision_id": rev0}),
        ("flux_variability_comparison", {"base_revision_id": rev0, "target_revision_id": rev0}),
    ]:
        p = await server.get_prompt(pname, pargs)
        assert p.messages and len(p.messages) >= 1


@pytest.mark.slow
def test_real_stdio_subprocess_roundtrip_and_stdout_purity(tmp_path: Path) -> None:
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    proc = subprocess.Popen(
        [sys.executable, "-m", "cobra_mcp", "--transport", "stdio"],
        cwd=str(tmp_path),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    out_q: queue.Queue[bytes | None] = queue.Queue()
    err_lines: list[str] = []

    def _drain_out() -> None:
        assert proc.stdout is not None
        for line in iter(proc.stdout.readline, b""):
            out_q.put(line)
        out_q.put(None)

    def _drain_err() -> None:
        assert proc.stderr is not None
        for line in iter(proc.stderr.readline, b""):
            err_lines.append(line.decode("utf-8", errors="replace").rstrip())

    t_out = threading.Thread(target=_drain_out, daemon=True)
    t_err = threading.Thread(target=_drain_err, daemon=True)
    t_out.start()
    t_err.start()

    req_id = 0

    def _send(method: str, params: dict | None = None, *, notif: bool = False, timeout: float = 20.0) -> dict | None:
        nonlocal req_id
        msg: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if not notif:
            req_id += 1
            msg["id"] = req_id
        assert proc.stdin is not None
        proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
        proc.stdin.flush()
        if notif:
            return None
        deadline = time.perf_counter() + timeout
        while True:
            rem = deadline - time.perf_counter()
            assert rem > 0, f"Timed out waiting for {method}; stderr={err_lines}"
            raw = out_q.get(timeout=rem)
            assert raw is not None, f"EOF before response to {method}; stderr={err_lines}"
            parsed = json.loads(raw.decode("utf-8"))
            assert parsed.get("jsonrpc") == "2.0", f"Stdout purity violation: {raw!r}"
            if parsed.get("id") == req_id:
                return parsed

    try:
        init = _send(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest-stdio", "version": "0.1.0"},
            },
            timeout=20.0,
        )
        assert init and "result" in init
        _send("notifications/initialized", notif=True)

        tools = _send("tools/list", {})
        assert len(tools["result"]["tools"]) == 20

        r_load = _send("tools/call", {"name": "load_bundled_model", "arguments": {"model_name": "textbook"}}, timeout=30.0)
        rev0 = r_load["result"]["structuredContent"]["revision_id"]

        r_fba = _send("tools/call", {"name": "run_fba", "arguments": {"revision_id": rev0, "method": "pfba"}}, timeout=30.0)
        fba_sc = r_fba["result"]["structuredContent"]
        assert abs(fba_sc["objective_value"] - 0.873922) < 1e-4

        r_ver = _send(
            "tools/call",
            {"name": "verify_replay", "arguments": {"revision_id": rev0, "run_id": fba_sc["run_id"]}},
            timeout=60.0,
        )
        assert r_ver["result"]["structuredContent"]["verified"] is True

        proc.stdin.close()
        rc = proc.wait(timeout=10.0)
        assert rc == 0, f"Expected rc=0, got {rc}; stderr={err_lines}"
    except Exception:
        _kill_tree(proc.pid)
        raise
    finally:
        if proc.poll() is None:
            _kill_tree(proc.pid)
        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)
