"""lldb-dap adapter — spawn LLVM/Xcode `lldb-dap` and speak DAP over stdio.

Supports native executables compiled with debug symbols (e.g., C, C++, Rust).
Note: `lldb-dap` uses standard DAP over stdio (unlike debugpy's TCP `--listen`
mode), exercising the transport-agnostic `Adapter` abstraction directly.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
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

_MACOS_LLDB_DAP_CANDIDATES = (
    "/Applications/Xcode.app/Contents/Developer/usr/bin/lldb-dap",
    "/Library/Developer/CommandLineTools/usr/bin/lldb-dap",
)


def find_lldb_dap(explicit_path: str | None = None) -> str | None:
    """Locate an `lldb-dap` binary without invoking the debugger interactively."""
    if explicit_path:
        path = Path(explicit_path)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
        found = shutil.which(explicit_path)
        return found

    on_path = shutil.which("lldb-dap")
    if on_path:
        return on_path

    if sys.platform == "darwin":
        xcrun = shutil.which("xcrun")
        if xcrun:
            try:
                result = subprocess.run(
                    [xcrun, "-f", "lldb-dap"],
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                    check=False,
                )
                candidate = result.stdout.strip()
                if result.returncode == 0 and candidate and Path(candidate).is_file():
                    return candidate
            except (OSError, subprocess.TimeoutExpired):
                pass
        for candidate in _MACOS_LLDB_DAP_CANDIDATES:
            if Path(candidate).is_file() and os.access(candidate, os.X_OK):
                return candidate

    return None


class LldbDapAdapter(Adapter):
    adapter_id = "lldb-dap"
    display_name = "Native (lldb-dap)"

    def __init__(self, lldb_dap_executable: str | None = None):
        self.executable = lldb_dap_executable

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
        if module is not None or program is None:
            raise AdapterError(
                "lldb-dap requires a compiled native executable path "
                "(does not support Python module launch)"
            )
        binary = find_lldb_dap(self.executable)
        if binary is None:
            raise AdapterError(
                "lldb-dap executable not found. Install Xcode Command Line Tools "
                "(macOS) or LLVM's lldb package (Linux), or pass an explicit path."
            )

        # Avoid opening an interactive stdin; DAP framing runs on stdin/stdout.
        process = await asyncio.create_subprocess_exec(
            binary,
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
                name="lldb-dap-stderr",
            ),
        ]

        if process.stdin is None or process.stdout is None:
            await terminate_process_group(process)
            await cancel_tasks(drain_tasks)
            raise AdapterError("lldb-dap subprocess failed to provide stdio pipes")

        merged_env = {**os.environ, **(env or {})}
        launch_arguments: dict = {
            "name": "Native: lldb-dap launch",
            "type": "lldb",
            "request": "launch",
            "program": program,
            "args": list(args or []),
            "cwd": cwd or str(Path(program).resolve().parent),
            # List form (`KEY=VALUE`) works across older and newer lldb-dap versions.
            "env": [f"{k}={v}" for k, v in merged_env.items()],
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

    async def attach(
        self,
        *,
        host: str | None = None,
        port: int | None = None,
        pid: int | None = None,
        cwd: str | None = None,
        max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    ) -> AdapterSession:
        if pid is None:
            raise AdapterError("lldb-dap attach requires `pid`")
        binary = find_lldb_dap(self.executable)
        if binary is None:
            raise AdapterError(
                "lldb-dap executable not found. Install Xcode Command Line Tools "
                "(macOS) or LLVM's lldb package (Linux), or pass an explicit path."
            )
        process = await asyncio.create_subprocess_exec(
            binary,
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
                name="lldb-dap-attach-stderr",
            ),
        ]
        if process.stdin is None or process.stdout is None:
            await terminate_process_group(process)
            await cancel_tasks(drain_tasks)
            raise AdapterError("lldb-dap subprocess failed to provide stdio pipes")

        return AdapterSession(
            process=process,
            reader=process.stdout,
            writer=process.stdin,
            launch_arguments={
                "name": "Native: lldb-dap attach",
                "type": "lldb",
                "request": "attach",
                "pid": pid,
            },
            adapter_id=self.adapter_id,
            stderr_buffer=stderr_buffer,
            drain_tasks=drain_tasks,
        )
