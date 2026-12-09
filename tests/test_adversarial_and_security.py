"""Adversarial, security, concurrency, timeout/cancellation, and eviction tests."""

from __future__ import annotations

import asyncio
import gzip
import os
import sys
from pathlib import Path

import pytest
from lxml import etree

from cobra_mcp.config import RuntimeConfig
from cobra_mcp.errors import CobraMCPError, ErrorCode
from cobra_mcp.security.xml_guard import validate_and_normalize_xml_bytes
from cobra_mcp.services.app_state import AppState
from cobra_mcp.transport.budget import build_budgeted_result


# ---- Workspace sandbox & path traversal ----


@pytest.mark.asyncio
async def test_workspace_disabled_blocks_file_io() -> None:
    cfg = RuntimeConfig(workspace_root=None, allow_network=False)
    state = AppState(cfg)
    try:
        with pytest.raises(CobraMCPError) as exc:
            await state.load_from_file("model.xml")
        assert exc.value.code == ErrorCode.SECURITY_WORKSPACE_DISABLED
    finally:
        state.shutdown()


@pytest.mark.asyncio
async def test_path_traversal_and_overwrite_guard(app_state: AppState, tmp_workspace: Path) -> None:
    outside = tmp_workspace.parent / "secret.xml"
    outside.write_text("<sbml/>", encoding="utf-8")

    for bad_path in ("../secret.xml", str(outside), "..\\secret.xml"):
        with pytest.raises(CobraMCPError) as exc:
            await app_state.load_from_file(bad_path)
        assert exc.value.code == ErrorCode.SECURITY_PATH_TRAVERSAL

    rev0 = (await app_state.load_bundled("textbook"))["revision_id"]
    await app_state.export_artifact(rev0, path="out.json", artifact_type="json", overwrite=False)
    with pytest.raises(CobraMCPError) as exc2:
        await app_state.export_artifact(rev0, path="out.json", artifact_type="json", overwrite=False)
    assert exc2.value.code == ErrorCode.VALIDATION_FILE_EXISTS


# ---- Network guard ----


@pytest.mark.asyncio
async def test_bigg_network_disabled_by_default(app_state: AppState) -> None:
    with pytest.raises(CobraMCPError) as exc:
        await app_state.load_from_bigg("e_coli_core")
    assert exc.value.code == ErrorCode.SECURITY_NETWORK_DISABLED


@pytest.mark.asyncio
async def test_bigg_host_allowlist_enforced(tmp_workspace: Path) -> None:
    cfg = RuntimeConfig(
        workspace_root=tmp_workspace,
        allow_network=True,
        bigg_base_url="https://evil.example.com/api",
    )
    state = AppState(cfg)
    try:
        with pytest.raises(CobraMCPError) as exc:
            await state.load_from_bigg("e_coli_core")
        assert exc.value.code == ErrorCode.SECURITY_NETWORK_HOST_FORBIDDEN
    finally:
        state.shutdown()


def test_bigg_redirect_handler_blocks_off_host_and_http_downgrade() -> None:
    import urllib.request

    from cobra_mcp.io.bigg_client import _PinnedBiGGRedirectHandler

    handler = _PinnedBiGGRedirectHandler()
    orig_req = urllib.request.Request("https://bigg.ucsd.edu/static/models/e_coli_core.xml.gz")

    for bad_target in (
        "https://evil.example.com/static/models/e_coli_core.xml.gz",
        "http://bigg.ucsd.edu/static/models/e_coli_core.xml.gz",
        "http://127.0.0.1:8080/internal",
    ):
        with pytest.raises(CobraMCPError) as exc:
            handler.redirect_request(orig_req, None, 302, "Found", {}, bad_target)
        assert exc.value.code == ErrorCode.SECURITY_NETWORK_HOST_FORBIDDEN

    allowed = handler.redirect_request(
        orig_req, None, 302, "Found", {}, "https://bigg.ucsd.edu/static/models/iJO1366.xml.gz"
    )
    assert allowed is not None and allowed.full_url == "https://bigg.ucsd.edu/static/models/iJO1366.xml.gz"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permits colons in filenames")
def test_colons_are_accepted_as_posix_filename_characters(tmp_path: Path) -> None:
    from cobra_mcp.security.path_guard import resolve_in_workspace

    path = "model:v2.xml"
    resolved = resolve_in_workspace(path, [tmp_path], must_exist=False)
    assert resolved == tmp_path / path


@pytest.mark.skipif(sys.platform != "win32", reason="ADS syntax is Windows-specific")
def test_windows_ads_is_rejected(tmp_path: Path) -> None:
    from cobra_mcp.security.path_guard import resolve_in_workspace

    with pytest.raises(CobraMCPError) as exc:
        resolve_in_workspace("model.xml:stream", [tmp_path], must_exist=False)
    assert exc.value.code == ErrorCode.SECURITY_PATH_TRAVERSAL


@pytest.mark.skipif(sys.platform != "win32", reason="Reserved device names are Windows-specific")
@pytest.mark.parametrize("name", ["CON.xml", "NUL", "LPT1.txt"])
def test_windows_reserved_device_names_are_rejected(tmp_path: Path, name: str) -> None:
    from cobra_mcp.security.path_guard import resolve_in_workspace

    with pytest.raises(CobraMCPError) as exc:
        resolve_in_workspace(name, [tmp_path], must_exist=False)
    assert exc.value.code == ErrorCode.SECURITY_PATH_TRAVERSAL


def test_windows_style_parent_traversal_is_rejected_on_every_platform(tmp_path: Path) -> None:
    from cobra_mcp.security.path_guard import resolve_in_workspace

    with pytest.raises(CobraMCPError) as exc:
        resolve_in_workspace("..\\secret.xml", [tmp_path])
    assert exc.value.code == ErrorCode.SECURITY_PATH_TRAVERSAL


def test_backslash_in_non_traversal_filename_is_allowed_on_posix(tmp_path: Path) -> None:
    if os.name == "nt":
        pytest.skip("Backslash is the Windows path separator")
    from cobra_mcp.security.path_guard import resolve_in_workspace

    assert resolve_in_workspace("a\\b.xml", [tmp_path], must_exist=False) == tmp_path / "a\\b.xml"


@pytest.mark.asyncio
async def test_diagnostics_resource_paginates_valid_json_under_32kib(
    mcp_server_and_state: tuple[object, AppState],
) -> None:
    import json

    server, state = mcp_server_and_state
    rev0 = (await state.load_bundled("textbook"))["revision_id"]
    huge_trials = [
        {"description": f"trial_{i} " + ("x" * 600), "verified": False, "new_status": "infeasible"}
        for i in range(100)
    ]
    run = state.runs.create(
        run_type="diagnose_and_verify_fixes",
        revision_id=rev0,
        solver="glpk",
        parameters={},
        summary={"detected_mode": "infeasible", "baseline_status": "infeasible", "verified_fixes_count": 0},
        artifacts={"diagnostics": {"baseline_status": "infeasible", "baseline_objective": None, "all_trials": huge_trials}},
        cobra_version="0.32.1",
        optlang_version="1.9.1",
    )
    contents = await server.read_resource(f"run://{run.run_id}/diagnostics")
    raw_text = contents[0].content
    assert len(raw_text.encode("utf-8")) <= 32_768
    parsed = json.loads(raw_text)
    assert parsed["truncated"] is True
    assert parsed["total_count"] == 100
    assert parsed["next_uri"] is not None and f"run://{run.run_id}/diagnostics?offset=" in parsed["next_uri"]


@pytest.mark.asyncio
async def test_replay_comment_cannot_inject_python_into_subprocess(
    app_state: AppState, tmp_path: Path
) -> None:
    rev0 = (await app_state.load_bundled("textbook"))["revision_id"]
    marker = tmp_path / "replay_injection_executed.txt"
    payload = f"\nopen({str(marker)!r}, 'w', encoding='utf-8').write('executed')\n#"
    model = app_state.revisions.get(rev0).model
    reaction = model.reactions[0]
    edited = app_state.edit_model(
        rev0,
        bounds=[{"reaction_id": reaction.id, "lower_bound": float(reaction.lower_bound)}],
        comment=payload,
    )

    result = await app_state.verify_replay(edited["revision_id"])

    assert result["verified"] is True
    assert marker.exists() is False


# ---- 5-stage XML security pipeline (XXE positive control, DTD, entity bomb, gzip bomb, UTF-16) ----


def test_xml_security_positive_control_and_rejections(tmp_path: Path) -> None:
    secret_file = tmp_path / "xxe_secret.txt"
    secret_file.write_text("TOP_SECRET_CANARY_42", encoding="utf-8")
    xxe_payload = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<!DOCTYPE foo [<!ENTITY xxe SYSTEM "{secret_file.as_uri()}">]>'
        f'<sbml><notes>&xxe;</notes></sbml>'
    ).encode("utf-8")

    # Positive control: unhardened lxml resolves the external entity
    unsafe_parser = etree.XMLParser(resolve_entities=True, load_dtd=True, no_network=False)
    root = etree.fromstring(xxe_payload, parser=unsafe_parser)
    assert "TOP_SECRET_CANARY_42" in "".join(root.itertext())

    # Secured pipeline MUST reject XXE / DTD
    with pytest.raises(CobraMCPError) as exc:
        validate_and_normalize_xml_bytes(xxe_payload)
    assert exc.value.code in (ErrorCode.SECURITY_XML_DTD_FORBIDDEN, ErrorCode.SECURITY_XML_ENTITY_FORBIDDEN)

    # Parameter entity
    param_ent = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY % pe SYSTEM "http://evil.local/d.dtd">%pe;]><sbml/>'
    with pytest.raises(CobraMCPError) as exc_pe:
        validate_and_normalize_xml_bytes(param_ent)
    assert exc_pe.value.code in (ErrorCode.SECURITY_XML_DTD_FORBIDDEN, ErrorCode.SECURITY_XML_PARAM_ENTITY_FORBIDDEN)

    # Entity-expansion bomb (billion laughs)
    bomb = (
        b'<?xml version="1.0"?><!DOCTYPE lolz ['
        b'<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;">'
        b']><sbml>&lol2;</sbml>'
    )
    with pytest.raises(CobraMCPError) as exc_b:
        validate_and_normalize_xml_bytes(bomb)
    assert exc_b.value.code in (ErrorCode.SECURITY_XML_DTD_FORBIDDEN, ErrorCode.SECURITY_XML_ENTITY_FORBIDDEN)

    # Multi-member gzip decompression bomb exceeding cap
    member = gzip.compress(b"A" * 50_000)
    multi_gz = member + member + member  # 150 KB decompressed
    with pytest.raises(CobraMCPError) as exc_gz:
        validate_and_normalize_xml_bytes(multi_gz, max_decompressed_bytes=60_000)
    assert exc_gz.value.code == ErrorCode.SECURITY_XML_DECOMPRESSED_CAP_EXCEEDED

    # Valid UTF-16 BOM XML passes
    utf16_xml = '<?xml version="1.0" encoding="UTF-16"?><sbml/>'.encode("utf-16")
    validated = validate_and_normalize_xml_bytes(utf16_xml)
    assert validated.detected_encoding.lower().startswith("utf-16")

    # Empty input & whitespace-only input rejected
    with pytest.raises(CobraMCPError) as exc_e:
        validate_and_normalize_xml_bytes(b"")
    assert exc_e.value.code == ErrorCode.SECURITY_XML_EMPTY_INPUT

    with pytest.raises(CobraMCPError) as exc_ws:
        validate_and_normalize_xml_bytes(b"   ")
    assert exc_ws.value.code == ErrorCode.SECURITY_XML_SYNTAX_ERROR


@pytest.mark.asyncio
async def test_inline_malformed_sbml_and_entity_cap(app_state: AppState) -> None:
    with pytest.raises(CobraMCPError) as exc:
        await app_state.load_from_string("<sbml><unclosed>", fmt="sbml")
    assert exc.value.code in (ErrorCode.SECURITY_XML_SYNTAX_ERROR, ErrorCode.VALIDATION_INVALID_SBML)

    # Oversized model complexity cap test (tight cap = 50 entities on textbook which has 167)
    tight_cfg = RuntimeConfig(max_model_entities=50, allow_network=False)
    tight_state = AppState(tight_cfg)
    try:
        with pytest.raises(CobraMCPError) as exc_cap:
            await tight_state.load_bundled("textbook")
        assert exc_cap.value.code == ErrorCode.MODEL_COMPLEXITY_CAP_EXCEEDED
    finally:
        tight_state.shutdown()


# ---- Solver failures, invalid IDs/bounds/formulas, atomic rollback ----


@pytest.mark.asyncio
async def test_infeasible_unbounded_and_no_objective_never_return_optimal(textbook_state: tuple[AppState, str]) -> None:
    state, rev0 = textbook_state

    # Infeasible model: force ATPM lower_bound = 1000
    inf_rev = state.edit_model(
        rev0,
        bounds=[{"reaction_id": "ATPM", "lower_bound": 1000.0, "upper_bound": 1000.0}],
    )["revision_id"]
    with pytest.raises(CobraMCPError) as exc_inf:
        await state.run_fba(inf_rev)
    assert exc_inf.value.code == ErrorCode.SOLVER_INFEASIBLE

    # Invalid IDs, bad bounds, bad formula, conflicting atomic rollback
    parent_sha = state.revisions.get(rev0).sha256

    with pytest.raises(CobraMCPError) as exc_id:
        state.edit_model(rev0, bounds=[{"reaction_id": "DOES_NOT_EXIST", "lower_bound": 0.0, "upper_bound": 1.0}])
    assert exc_id.value.code == ErrorCode.VALIDATION_UNKNOWN_ENTITY

    with pytest.raises(CobraMCPError) as exc_bnd:
        state.edit_model(rev0, bounds=[{"reaction_id": "PFK", "lower_bound": 10.0, "upper_bound": 1.0}])
    assert exc_bnd.value.code == ErrorCode.VALIDATION_INVALID_BOUNDS

    # Atomic rollback: valid first edit + invalid second edit MUST NOT mutate parent or leave partial state
    with pytest.raises(CobraMCPError):
        state.edit_model(
            rev0,
            bounds=[{"reaction_id": "EX_o2_e", "lower_bound": 0.0, "upper_bound": 1000.0}],
            knockout_genes=["NONEXISTENT_GENE_XYZ"],
        )
    assert state.revisions.get(rev0).sha256 == parent_sha
    assert state.revisions.get(rev0).model.reactions.get_by_id("EX_o2_e").lower_bound < 0.0

    # Bad formula
    with pytest.raises(CobraMCPError) as exc_f:
        state.edit_model(
            rev0,
            add_reactions=[{"id": "BAD_F", "formula": "no_arrow_here"}],
        )
    assert exc_f.value.code == ErrorCode.VALIDATION_INVALID_FORMULA


# ---- Concurrency on same revision ----


@pytest.mark.asyncio
async def test_concurrent_calls_on_same_revision_preserve_immutability(textbook_state: tuple[AppState, str]) -> None:
    state, rev0 = textbook_state
    parent_sha = state.revisions.get(rev0).sha256

    async def _do_fba(i: int) -> float:
        r = await state.run_fba(rev0, method="fba")
        return r["objective_value"]

    async def _do_edit(lb: float) -> str:
        return state.edit_model(rev0, bounds=[{"reaction_id": "EX_o2_e", "lower_bound": lb, "upper_bound": 1000.0}])["revision_id"]

    results = await asyncio.gather(
        _do_fba(1),
        _do_fba(2),
        _do_fba(3),
        _do_edit(-5.0),
        _do_edit(-10.0),
        _do_edit(0.0),
    )
    assert abs(results[0] - results[1]) < 1e-6
    assert abs(results[1] - results[2]) < 1e-6
    assert len({results[3], results[4], results[5]}) == 3
    assert state.revisions.get(rev0).sha256 == parent_sha


# ---- Session eviction (revisions + runs) ----


@pytest.mark.asyncio
async def test_revision_and_run_eviction() -> None:
    cfg = RuntimeConfig(max_total_revisions=2, max_runs=2, allow_network=False)
    state = AppState(cfg)
    try:
        rev0 = (await state.load_bundled("textbook"))["revision_id"]
        rev1 = state.edit_model(rev0, bounds=[{"reaction_id": "EX_o2_e", "lower_bound": -5.0, "upper_bound": 1000.0}])["revision_id"]
        rev2 = state.edit_model(rev1, bounds=[{"reaction_id": "EX_o2_e", "lower_bound": -2.0, "upper_bound": 1000.0}])["revision_id"]
        # rev0 should have been LRU-evicted
        with pytest.raises(CobraMCPError) as exc:
            state.get_model_summary(rev0)
        assert exc.value.code == ErrorCode.MODEL_REVISION_NOT_FOUND
        assert state.get_model_summary(rev2)["revision_id"] == rev2

        # Run FIFO eviction
        r1 = (await state.run_fba(rev2))["run_id"]
        _r2 = (await state.run_fba(rev2))["run_id"]
        _r3 = (await state.run_fba(rev2))["run_id"]
        with pytest.raises(CobraMCPError) as exc_r:
            state.runs.get(r1)
        assert exc_r.value.code in (ErrorCode.RESOURCE_RUN_NOT_FOUND, ErrorCode.RESOURCE_RUN_EXPIRED)
    finally:
        state.shutdown()


# ---- Timeout / cancellation & zero leaked worker processes ----


@pytest.mark.asyncio
async def test_cancellation_and_worker_cleanup() -> None:
    cfg = RuntimeConfig(allow_network=False, worker_pool_size=1)
    state = AppState(cfg)
    try:
        rev0 = (await state.load_bundled("textbook"))["revision_id"]
        # Trigger a cancellable task on sampling (routes to worker pool when n_samples is large or FVA)
        task = asyncio.create_task(
            state.run_flux_sampling(rev0, n_samples=500, method="optgp", thinning=100, seed=7, timeout_s=60.0)
        )
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        state.shutdown()
        # Verify worker pool has no live child processes left after shutdown
        pool = state.executor._pool
        if pool is not None:
            for w in getattr(pool, "_workers", []):
                if getattr(w, "proc", None) is not None:
                    assert w.proc.poll() is not None
