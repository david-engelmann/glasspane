"""Integration tests: debug Node.js JavaScript & TypeScript via the built-in bridge.

Skips cleanly if `node` is unavailable (TypeScript test skips if Node < 22.6).
"""

from __future__ import annotations

import os
import pathlib
import subprocess

import pytest

from glasspane.adapters import NodeAdapter, find_node

node_path = find_node()


def _node_version_tuple() -> tuple[int, int]:
    if not node_path:
        return (0, 0)
    try:
        out = subprocess.check_output([node_path, "--version"], text=True, timeout=5.0).strip()
    except (OSError, subprocess.SubprocessError):
        return (0, 0)
    parts = out.lstrip("v").split(".")
    try:
        return (int(parts[0]), int(parts[1]))
    except (IndexError, ValueError):
        return (0, 0)


NODE_VERSION = _node_version_tuple()

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        node_path is None,
        reason="node not installed; integration test skipped",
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
async def test_node_js_round_trip_step_diff_and_cleanup():
    from glasspane.session import (
        SESSION_STATE_PAUSED,
        SESSION_STATE_TERMINATED,
        DebugSession,
    )

    source = pathlib.Path(__file__).parent.parent / "examples" / "buggy_total.js"
    assert source.exists(), source

    session = DebugSession(adapter=NodeAdapter(node_path), request_timeout=15.0)
    started = await session.start(
        str(source),
        cwd=str(source.parent),
        breakpoints=[{"file": str(source), "line": 12}],  # `total += orders[i];`
        wait_for_stop=True,
        wait_timeout_seconds=15.0,
        include_snapshot=True,
    )
    assert started["adapter"] == "node"
    assert started["status"] == SESSION_STATE_PAUSED
    pid = session.pid
    assert pid is not None

    snap1 = started["snapshot"]
    assert snap1["location"]["line"] == 12
    assert "→" in snap1["source_snippet"]
    local_map1 = {v["name"]: v["value"] for v in snap1["locals"]}
    assert local_map1["total"] == "0"

    # Step over `total += orders[i]` and verify changed_locals diff.
    stepped = await session.step_over(wait=True, timeout_seconds=10.0, include_snapshot=True)
    assert stepped["status"] == SESSION_STATE_PAUSED
    snap2 = stepped["snapshot"]
    assert snap2["changed_locals"]["total"] == {"before": "0", "after": "100"}

    # Evaluate inside the live V8 frame.
    ev = await session.evaluate("orders.length", frame_id=snap2["location"]["frame_id"])
    assert ev["result"] == "3"

    # Continue to exit cleanly.
    await session.clear_breakpoints()
    ended = await session.cont(wait=True, timeout_seconds=10.0)
    assert ended["status"] == SESSION_STATE_TERMINATED
    assert "Expected total: 250" in session.stdout_text
    assert "Got: 200" in session.stdout_text
    await session.close()
    assert not _pid_alive(pid)


@pytest.mark.asyncio
async def test_node_logpoint_and_exception_info(tmp_path: pathlib.Path):
    from glasspane.session import SESSION_STATE_PAUSED, SESSION_STATE_TERMINATED, DebugSession

    script = tmp_path / "trace_boom.js"
    script.write_text(
        "for (let i = 0; i < 3; i++) {\n  const v = i * 10;\n}\nthrow new Error('node-kaboom');\n",
        encoding="utf-8",
    )

    session = DebugSession(adapter=NodeAdapter(node_path), request_timeout=15.0)
    started = await session.start(
        str(script),
        cwd=str(tmp_path),
        breakpoints=[{"file": str(script), "line": 2, "log_message": "TRACE i={i}"}],
        exception_filters=["uncaught"],
        wait_for_stop=True,
        wait_timeout_seconds=10.0,
        include_snapshot=True,
    )
    assert started["status"] == SESSION_STATE_PAUSED
    assert started["stopped"]["reason"] == "exception"
    exc_snap = started["snapshot"]
    assert "node-kaboom" in str(exc_snap.get("exception", {}))
    out = await session.get_output(stream="stdout")
    assert "TRACE i=0" in out["stdout"]
    assert "TRACE i=1" in out["stdout"]
    assert "TRACE i=2" in out["stdout"]

    ended = await session.cont(wait=True, timeout_seconds=10.0)
    assert ended["status"] == SESSION_STATE_TERMINATED
    await session.close()


@pytest.mark.asyncio
@pytest.mark.skipif(
    NODE_VERSION < (22, 6),
    reason=f"Node {NODE_VERSION} lacks built-in TypeScript stripping (requires >= 22.6)",
)
async def test_node_ts_round_trip_against_buggy_total_ts():
    from glasspane.session import (
        SESSION_STATE_PAUSED,
        SESSION_STATE_TERMINATED,
        DebugSession,
    )

    source = pathlib.Path(__file__).parent.parent / "examples" / "buggy_total.ts"
    assert source.exists(), source

    session = DebugSession(adapter=NodeAdapter(node_path), request_timeout=15.0)
    started = await session.start(
        str(source),
        cwd=str(source.parent),
        breakpoints=[{"file": str(source), "line": 16}],  # `let total = 0;`
        wait_for_stop=True,
        wait_timeout_seconds=15.0,
        include_snapshot=True,
    )
    assert started["adapter"] == "node"
    assert started["status"] == SESSION_STATE_PAUSED
    pid = session.pid
    assert pid is not None

    snap = started["snapshot"]
    assert snap["location"]["line"] == 16
    local_map = {v["name"]: v["value"] for v in snap["locals"]}
    assert local_map["filtered"] == "[]"

    await session.clear_breakpoints()
    ended = await session.cont(wait=True, timeout_seconds=10.0)
    assert ended["status"] == SESSION_STATE_TERMINATED
    assert "Got: 0" in session.stdout_text
    await session.close()
    assert not _pid_alive(pid)
