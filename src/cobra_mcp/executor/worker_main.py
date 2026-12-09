"""Child worker process entrypoint: UTF-8 NDJSON stdio protocol, sticky LRU model cache, zero pickle."""

from __future__ import annotations

import gc
import sys
import traceback
from collections import OrderedDict
from typing import Any

from cobra.io import from_json, to_json

from cobra_mcp.adapter.ops import (
    op_diagnose_and_verify_fixes,
    op_run_deletion_screen,
    op_run_fba,
    op_run_flux_sampling,
    op_run_fva,
    op_run_model_qc,
    op_run_moma_or_room,
    op_run_production_envelope,
)
from cobra_mcp.errors import CobraMCPError, ErrorCode
from cobra_mcp.executor.protocol import decode_frame, encode_frame
from cobra_mcp.logging_utils import configure_stderr_logging


def _write_frame(payload: dict[str, Any]) -> None:
    sys.stdout.buffer.write(encode_frame(payload))
    sys.stdout.buffer.flush()


def main() -> None:
    configure_stderr_logging("WARNING")
    max_models = 8
    cache: OrderedDict[str, Any] = OrderedDict()

    stdin = sys.stdin.buffer
    while True:
        raw_line = stdin.readline()
        if not raw_line:
            break
        try:
            req = decode_frame(raw_line)
        except Exception as exc:
            _write_frame({"type": "error", "job_id": None, "code": ErrorCode.EXECUTION_WORKER_CRASHED.value, "message": f"Bad frame: {exc}"})
            continue

        msg_type = req.get("type")
        job_id = req.get("job_id")

        if msg_type == "shutdown":
            _write_frame({"type": "ack", "job_id": job_id})
            break

        if msg_type == "load_revision":
            rev_id = str(req["revision_id"])
            try:
                model = from_json(str(req["model_json"]))
                cache[rev_id] = model
                cache.move_to_end(rev_id)
                while len(cache) > max_models:
                    cache.popitem(last=False)
                    gc.collect()
                _write_frame({"type": "revision_ready", "job_id": job_id, "revision_id": rev_id})
            except Exception as exc:
                _write_frame({"type": "error", "job_id": job_id, "code": ErrorCode.EXECUTION_WORKER_CRASHED.value, "message": str(exc)})
            continue

        if msg_type == "run_op":
            rev_id = str(req["revision_id"])
            op_name = str(req["op"])
            params = dict(req.get("params") or {})
            if rev_id not in cache:
                _write_frame(
                    {
                        "type": "error",
                        "job_id": job_id,
                        "code": ErrorCode.MODEL_REVISION_NOT_FOUND.value,
                        "message": f"Revision {rev_id!r} not cached in worker.",
                    }
                )
                continue
            cache.move_to_end(rev_id)
            model = cache[rev_id]

            def _progress(progress: float, total: float, message: str) -> None:
                _write_frame(
                    {
                        "type": "progress",
                        "job_id": job_id,
                        "progress": progress,
                        "total": total,
                        "message": message,
                    }
                )

            try:
                if op_name == "run_fba":
                    res = op_run_fba(model, **params)
                elif op_name == "run_fva":
                    res = op_run_fva(model, progress_cb=_progress, **params)
                elif op_name == "run_production_envelope":
                    res = op_run_production_envelope(model, **params)
                elif op_name == "run_flux_sampling":
                    res = op_run_flux_sampling(model, progress_cb=_progress, **params)
                elif op_name == "run_moma_or_room":
                    res = op_run_moma_or_room(model, **params)
                elif op_name == "run_deletion_screen":
                    res = op_run_deletion_screen(model, progress_cb=_progress, **params)
                elif op_name == "run_model_qc":
                    res = op_run_model_qc(model, **params)
                elif op_name == "diagnose_and_verify_fixes":
                    res = op_diagnose_and_verify_fixes(model, **params)
                    best_m = res.pop("best_fixed_model", None)
                    res["best_fixed_model_json"] = to_json(best_m) if best_m is not None else None
                else:
                    raise CobraMCPError(ErrorCode.VALIDATION_SCHEMA_ERROR, f"Unknown worker op: {op_name!r}")

                _write_frame({"type": "result", "job_id": job_id, "result": res})
            except CobraMCPError as exc:
                _write_frame(
                    {
                        "type": "error",
                        "job_id": job_id,
                        "code": exc.code.value,
                        "message": exc.message,
                        "hint": exc.hint,
                        "retryable": exc.retryable,
                        "details": exc.details,
                    }
                )
            except Exception as exc:
                tb = traceback.format_exc(limit=3)
                _write_frame(
                    {
                        "type": "error",
                        "job_id": job_id,
                        "code": ErrorCode.EXECUTION_WORKER_CRASHED.value,
                        "message": f"Unhandled worker exception: {exc}",
                        "details": {"traceback": tb[:500]},
                    }
                )


if __name__ == "__main__":
    main()
