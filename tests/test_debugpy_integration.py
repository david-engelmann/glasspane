"""Integration tests: spawn real debugpy subprocesses and verify safety/lifecycle.

Skips cleanly if debugpy is not installed.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import pathlib

import pytest

debugpy_available = importlib.util.find_spec("debugpy") is not None

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not debugpy_available,
        reason="debugpy not installed; integration test skipped",
    ),
]


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@pytest.mark.asyncio
async def test_full_round_trip_against_buggy_aggregation():
    from glasspane.session import (
        SESSION_STATE_PAUSED,
        SESSION_STATE_TERMINATED,
        DebugSession,
    )

    program = pathlib.Path(__file__).parent.parent / "examples" / "buggy_aggregation.py"
    assert program.exists(), program

    session = DebugSession()
    started = await session.start(
        program=str(program),
        cwd=str(program.parent.parent),
        stop_on_entry=True,
    )
    assert started["status"] in {"running", "paused"}
    pid = session.pid
    assert pid is not None

    entry_stop = await session.wait_for_stop(timeout_seconds=10.0)
    assert entry_stop["status"] == SESSION_STATE_PAUSED

    # Line 26: `total = sum(o["value"] for o in filtered)`
    bp = await session.set_breakpoint(str(program), 26)
    assert bp["breakpoints"] and bp["breakpoints"][0]["verified"] is True

    await session.cont()
    stopped = await session.wait_for_stop(timeout_seconds=10.0)
    assert stopped["status"] == SESSION_STATE_PAUSED
    assert stopped["stopped"]["reason"] == "breakpoint"

    stack = await session.stack_trace()
    frames = stack.get("stackFrames", [])
    assert frames
    top_frame_id = frames[0]["id"]
    assert frames[0]["line"] == 26

    scopes = await session.scopes(top_frame_id)
    locals_ref = next(
        s["variablesReference"] for s in scopes["scopes"] if s["name"].lower() == "locals"
    )
    vars_body = await session.variables(locals_ref)
    var_map = {v["name"]: v["value"] for v in vars_body["variables"]}
    assert var_map["filtered"] == "[]"
    assert "100" in var_map["orders"]

    eval_filtered = await session.evaluate("filtered", frame_id=top_frame_id)
    eval_orders = await session.evaluate("orders", frame_id=top_frame_id)
    assert eval_filtered["result"] == "[]"
    assert "100" in eval_orders["result"]

    # Remove the breakpoint on line 26 so the <genexpr> frame doesn't re-hit it.
    removed = await session.remove_breakpoint(str(program), 26)
    assert removed["breakpoints"] == []

    await session.cont()
    done = await session.wait_for_stop(timeout_seconds=10.0)
    assert done["status"] == SESSION_STATE_TERMINATED
    assert done["exit_code"] == 1
    assert "Expected total: 200" in session.stdout_text
    assert "Got: 0" in session.stdout_text
    await session.close()
    assert not _pid_alive(pid)


@pytest.mark.asyncio
async def test_hung_target_can_be_paused_inspected_and_reaped(tmp_path: pathlib.Path):
    from glasspane.session import SESSION_STATE_PAUSED, DebugSession

    script = tmp_path / "hang.py"
    script.write_text(
        "import time\ncounter = 0\nwhile True:\n    counter += 1\n    time.sleep(0.05)\n",
        encoding="utf-8",
    )

    session = DebugSession(request_timeout=5.0)
    await session.start(str(script))
    pid = session.pid
    assert pid is not None

    await asyncio.sleep(0.3)
    await session.pause()
    stopped = await session.wait_for_stop(timeout_seconds=5.0)
    assert stopped["status"] == SESSION_STATE_PAUSED

    res = await session.terminate()
    assert res["status"] == "terminated"
    assert not _pid_alive(pid)


@pytest.mark.asyncio
async def test_crashed_target_does_not_wedge_subsequent_launch(tmp_path: pathlib.Path):
    from glasspane.session import SESSION_STATE_TERMINATED, DebugSession

    crasher = tmp_path / "crash.py"
    crasher.write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    healthy = tmp_path / "healthy.py"
    healthy.write_text("answer = 42\nprint(answer)\n", encoding="utf-8")

    first = DebugSession(request_timeout=5.0)
    await first.start(str(crasher))
    ended = await first.wait_for_stop(timeout_seconds=10.0)
    assert ended["status"] == SESSION_STATE_TERMINATED
    await first.close()

    second = DebugSession(request_timeout=5.0)
    await second.start(str(healthy), stop_on_entry=True)
    paused = await second.wait_for_stop(timeout_seconds=10.0)
    assert paused["status"] == "paused"
    await second.terminate()


@pytest.mark.asyncio
async def test_noisy_stdout_does_not_deadlock_and_stays_bounded(tmp_path: pathlib.Path):
    from glasspane.session import SESSION_STATE_TERMINATED, DebugSession

    noisy = tmp_path / "noisy.py"
    noisy.write_text(
        "import sys\nsys.stdout.write('x' * 200_000)\nsys.stdout.flush()\n",
        encoding="utf-8",
    )

    session = DebugSession(request_timeout=5.0, max_output_bytes=8192)
    await session.start(str(noisy))
    ended = await session.wait_for_stop(timeout_seconds=10.0)
    assert ended["status"] == SESSION_STATE_TERMINATED
    assert len(session.stdout_text) <= 8192
    assert session.stdout_truncated is True
    await session.close()
