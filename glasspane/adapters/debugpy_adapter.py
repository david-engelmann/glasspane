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
from pathlib import Path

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


def detect_project_python(cwd: str | Path | None) -> str | None:
    """Find a project virtualenv Python executable without resolving symlinks.

    Preserving the venv path (instead of calling `Path.resolve()`) keeps
    `pyvenv.cfg` discovery intact so the debuggee sees the project's packages.
    """
    candidates: list[str] = []
    if cwd is not None:
        base = os.path.abspath(os.path.expanduser(str(cwd)))
        for rel in (
            os.path.join(".venv", "bin", "python"),
            os.path.join("venv", "bin", "python"),
            os.path.join(".venv", "Scripts", "python.exe"),
            os.path.join("venv", "Scripts", "python.exe"),
        ):
            candidates.append(os.path.join(base, rel))

    venv_env = os.environ.get("VIRTUAL_ENV")
    if venv_env and venv_env.strip():
        venv_base = os.path.abspath(os.path.expanduser(venv_env.strip()))
        candidates.append(os.path.join(venv_base, "bin", "python"))
        candidates.append(os.path.join(venv_base, "Scripts", "python.exe"))

    for candidate in candidates:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


class DebugpyAdapter(Adapter):
    adapter_id = "debugpy"
    display_name = "Python (debugpy)"

    def __init__(self, python_executable: str | None = None):
        self._explicit_python = python_executable
        self._adapter_python = sys.executable
        self.python = python_executable or sys.executable

    async def launch(
        self,
        program: str | None,
        args: list[str] | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        *,
        module: str | None = None,
        python_executable: str | None = None,
        stop_on_entry: bool = False,
        max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    ) -> AdapterSession:
        if (program is None) == (module is None):
            raise AdapterError("debugpy requires exactly one of `program` or `module`")

        # Always spawn `debugpy.adapter` from glasspane's own interpreter so
        # `debugpy` is guaranteed importable even when debugging a project venv
        # that does not have `debugpy` installed.
        adapter_cmd = [self._adapter_python]
        if sys.version_info >= (3, 11):
            # Prevents missed breakpoints and noisy stderr warnings on Python 3.11+.
            adapter_cmd.append("-Xfrozen_modules=off")
        adapter_cmd.extend(["-m", "debugpy.adapter"])

        target_python = (
            python_executable
            or self._explicit_python
            or detect_project_python(cwd)
            or sys.executable
        )
        target_python_args: list[str] = []
        if target_python == sys.executable and sys.version_info >= (3, 11):
            target_python_args.append("-Xfrozen_modules=off")

        process = await asyncio.create_subprocess_exec(
            *adapter_cmd,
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
            "args": list(args or []),
            "cwd": cwd,
            "env": merged_env,
            "python": target_python,
            "pythonArgs": target_python_args,
            "console": "internalConsole",
            "justMyCode": False,
            "stopOnEntry": stop_on_entry,
        }
        if module is not None:
            launch_arguments["module"] = module
        else:
            launch_arguments["program"] = program
        return AdapterSession(
            process=process,
            reader=process.stdout,
            writer=process.stdin,
            launch_arguments=launch_arguments,
            adapter_id=self.adapter_id,
            stderr_buffer=stderr_buffer,
            drain_tasks=drain_tasks,
        )

    async def attach(
        self,
        *,
        host: str | None = None,
        port: int | None = None,
        pid: int | None = None,
        cwd: str | None = None,
        max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    ) -> AdapterSession:
        if port is None:
            raise AdapterError(
                "debugpy attach requires `port` (start the target with "
                "`python -m debugpy --listen 127.0.0.1:<port> --wait-for-client <script>`)"
            )
        target_host = host or "127.0.0.1"
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(target_host, port),
                timeout=10.0,
            )
        except Exception as exc:
            raise AdapterError(
                f"Failed to connect to debugpy at {target_host}:{port}: {exc}"
            ) from exc

        launch_arguments: dict = {
            "name": "Python: debugpy attach",
            "type": "debugpy",
            "request": "attach",
            "justMyCode": False,
        }
        return AdapterSession(
            process=None,
            reader=reader,
            writer=writer,
            launch_arguments=launch_arguments,
            adapter_id=self.adapter_id,
        )
