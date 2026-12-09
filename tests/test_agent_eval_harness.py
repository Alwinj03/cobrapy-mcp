"""Smoke test for the 18-task Phase 4 agent evaluation harness."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

EVAL_DIR = Path(__file__).resolve().parent.parent / "evals"
if str(EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(EVAL_DIR))

from run_agent_eval import TASKS, run_eval  # noqa: E402


@pytest.mark.slow
@pytest.mark.asyncio
async def test_agent_eval_harness_all_18_tasks_pass() -> None:
    assert len(TASKS) == 18
    shared = [t for t in TASKS if t.category == "shared_subset"]
    gap = [t for t in TASKS if t.category == "capability_gap"]
    assert len(shared) == 9 and len(gap) == 9
    assert {t.model for t in TASKS} == {"textbook", "salmonella"}

    report = await run_eval(runs_per_task=1)
    for row in report["tasks"]:
        assert row["pass_rate"] == 1.0, f"Task {row['task_id']} failed: {row}"
