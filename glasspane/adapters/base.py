"""Adapter interface and shared subprocess lifecycle helpers for DAP servers."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..security import BoundedOutputBuffer

_PROCESS_TERMINATE_TIMEOUT = 2.0
_PROCESS_KILL_TIMEOUT = 2.0


class AdapterError(RuntimeError):
    """Adapter failed to spawn or connect to its DAP server."""


async def drain_stream(
    stream: asyncio.StreamReader | None,
    buffer: BoundedOutputBuffer,
) -> None:
    """Continuously drain a subprocess pipe into a bounded buffer.

    Prevents the child process from deadlocking once the OS pipe buffer fills.
    """
    if stream is None:
        return
    try:
        while True:
            chunk = await stream.read(4096)
            if not chunk:
                break
            buffer.append(chunk.decode("utf-8", errors="replace"))
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        pass


async def terminate_process_group(
    process: asyncio.subprocess.Process | None,
    timeout: float = _PROCESS_TERMINATE_TIMEOUT,
) -> None:
    """Terminate a spawned adapter and its entire process group, then reap it."""
    if process is None or process.returncode is not None:
        return

    def _signal_group(sig: signal.Signals) -> None:
        if os.name == "posix":
            try:
                os.killpg(process.pid, sig)
                return
            except (ProcessLookupError, PermissionError, OSError):
                pass
        try:
            if sig == signal.SIGKILL:
                process.kill()
            else:
                process.terminate()
        except ProcessLookupError:
            pass

    _signal_group(signal.SIGTERM)
    try:
        await asyncio.wait_for(process.wait(), timeout=timeout)
        return
    except asyncio.TimeoutError:
        pass
    except ProcessLookupError:
        return

    _signal_group(signal.SIGKILL)
    with contextlib.suppress(asyncio.TimeoutError, ProcessLookupError):
        await asyncio.wait_for(process.wait(), timeout=_PROCESS_KILL_TIMEOUT)


async def cancel_tasks(tasks: list[asyncio.Task[None]]) -> None:
    """Cancel and await background tasks without raising."""
    for task in tasks:
        if not task.done():
            task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    tasks.clear()


@dataclass
class AdapterSession:
    process: asyncio.subprocess.Process | None
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    launch_arguments: dict
    adapter_id: str = "debugpy"
    stdout_buffer: BoundedOutputBuffer | None = None
    stderr_buffer: BoundedOutputBuffer | None = None
    drain_tasks: list[asyncio.Task[None]] = field(default_factory=list)
    on_output: Callable[[str, str], None] | None = None
    cleanup_paths: list[Path] = field(default_factory=list)


class Adapter(ABC):
    """Spawns a DAP server and returns connected streams."""

    adapter_id: str = "unknown"
    display_name: str = "Unknown adapter"

    @abstractmethod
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
        max_output_bytes: int = 1_048_576,
    ) -> AdapterSession:
        """Spawn a DAP server set up to launch `program` (or `module`) and return
        the connected DAP transport plus the `launch`/`attach` request arguments.
        """

    async def attach(
        self,
        *,
        host: str | None = None,
        port: int | None = None,
        pid: int | None = None,
        cwd: str | None = None,
        max_output_bytes: int = 1_048_576,
    ) -> AdapterSession:
        """Attach to an already-running DAP server or local process."""
        raise AdapterError(f"{self.adapter_id} does not support attach")
