"""Adapter interface for DAP server spawn strategies."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass


class AdapterError(RuntimeError):
    """Adapter failed to spawn or connect to its DAP server."""


@dataclass
class AdapterSession:
    """The process and DAP streams produced by a successful Adapter.launch."""

    process: asyncio.subprocess.Process
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    launch_arguments: dict


class Adapter(ABC):
    """Spawns a DAP server and returns connected streams.

    Implementations vary in whether they:
      * spawn the program-under-debug as a child of the DAP server
        (the `launch` request model, and debugpy works this way), or
      * attach to an already-running process (the `attach` model).

    For v1 we only support the `launch` model.
    """

    @abstractmethod
    async def launch(
        self,
        program: str,
        args: list[str] | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
    ) -> AdapterSession:
        """Spawn a DAP server set up to launch `program` and return the
        connected DAP transport plus the `launch` request arguments to send.
        """
