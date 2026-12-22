"""Integration test: compile a C fixture and debug it live via `lldb-dap`.

Skips cleanly if `lldb-dap` or a C compiler (`cc`/`clang`) is unavailable.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess

import pytest

from glasspane.adapters import LldbDapAdapter, find_lldb_dap

lldb_dap_path = find_lldb_dap()
cc_path = shutil.which("cc") or shutil.which("clang")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        lldb_dap_path is None or cc_path is None,
        reason="lldb-dap or C compiler not installed; integration test skipped",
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
async def test_full_round_trip_against_buggy_total_c(tmp_path: pathlib.Path):
    from glasspane.session import (
        SESSION_STATE_PAUSED,
        SESSION_STATE_TERMINATED,
        DebugSession,
    )

    assert cc_path is not None
    source = pathlib.Path(__file__).parent.parent / "examples" / "buggy_total.c"
    assert source.exists(), source
    binary = tmp_path / "buggy_total"
    subprocess.run([cc_path, "-g", "-O0", str(source), "-o", str(binary)], check=True)

    session = DebugSession(adapter=LldbDapAdapter(lldb_dap_path), request_timeout=10.0)
    started = await session.start(str(binary), cwd=str(tmp_path), stop_on_entry=True)
    assert started["adapter"] == "lldb-dap"
    pid = session.pid
    assert pid is not None

    entry = await session.wait_for_stop(timeout_seconds=10.0)
    assert entry["status"] == SESSION_STATE_PAUSED

    bp = await session.set_breakpoint(str(source), 26)  # `return total;`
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

    eval_total = await session.evaluate("total", frame_id=top_frame_id)
    eval_count = await session.evaluate("count", frame_id=top_frame_id)
    assert "200" in eval_total.get("result", ""), eval_total
    assert "3" in eval_count.get("result", ""), eval_count

    await session.cont()
    ended = await session.wait_for_stop(timeout_seconds=10.0)
    assert ended["status"] == SESSION_STATE_TERMINATED
    await session.close()
    assert not _pid_alive(pid)
