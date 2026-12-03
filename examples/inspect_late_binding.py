"""Pause examples/buggy_late_binding.py under debugpy and evaluate each adder.

Run from the repository root after installing the package with `pip install -e '.[dev]'`.

    python examples/inspect_late_binding.py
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
PROGRAM = ROOT / "examples" / "buggy_late_binding.py"
BREAKPOINT_LINE = 28


async def main() -> None:
    session = DebugSession()
    try:
        await session.start(
            program=str(PROGRAM),
            cwd=str(ROOT),
            env={"PYTHONPATH": str(ROOT)},
        )
        await session.set_breakpoint(str(PROGRAM), BREAKPOINT_LINE)

        deadline = asyncio.get_running_loop().time() + 10.0
        while session.state == SESSION_STATE_RUNNING:
            if asyncio.get_running_loop().time() > deadline:
                raise SystemExit("debugpy did not pause at the breakpoint within 10s")
            await asyncio.sleep(0.05)

        if session.state != SESSION_STATE_PAUSED:
            raise SystemExit(f"expected paused, got {session.state}")

        reason = session.stopped.reason if session.stopped is not None else "unknown"
        rel = PROGRAM.relative_to(ROOT).as_posix()
        print(f"paused at {rel}:{BREAKPOINT_LINE} ({reason})")

        stack = await session.stack_trace()
        frames = stack.get("stackFrames", [])
        if not frames:
            raise SystemExit("stackTrace returned no frames")

        frame_id = frames[0]["id"]
        for index in range(3):
            expr = f"adders[{index}](10)"
            result = await session.evaluate(expr, frame_id=frame_id)
            print(f"{expr} = {result.get('result', '')}")

        # Ending the session here is enough. A continue from this line
        # stayed paused at the same breakpoint in debugpy, so the script
        # does not wait for the fixture to raise.
        await session.terminate()
    finally:
        await session.close()


if __name__ == "__main__":
    asyncio.run(main())
