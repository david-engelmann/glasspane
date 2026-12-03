"""FastMCP server exposing DAP debugger tools to MCP-aware agents.

Wire it up in `~/.warp/.mcp.json` (or any MCP client config) like:

    {
      "glasspane": {
        "command": "/path/to/glasspane/.venv/bin/python",
        "args": ["-m", "glasspane.server"]
      }
    }

Single-session model for v1: one agent, one debug session at a time. Concurrent
sessions / multi-process debug graphs are out of scope until the underlying
state model has clearly outgrown the simple lifecycle.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from mcp.server.fastmcp import FastMCP

from .session import (
    DebugSession,
    NoActiveSessionError,
    SessionNotPausedError,
    SESSION_STATE_TERMINATED,
)

logger = logging.getLogger(__name__)

mcp = FastMCP("glasspane")
_state_lock = asyncio.Lock()
_session: DebugSession | None = None


def _format_error(exc: Exception) -> dict[str, Any]:
    return {"error": type(exc).__name__, "message": str(exc)}


async def _require_session() -> DebugSession:
    if _session is None or _session.state == SESSION_STATE_TERMINATED:
        raise NoActiveSessionError(
            "No active debug session. Call `debug_launch` first."
        )
    return _session


# ---------------------------------------------------------------------- tools


@mcp.tool()
async def debug_launch(
    program: str,
    args: list[str] | None = None,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
) -> dict:
    """Launch a Python program under debugpy.

    Args:
        program: absolute path to the .py file to run.
        args: extra command-line arguments to pass to the program.
        cwd: working directory; defaults to the program's directory.
        env: extra environment variables (merged on top of the inherited env).

    Returns the adapter's reported capabilities and the new session state.
    The program runs until it hits a breakpoint, calls `pause()`, or exits.
    """
    global _session
    async with _state_lock:
        if _session is not None and _session.state != SESSION_STATE_TERMINATED:
            await _session.close()
        _session = DebugSession()
        try:
            return await _session.start(program, args=args, cwd=cwd, env=env)
        except Exception as exc:  # noqa: BLE001
            await _session.close()
            _session = None
            return _format_error(exc)


@mcp.tool()
async def debug_set_breakpoint(file: str, line: int, condition: str | None = None) -> dict:
    """Place (or update) a breakpoint. `condition` is a Python expression
    evaluated in the breakpoint's scope; the debugger pauses only when it's truthy.
    """
    try:
        session = await _require_session()
        return await session.set_breakpoint(file, line, condition)
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool()
async def debug_list_breakpoints() -> dict:
    """List all breakpoints set in this session, grouped by source file."""
    try:
        session = await _require_session()
        return await session.list_breakpoints()
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool()
async def debug_continue() -> dict:
    """Resume execution until the next breakpoint, exception, or program exit."""
    try:
        session = await _require_session()
        return await session.cont()
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool()
async def debug_step_over() -> dict:
    """Execute the next source line, stepping over function calls."""
    try:
        session = await _require_session()
        return await session.step_over()
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool()
async def debug_step_in() -> dict:
    """Step into the next function call on the current line."""
    try:
        session = await _require_session()
        return await session.step_in()
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool()
async def debug_step_out() -> dict:
    """Run until the current function returns, then pause in the caller."""
    try:
        session = await _require_session()
        return await session.step_out()
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool()
async def debug_pause() -> dict:
    """Asynchronously interrupt running execution."""
    try:
        session = await _require_session()
        return await session.pause()
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool()
async def debug_evaluate(expression: str, frame_id: int | None = None) -> dict:
    """Evaluate a Python expression in the paused program's scope.

    `frame_id` defaults to the topmost frame on the stopped thread. Pass an
    explicit `frame_id` (from `debug_stack_trace`) to evaluate in a caller
    frame instead.
    """
    try:
        session = await _require_session()
        return await session.evaluate(expression, frame_id)
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool()
async def debug_stack_trace(thread_id: int | None = None) -> dict:
    """Get the current call stack of the paused thread."""
    try:
        session = await _require_session()
        return await session.stack_trace(thread_id)
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool()
async def debug_scopes(frame_id: int) -> dict:
    """List variable scopes (Locals, Globals, …) for a stack frame."""
    try:
        session = await _require_session()
        return await session.scopes(frame_id)
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool()
async def debug_variables(variables_reference: int) -> dict:
    """Expand a variable reference (from a scope or a parent variable)."""
    try:
        session = await _require_session()
        return await session.variables(variables_reference)
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool()
async def debug_threads() -> dict:
    """List the program's threads (id + name)."""
    try:
        session = await _require_session()
        return await session.threads()
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool()
async def debug_terminate() -> dict:
    """End the debug session and kill the program."""
    global _session
    try:
        session = await _require_session()
        result = await session.terminate()
        _session = None
        return result
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


# ---------------------------------------------------------------------- resources


@mcp.resource("debug://session-state")
async def resource_session_state() -> str:
    """Return the current session state and stop information as JSON."""
    if _session is None:
        return '{"state": "no_session"}'
    return _json(
        {
            "state": _session.state,
            "stopped": (
                {
                    "thread_id": _session.stopped.thread_id,
                    "reason": _session.stopped.reason,
                    "description": _session.stopped.description,
                    "hit_breakpoint_ids": _session.stopped.hit_breakpoint_ids,
                }
                if _session.stopped is not None
                else None
            ),
            "exit_code": _session.exit_code,
        }
    )


@mcp.resource("debug://breakpoints")
async def resource_breakpoints() -> str:
    """Return the breakpoints recorded on the current session as JSON."""
    if _session is None:
        return '{"breakpoints": {}}'
    return _json({"breakpoints": _session.breakpoints})


@mcp.resource("debug://output/stdout")
async def resource_output_stdout() -> str:
    """Return captured program stdout, or an empty string if no session is active."""
    if _session is None:
        return ""
    return "".join(_session.output_stdout)


@mcp.resource("debug://output/stderr")
async def resource_output_stderr() -> str:
    """Return captured program stderr, or an empty string if no session is active."""
    if _session is None:
        return ""
    return "".join(_session.output_stderr)


# ---------------------------------------------------------------------- helpers


def _json(value: Any) -> str:
    import json

    return json.dumps(value, default=str)


def main() -> None:
    """Run the MCP server over stdio."""
    logging.basicConfig(level=logging.INFO)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
