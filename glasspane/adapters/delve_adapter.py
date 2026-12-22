"""Delve (`dlv dap`) adapter — debug Go source files and compiled binaries.

Uses `dlv dap --client-addr=127.0.0.1:<port>` so `glasspane` binds an ephemeral
loopback listener for a single connection, accepts `dlv`, and closes the
listening socket immediately. Supports both `mode="debug"` (`.go` source) and
`mode="exec"` (precompiled binary).
"""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from ..security import DEFAULT_MAX_OUTPUT_BYTES, BoundedOutputBuffer
from .base import (
    Adapter,
    AdapterError,
    AdapterSession,
    cancel_tasks,
    drain_stream,
    terminate_process_group,
)

_CONNECT_TIMEOUT = 15.0


def find_dlv(explicit_path: str | None = None) -> str | None:
    """Locate the Go Delve (`dlv`) binary."""
    if explicit_path:
        path = Path(explicit_path)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
        return shutil.which(explicit_path)

    on_path = shutil.which("dlv")
    if on_path:
        return on_path

    # Common default Go bin locations when GOPATH/bin isn't on MCP server PATH.
    go_bin_candidates = [
        Path.home() / "go" / "bin" / "dlv",
    ]
    gopath = os.environ.get("GOPATH")
    if gopath:
        go_bin_candidates.insert(0, Path(gopath) / "bin" / "dlv")
    for candidate in go_bin_candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


class DelveAdapter(Adapter):
    adapter_id = "delve"
    display_name = "Go (delve)"

    def __init__(self, dlv_executable: str | None = None):
        self.executable = dlv_executable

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
        binary = find_dlv(self.executable)
        if binary is None:
            raise AdapterError(
                "dlv (Delve) executable not found. Install with: "
                "`go install github.com/go-delve/delve/cmd/dlv@latest`"
            )

        conn_future: asyncio.Future[tuple[asyncio.StreamReader, asyncio.StreamWriter]] = (
            asyncio.get_running_loop().create_future()
        )

        async def _on_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            if not conn_future.done():
                conn_future.set_result((reader, writer))
            else:
                writer.close()

        listener = await asyncio.start_server(_on_client, host="127.0.0.1", port=0)
        sock = listener.sockets[0]
        port = int(sock.getsockname()[1])

        process: asyncio.subprocess.Process | None = None
        drain_tasks: list[asyncio.Task[None]] = []
        stderr_buffer = BoundedOutputBuffer(max_bytes=max_output_bytes)
        stdout_buffer = BoundedOutputBuffer(max_bytes=max_output_bytes)

        try:
            process = await asyncio.create_subprocess_exec(
                binary,
                "dap",
                f"--client-addr=127.0.0.1:{port}",
                cwd=cwd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=(os.name == "posix"),
            )
            drain_tasks = [
                asyncio.create_task(drain_stream(process.stdout, stdout_buffer), name="dlv-stdout"),
                asyncio.create_task(drain_stream(process.stderr, stderr_buffer), name="dlv-stderr"),
            ]
            wait_task = asyncio.create_task(process.wait(), name="dlv-wait")
            try:
                waiters: set[asyncio.Future[Any]] = {conn_future, wait_task}
                done, _ = await asyncio.wait(
                    waiters,
                    timeout=_CONNECT_TIMEOUT,
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                if not wait_task.done():
                    wait_task.cancel()
                    await asyncio.gather(wait_task, return_exceptions=True)

            if not conn_future.done():
                await asyncio.gather(*drain_tasks, return_exceptions=True)
                stderr = stderr_buffer.get_text().strip()
                if len(stderr) > 2048:
                    stderr = stderr[-2048:]
                if not done:
                    raise AdapterError(
                        f"dlv dap did not connect back within {_CONNECT_TIMEOUT:.1f}s"
                        + (f": {stderr}" if stderr else "")
                    )
                raise AdapterError(
                    f"dlv dap exited before connecting (rc={process.returncode})"
                    + (f": {stderr}" if stderr else "")
                )

            reader, writer = conn_future.result()
        except BaseException:
            listener.close()
            await terminate_process_group(process)
            await cancel_tasks(drain_tasks)
            raise
        else:
            # Close the listening socket immediately after accepting our single dlv client.
            # Do NOT call `await listener.wait_closed()` here: on Python 3.12+ it waits
            # for already-accepted client sockets (i.e. dlv's live DAP connection) to close.
            listener.close()

        is_source = program.endswith(".go")
        merged_env = {**os.environ, **(env or {})}
        launch_arguments: dict = {
            "name": "Go: dlv dap launch",
            "type": "go",
            "request": "launch",
            "mode": "debug" if is_source else "exec",
            "program": program,
            "args": list(args or []),
            "cwd": cwd or str(Path(program).resolve().parent),
            "env": merged_env,
            "stopOnEntry": stop_on_entry,
        }
        if is_source:
            # Keep dlv from leaving `__debug_bin*` artifacts in the user's workspace.
            launch_arguments["output"] = str(
                Path(tempfile.gettempdir()) / f"glasspane-dlv-{os.getpid()}-{port}"
            )
        return AdapterSession(
            process=process,
            reader=reader,
            writer=writer,
            launch_arguments=launch_arguments,
            adapter_id=self.adapter_id,
            stdout_buffer=stdout_buffer,
            stderr_buffer=stderr_buffer,
            drain_tasks=drain_tasks,
        )
