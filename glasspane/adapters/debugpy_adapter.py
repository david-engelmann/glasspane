"""debugpy adapter that spawns the Python debugger and connects over TCP.

debugpy's `--listen` mode boots a DAP server on a TCP port, blocks waiting for
a client to connect (`--wait-for-client`), and then runs the user's program
under it. We pick a free ephemeral port, spawn debugpy on it, and connect.
"""

from __future__ import annotations

import asyncio
import os
import socket
import sys

from .base import Adapter, AdapterError, AdapterSession

_CONNECT_RETRY_INTERVAL = 0.1
_CONNECT_RETRY_LIMIT = 50  # 5s total


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class DebugpyAdapter(Adapter):
    """Start debugpy in listen mode and connect to it over a local TCP port."""

    def __init__(self, python_executable: str | None = None):
        self.python = python_executable or sys.executable

    async def launch(
        self,
        program: str,
        args: list[str] | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
    ) -> AdapterSession:
        port = _free_tcp_port()
        cmd = [
            self.python,
            "-m", "debugpy",
            "--listen", f"127.0.0.1:{port}",
            "--wait-for-client",
            program,
            *(args or []),
        ]
        merged_env = {**os.environ, **(env or {})}
        process = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=cwd,
            env=merged_env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        reader, writer = await self._connect_with_retry(port, process)
        # In `--listen` mode, debugpy embeds itself in the same Python process
        # as the program-under-debug, so it's "already attached" before any
        # DAP client shows up. We send `attach` (not `launch`) on the wire;
        # that's what debugpy expects in this topology.
        attach_arguments = {
            "name": "Python: debugpy attach",
            "type": "python",
            "request": "attach",
            "justMyCode": False,
            "stopOnEntry": False,
        }
        return AdapterSession(
            process=process,
            reader=reader,
            writer=writer,
            launch_arguments=attach_arguments,
        )

    @staticmethod
    async def _connect_with_retry(
        port: int, process: asyncio.subprocess.Process
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        for _ in range(_CONNECT_RETRY_LIMIT):
            if process.returncode is not None:
                stderr = b""
                if process.stderr is not None:
                    try:
                        stderr = await asyncio.wait_for(process.stderr.read(2048), timeout=1.0)
                    except asyncio.TimeoutError:
                        pass
                raise AdapterError(
                    f"debugpy exited before accepting a DAP connection "
                    f"(rc={process.returncode}): {stderr.decode('utf-8', errors='replace')}"
                )
            try:
                return await asyncio.open_connection("127.0.0.1", port)
            except (ConnectionRefusedError, OSError):
                await asyncio.sleep(_CONNECT_RETRY_INTERVAL)
        raise AdapterError(
            f"debugpy did not accept a DAP connection on 127.0.0.1:{port} within "
            f"{_CONNECT_RETRY_LIMIT * _CONNECT_RETRY_INTERVAL:.1f}s"
        )
