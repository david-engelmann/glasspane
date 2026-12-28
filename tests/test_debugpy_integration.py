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


@pytest.mark.asyncio
async def test_compound_launch_snapshot_hit_condition_and_exception(tmp_path: pathlib.Path):
    from glasspane.session import SESSION_STATE_PAUSED, SESSION_STATE_TERMINATED, DebugSession

    script = tmp_path / "loop_boom.py"
    script.write_text(
        "print('starting')\n"
        "for i in range(5):\n"
        "    val = i * 10\n"
        "    total = val + 1\n"
        "raise ValueError('kaboom')\n",
        encoding="utf-8",
    )

    session = DebugSession(request_timeout=10.0)
    started = await session.start(
        str(script),
        cwd=str(tmp_path),
        breakpoints=[{"file": str(script), "line": 4, "hit_condition": "3"}],
        exception_filters=["uncaught"],
        wait_for_stop=True,
        include_snapshot=True,
    )
    assert started["status"] == SESSION_STATE_PAUSED
    snap = started["snapshot"]
    assert snap["location"]["line"] == 4
    assert "→" in snap["source_snippet"]
    local_map = {v["name"]: v["value"] for v in snap["locals"]}
    assert local_map["i"] == "2"
    assert local_map["val"] == "20"

    # Single-call step over with snapshot
    stepped = await session.step_over(wait=True, include_snapshot=True)
    assert stepped["status"] == SESSION_STATE_PAUSED
    step_locals = {v["name"]: v["value"] for v in stepped["snapshot"]["locals"]}
    assert step_locals["total"] == "21"

    # Continue to uncaught exception and verify exception info in snapshot
    await session.clear_breakpoints()
    exc_stop = await session.cont(wait=True, timeout_seconds=10.0, include_snapshot=True)
    assert exc_stop["status"] == SESSION_STATE_PAUSED
    assert exc_stop["stopped"]["reason"] == "exception"
    exc_snap = exc_stop["snapshot"]
    assert "exception" in exc_snap
    assert "ValueError" in str(exc_snap["exception"])

    ended = await session.cont(wait=True, timeout_seconds=10.0)
    assert ended["status"] == SESSION_STATE_TERMINATED
    out = await session.get_output(stream="stdout", tail_lines=10)
    assert "starting" in out["stdout"]
    await session.close()


@pytest.mark.asyncio
async def test_module_pytest_launch_and_subtle_frame_filtering(tmp_path: pathlib.Path):
    from glasspane.session import SESSION_STATE_PAUSED, SESSION_STATE_TERMINATED, DebugSession

    test_file = tmp_path / "test_demo.py"
    test_file.write_text(
        "def compute(a, b):\n"
        "    total = a + b\n"
        "    return total\n"
        "\n"
        "def test_compute():\n"
        "    assert compute(2, 3) == 5\n",
        encoding="utf-8",
    )

    session = DebugSession(request_timeout=15.0)
    started = await session.start(
        module="pytest",
        args=["-q", str(test_file)],
        cwd=str(tmp_path),
        breakpoints=[{"file": str(test_file), "line": 3}],
        wait_for_stop=True,
        include_snapshot=True,
    )
    assert started["module"] == "pytest"
    assert started["status"] == SESSION_STATE_PAUSED
    snap = started["snapshot"]
    assert snap["location"]["function"] == "compute"
    assert snap["location"]["line"] == 3
    frame_names = [f["name"] for f in snap["frames"]]
    assert "compute" in frame_names
    assert "test_compute" in frame_names
    assert all(not f["subtle"] for f in snap["frames"])

    ended = await session.cont(wait=True, timeout_seconds=10.0)
    assert ended["status"] == SESSION_STATE_TERMINATED
    assert ended["exit_code"] == 0
    await session.close()


@pytest.mark.asyncio
async def test_auto_detects_project_venv_without_debugpy(tmp_path: pathlib.Path):
    import venv

    from glasspane.session import SESSION_STATE_TERMINATED, DebugSession

    venv_dir = tmp_path / ".venv"
    venv.create(venv_dir, with_pip=False, symlinks=True)

    script = tmp_path / "check_py.py"
    script.write_text("import sys\nprint(f'PY={sys.executable}')\n", encoding="utf-8")

    session = DebugSession(request_timeout=10.0)
    started = await session.start(str(script), cwd=str(tmp_path))
    assert ".venv" in (started.get("python") or "")
    ended = await session.wait_for_stop(timeout_seconds=10.0)
    assert ended["status"] == SESSION_STATE_TERMINATED
    assert ".venv" in session.stdout_text
    await session.close()


@pytest.mark.asyncio
async def test_logpoint_and_changed_locals_diff(tmp_path: pathlib.Path):
    from glasspane.session import SESSION_STATE_PAUSED, SESSION_STATE_TERMINATED, DebugSession

    script = tmp_path / "lp_diff.py"
    script.write_text(
        "total = 0\nfor i in range(3):\n    total += (i + 1) * 10\nprint('DONE', total)\n",
        encoding="utf-8",
    )

    session = DebugSession(request_timeout=10.0)
    started = await session.start(
        str(script),
        cwd=str(tmp_path),
        breakpoints=[
            {"file": str(script), "line": 3},
        ],
        wait_for_stop=True,
        include_snapshot=True,
    )
    assert started["status"] == SESSION_STATE_PAUSED
    # Step over once inside the loop and continue to next hit to observe changed_locals.
    next_hit = await session.cont(wait=True, timeout_seconds=10.0, include_snapshot=True)
    assert next_hit["status"] == SESSION_STATE_PAUSED
    assert next_hit["snapshot"]["changed_locals"]["total"] == {"before": "0", "after": "10"}

    # Replace breakpoint with a non-breaking logpoint and run to completion.
    # At the second hit on line 3 total is 10, so resuming executes iteration 2
    # (bringing total to 30) and iteration 3 logs `LP total=30`.
    await session.clear_breakpoints()
    await session.set_breakpoint(str(script), 3, log_message="LP total={total}")
    ended = await session.cont(wait=True, timeout_seconds=10.0)
    assert ended["status"] == SESSION_STATE_TERMINATED
    out = await session.get_output(stream="stdout")
    assert "LP total=30" in out["stdout"]
    assert "DONE 60" in out["stdout"]
    await session.close()


@pytest.mark.asyncio
async def test_debugpy_attach_and_non_destructive_detach(tmp_path: pathlib.Path):
    import socket
    import sys

    from glasspane.session import SESSION_STATE_PAUSED, DebugSession

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    script = tmp_path / "attach_target.py"
    script.write_text(
        "x = 10\ny = x + 32\nprint('ATTACH_OK', y, flush=True)\n",
        encoding="utf-8",
    )
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-Xfrozen_modules=off",
        "-m",
        "debugpy",
        "--listen",
        f"127.0.0.1:{port}",
        "--wait-for-client",
        str(script),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        # Retry briefly until debugpy opens the loopback listener.
        session = DebugSession(request_timeout=10.0)
        last_err: Exception | None = None
        for _ in range(40):
            try:
                started = await session.attach(
                    host="127.0.0.1",
                    port=port,
                    cwd=str(tmp_path),
                    breakpoints=[{"file": str(script), "line": 3}],
                    wait_for_stop=True,
                    wait_timeout_seconds=10.0,
                    include_snapshot=True,
                )
                break
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                await asyncio.sleep(0.05)
        else:
            raise AssertionError(f"Failed to attach to debugpy: {last_err}")

        assert started["attached"] is True
        assert started["status"] == SESSION_STATE_PAUSED
        local_map = {v["name"]: v["value"] for v in started["snapshot"]["locals"]}
        assert local_map["y"] == "42"

        detached = await session.terminate()
        assert detached["status"] == "detached"
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=5.0)
        assert proc.returncode == 0
        assert "ATTACH_OK 42" in stdout.decode("utf-8")
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
