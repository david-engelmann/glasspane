"""debugpy adapter — spawn `python -m debugpy.adapter` and speak DAP over stdio.

Unlike `debugpy --listen` (which opens a loopback TCP socket and expects an
`attach` request where `stopOnEntry` is ignored), `debugpy.adapter` speaks
standard DAP over stdin/stdout, supports real `launch` requests with working
`stopOnEntry`, and avoids binding any listening socket.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys

from ..security import DEFAULT_MAX_OUTPUT_BYTES, BoundedOutputBuffer
from .base import (
    Adapter,
    AdapterError,
    AdapterSession,
    cancel_tasks,
    drain_stream,
    terminate_process_group,
)


def debugpy_installed() -> bool:
    return importlib.util.find_spec("debugpy") is not None


class DebugpyAdapter(Adapter):
    adapter_id = "debugpy"
    display_name = "Python (debugpy)"

    def __init__(self, python_executable: str | None = None):
        self.python = python_executable or sys.executable

    async def launch(
        self,
        program: str,
        args: list[str] | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        *,
        stop_on_entry: bool = False,
        max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    ) -> AdapterSession:
        cmd = [self.python]
        python_args: list[str] = []
        if self.python == sys.executable and sys.version_info >= (3, 11):
            # Prevents missed breakpoints and noisy stderr warnings on Python 3.11+.
            python_args.append("-Xfrozen_modules=off")
            cmd.extend(python_args)
        cmd.extend(["-m", "debugpy.adapter"])

        process = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=cwd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=(os.name == "posix"),
        )
        stderr_buffer = BoundedOutputBuffer(max_bytes=max_output_bytes)
        drain_tasks = [
            asyncio.create_task(
                drain_stream(process.stderr, stderr_buffer),
                name="debugpy-adapter-stderr",
            ),
        ]

        if process.stdin is None or process.stdout is None:
            await terminate_process_group(process)
            await cancel_tasks(drain_tasks)
            raise AdapterError("debugpy.adapter subprocess failed to provide stdio pipes")

        merged_env = {**os.environ, **(env or {})}
        launch_arguments: dict = {
            "name": "Python: debugpy launch",
            "type": "debugpy",
            "request": "launch",
            "program": program,
            "args": list(args or []),
            "cwd": cwd,
            "env": merged_env,
            "python": self.python,
            "pythonArgs": python_args,
            "console": "internalConsole",
            "justMyCode": False,
            "stopOnEntry": stop_on_entry,
        }
        return AdapterSession(
            process=process,
            reader=process.stdout,
            writer=process.stdin,
            launch_arguments=launch_arguments,
            adapter_id=self.adapter_id,
            stderr_buffer=stderr_buffer,
            drain_tasks=drain_tasks,
        )
