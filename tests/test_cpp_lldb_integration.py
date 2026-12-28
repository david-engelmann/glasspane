"""Integration test: compile a C++ fixture and debug it live via `lldb-dap`.

Skips cleanly if `lldb-dap` or a C++ compiler (`clang++`/`g++`/`c++`) is unavailable.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess

import pytest

from glasspane.adapters import LldbDapAdapter, find_lldb_dap

lldb_dap_path = find_lldb_dap()
cxx_path = shutil.which("clang++") or shutil.which("c++") or shutil.which("g++")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        lldb_dap_path is None or cxx_path is None,
        reason="lldb-dap or C++ compiler not installed; integration test skipped",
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
async def test_full_round_trip_against_buggy_total_cpp(tmp_path: pathlib.Path):
    from glasspane.session import (
        SESSION_STATE_PAUSED,
        SESSION_STATE_TERMINATED,
        DebugSession,
    )

    assert cxx_path is not None
    source = pathlib.Path(__file__).parent.parent / "examples" / "buggy_total.cpp"
    assert source.exists(), source
    binary = tmp_path / "buggy_total_cpp"
    subprocess.run(
        [cxx_path, "-std=c++17", "-g", "-O0", str(source), "-o", str(binary)],
        check=True,
    )

    session = DebugSession(adapter=LldbDapAdapter(lldb_dap_path), request_timeout=15.0)
    started = await session.start(
        str(binary),
        cwd=str(tmp_path),
        breakpoints=[{"file": str(source), "line": 20}],  # `return total;`
        wait_for_stop=True,
        wait_timeout_seconds=15.0,
        include_snapshot=True,
    )
    assert started["adapter"] == "lldb-dap"
    assert started["status"] == SESSION_STATE_PAUSED
    assert started["stopped"]["reason"] == "breakpoint"
    pid = session.pid
    assert pid is not None

    snapshot = started["snapshot"]
    assert snapshot["location"]["line"] == 20
    assert snapshot["source_snippet"] is not None
    assert "→" in snapshot["source_snippet"]

    top_frame_id = snapshot["location"]["frame_id"]
    eval_total = await session.evaluate("total", frame_id=top_frame_id)
    assert "200" in eval_total.get("result", ""), eval_total

    ended = await session.cont(wait=True, timeout_seconds=10.0)
    assert ended["status"] == SESSION_STATE_TERMINATED
    await session.close()
    assert not _pid_alive(pid)
