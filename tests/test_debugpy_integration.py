"""Integration test: actually spawn debugpy and step through a real program.

Skips if debugpy isn't importable in the test interpreter so unit tests can run
on a fresh checkout without the optional dep installed.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import pathlib
import sys

import pytest

debugpy_available = importlib.util.find_spec("debugpy") is not None

pytestmark = pytest.mark.skipif(
    not debugpy_available,
    reason="debugpy not installed; integration test skipped",
)


@pytest.mark.asyncio
async def test_full_round_trip_against_buggy_aggregation():
    from glasspane.session import (
        DebugSession,
        SESSION_STATE_PAUSED,
        SESSION_STATE_RUNNING,
    )

    program = pathlib.Path(__file__).parent.parent / "examples" / "buggy_aggregation.py"
    assert program.exists(), program

    session = DebugSession()
    started = await session.start(
        program=str(program),
        cwd=str(program.parent.parent),
        env={"PYTHONPATH": str(program.parent.parent)},
    )
    assert started["status"] == "running"

    bp = await session.set_breakpoint(str(program), 27)  # `total = sum(...)`
    assert bp["breakpoints"], "breakpoint must be returned"

    # Wait until we either pause at the breakpoint or the session terminates.
    deadline = asyncio.get_running_loop().time() + 10.0
    while session.state == SESSION_STATE_RUNNING:
        if asyncio.get_running_loop().time() > deadline:
            await session.close()
            pytest.fail("debugpy did not pause at breakpoint within 10s")
        await asyncio.sleep(0.05)

    assert session.state == SESSION_STATE_PAUSED
    assert session.stopped is not None and session.stopped.reason == "breakpoint"

    stack = await session.stack_trace()
    frames = stack.get("stackFrames", [])
    assert frames, "stackTrace must return at least one frame"
    top_frame_id = frames[0]["id"]

    eval_filtered = await session.evaluate("filtered", frame_id=top_frame_id)
    eval_orders = await session.evaluate("orders", frame_id=top_frame_id)

    # The bug: filter is `> 100`, all orders priced 100 are dropped, so `filtered`
    # is empty even though `orders` has elements.
    assert "[]" in eval_filtered.get("result", ""), eval_filtered
    assert "100" in eval_orders.get("result", ""), eval_orders

    await session.cont()
    # Drain to termination.
    deadline = asyncio.get_running_loop().time() + 10.0
    while session.state != "terminated":
        if asyncio.get_running_loop().time() > deadline:
            break
        await asyncio.sleep(0.05)

    await session.close()
