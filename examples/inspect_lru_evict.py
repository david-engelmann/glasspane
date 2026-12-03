"""Pause examples/buggy_lru_evict.py under debugpy, then step over the overflowing put.

Run from the repository root after installing the package with `pip install -e '.[dev]'`.

    python examples/inspect_lru_evict.py
"""

from __future__ import annotations

import asyncio
import pathlib

from glasspane.session import (
    SESSION_STATE_PAUSED,
    SESSION_STATE_RUNNING,
    DebugSession,
)

ROOT = pathlib.Path(__file__).resolve().parent.parent
PROGRAM = ROOT / "examples" / "buggy_lru_evict.py"
BREAKPOINT_LINE = 45


async def _wait_paused(session: DebugSession, what: str) -> None:
    deadline = asyncio.get_running_loop().time() + 10.0
    while session.state == SESSION_STATE_RUNNING:
        if asyncio.get_running_loop().time() > deadline:
            raise SystemExit(f"debugpy did not pause {what} within 10s")
        await asyncio.sleep(0.05)
    if session.state != SESSION_STATE_PAUSED:
        raise SystemExit(f"expected paused {what}, got {session.state}")


async def _top_frame(session: DebugSession) -> dict:
    stack = await session.stack_trace()
    frames = stack.get("stackFrames", [])
    if not frames:
        raise SystemExit("stackTrace returned no frames")
    return frames[0]


def _rel_pause_line(frame: dict) -> str:
    source = (frame.get("source") or {}).get("path") or ""
    try:
        rel = pathlib.Path(source).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        rel = source
    return f"{rel}:{frame.get('line', '?')}"


async def main() -> None:
    session = DebugSession()
    try:
        await session.start(
            program=str(PROGRAM),
            cwd=str(ROOT),
            env={"PYTHONPATH": str(ROOT)},
        )
        await session.set_breakpoint(str(PROGRAM), BREAKPOINT_LINE)
        await _wait_paused(session, "at the overflowing put")

        reason = session.stopped.reason if session.stopped is not None else "unknown"
        frame = await _top_frame(session)
        print(f"paused at {_rel_pause_line(frame)} ({reason})")

        keys_before = await session.evaluate("cache.keys()", frame_id=frame["id"])
        print(f"cache.keys() before put('d') = {keys_before.get('result', '')}")

        await session.step_over()
        await _wait_paused(session, "after stepping over the overflowing put")

        reason = session.stopped.reason if session.stopped is not None else "unknown"
        frame = await _top_frame(session)
        print(f"paused at {_rel_pause_line(frame)} ({reason})")

        keys_after = await session.evaluate("cache.keys()", frame_id=frame["id"])
        print(f"cache.keys() after put('d') = {keys_after.get('result', '')}")

        await session.cont()
        deadline = asyncio.get_running_loop().time() + 10.0
        while session.state != "terminated":
            if asyncio.get_running_loop().time() > deadline:
                break
            await asyncio.sleep(0.05)
    finally:
        await session.close()


if __name__ == "__main__":
    asyncio.run(main())
