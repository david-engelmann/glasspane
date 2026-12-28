"""Node.js / TypeScript adapter using the built-in zero-dependency V8 Inspector bridge.

Requires only `node` on PATH (no `vscode-js-debug` or npm packages needed).
TypeScript files (`.ts`, `.mts`, `.cts`) run natively on Node >= 22.6.
"""

from __future__ import annotations

import asyncio
import os
import shutil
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

_BRIDGE_PATH = Path(__file__).with_name("_node_dap_bridge.mjs")


def find_node(explicit_path: str | None = None) -> str | None:
    """Locate the `node` executable."""
    if explicit_path:
        path = Path(explicit_path)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
        return shutil.which(explicit_path)
    return shutil.which("node")


class NodeAdapter(Adapter):
    adapter_id = "node"
    display_name = "Node.js / TypeScript (V8 Inspector)"

    def __init__(self, node_executable: str | None = None):
        self.executable = node_executable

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
                "node requires a JavaScript or TypeScript file path "
                "(does not support Python module launch)"
            )
        node_bin = find_node(self.executable)
        if node_bin is None:
            raise AdapterError(
                "node executable not found on PATH. Install Node.js 18+ (22.6+ for TypeScript)."
            )
        if not _BRIDGE_PATH.is_file():
            raise AdapterError(f"Built-in Node DAP bridge missing: {_BRIDGE_PATH}")

        process = await asyncio.create_subprocess_exec(
            node_bin,
            str(_BRIDGE_PATH),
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
                name="node-dap-bridge-stderr",
            ),
        ]

        if process.stdin is None or process.stdout is None:
            await terminate_process_group(process)
            await cancel_tasks(drain_tasks)
            raise AdapterError("node DAP bridge subprocess failed to provide stdio pipes")

        merged_env = {**os.environ, **(env or {})}
        launch_arguments: dict = {
            "name": "Node.js: V8 Inspector launch",
            "type": "node",
            "request": "launch",
            "program": program,
            "args": list(args or []),
            "cwd": cwd or str(Path(program).resolve().parent),
            "env": merged_env,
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
