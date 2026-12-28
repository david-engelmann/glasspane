"""Integration test: compile a Go fixture and debug it live via Delve (`dlv dap`).

Skips cleanly if `dlv` or `go` is unavailable.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess

import pytest

from glasspane.adapters import DelveAdapter, find_dlv

dlv_path = find_dlv()
go_path = shutil.which("go")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        dlv_path is None or go_path is None,
        reason="dlv or go not installed; integration test skipped",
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
async def test_full_round_trip_against_buggy_total_go(tmp_path: pathlib.Path):
    from glasspane.session import (
        SESSION_STATE_PAUSED,
        SESSION_STATE_TERMINATED,
        DebugSession,
    )

    assert go_path is not None
    source = pathlib.Path(__file__).parent.parent / "examples" / "buggy_total.go"
    assert source.exists(), source
    binary = tmp_path / "buggy_total"
    subprocess.run(
        [go_path, "build", "-gcflags=all=-N -l", "-o", str(binary), str(source)],
        check=True,
    )

    session = DebugSession(adapter=DelveAdapter(dlv_path), request_timeout=15.0)
    started = await session.start(str(binary), cwd=str(tmp_path), stop_on_entry=True)
    assert started["adapter"] == "delve"
    pid = session.pid
    assert pid is not None

    entry = await session.wait_for_stop(timeout_seconds=10.0)
    assert entry["status"] == SESSION_STATE_PAUSED

    bp = await session.set_breakpoint(str(source), 28)  # `return total`
    assert bp["breakpoints"] and bp["breakpoints"][0]["verified"] is True

    await session.cont()
    stopped = await session.wait_for_stop(timeout_seconds=10.0)
    assert stopped["status"] == SESSION_STATE_PAUSED
    assert stopped["stopped"]["reason"] == "breakpoint"

    stack = await session.stack_trace()
    frames = stack.get("stackFrames", [])
    assert frames
    top_frame_id = frames[0]["id"]
    assert frames[0]["line"] == 28

    eval_total = await session.evaluate("total", frame_id=top_frame_id)
    eval_len = await session.evaluate("len(orders)", frame_id=top_frame_id)
    assert eval_total.get("result") == "200", eval_total
    assert eval_len.get("result") == "3", eval_len

    await session.cont()
    ended = await session.wait_for_stop(timeout_seconds=10.0)
    assert ended["status"] == SESSION_STATE_TERMINATED
    assert ended["exit_code"] == 0
    await session.close()
    assert not _pid_alive(pid)


@pytest.mark.asyncio
async def test_dlv_source_cleans_up_temp_binary(tmp_path: pathlib.Path):
    from glasspane.session import SESSION_STATE_TERMINATED, DebugSession

    go_mod = tmp_path / "go.mod"
    go_mod.write_text("module example.com/cleanupdemo\n\ngo 1.22\n", encoding="utf-8")
    src = tmp_path / "main.go"
    src.write_text(
        'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Println("ok")\n}\n',
        encoding="utf-8",
    )

    session = DebugSession(adapter=DelveAdapter(dlv_path), request_timeout=15.0)
    await session.start(str(src), cwd=str(tmp_path))
    temp_paths = list(session._cleanup_paths)
    assert len(temp_paths) == 1
    temp_bin = temp_paths[0]
    ended = await session.wait_for_stop(timeout_seconds=15.0)
    assert ended["status"] == SESSION_STATE_TERMINATED
    await session.close()
    assert not temp_bin.exists()


@pytest.mark.asyncio
async def test_dlv_go_test_mode_with_compound_launch(tmp_path: pathlib.Path):
    from glasspane.session import SESSION_STATE_PAUSED, SESSION_STATE_TERMINATED, DebugSession

    resolved_tmp = tmp_path.resolve()
    (resolved_tmp / "go.mod").write_text(
        "module example.com/testdemo\n\ngo 1.22\n",
        encoding="utf-8",
    )
    calc_go = resolved_tmp / "calc.go"
    calc_go.write_text(
        "package testdemo\n\nfunc add(a, b int) int {\n\tsum := a + b\n\treturn sum\n}\n",
        encoding="utf-8",
    )
    calc_test = resolved_tmp / "calc_test.go"
    calc_test.write_text(
        'package testdemo\n\nimport "testing"\n\n'
        "func TestAdd(t *testing.T) {\n"
        "\tgot := add(2, 3)\n"
        "\tif got != 5 {\n"
        '\t\tt.Fatalf("got %d", got)\n'
        "\t}\n"
        "}\n",
        encoding="utf-8",
    )

    session = DebugSession(adapter=DelveAdapter(dlv_path), request_timeout=15.0)
    started = await session.start(
        str(calc_test),
        args=["-test.run", "TestAdd"],
        cwd=str(resolved_tmp),
        breakpoints=[{"file": str(calc_go), "line": 5}],
        wait_for_stop=True,
        wait_timeout_seconds=15.0,
        include_snapshot=True,
    )
    assert started["adapter"] == "delve"
    assert started["status"] == SESSION_STATE_PAUSED
    temp_paths = list(session._cleanup_paths)
    assert len(temp_paths) == 1
    temp_bin = temp_paths[0]

    snap = started["snapshot"]
    assert snap["location"]["line"] == 5
    local_map = {v["name"]: v["value"] for v in snap["locals"]}
    assert local_map["sum"] == "5"

    ended = await session.cont(wait=True, timeout_seconds=10.0)
    assert ended["status"] == SESSION_STATE_TERMINATED
    assert ended["exit_code"] == 0
    await session.close()
    assert not temp_bin.exists()
