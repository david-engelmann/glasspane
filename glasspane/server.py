"""FastMCP server exposing DAP debugger tools to MCP-aware agents.

Run over stdio (default):
    glasspane
    python -m glasspane.server

Print client configuration snippets:
    glasspane mcp-config --client claude-code --allowed-root /path/to/repo

Inspect available DAP adapters:
    glasspane doctor

Single-session model: one agent, one active debug session at a time.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .adapters import (
    SUPPORTED_ADAPTERS,
    create_adapter,
    infer_adapter,
    list_adapter_status,
)
from .security import (
    DEFAULT_MAX_OUTPUT_BYTES,
    DEFAULT_REQUEST_TIMEOUT,
    LaunchPolicy,
)
from .session import (
    SESSION_STATE_TERMINATED,
    DebugSession,
    NoActiveSessionError,
)

logger = logging.getLogger(__name__)

_state_lock = asyncio.Lock()
_session: DebugSession | None = None
_policy: LaunchPolicy = LaunchPolicy.from_env()


def configure_policy(policy: LaunchPolicy) -> None:
    """Update the active launch policy used by subsequent `debug_launch` calls."""
    global _policy
    _policy = policy


def get_policy() -> LaunchPolicy:
    return _policy


async def _shutdown_active_session() -> None:
    global _session
    async with _state_lock:
        session = _session
        _session = None
    if session is not None:
        await session.close()


@asynccontextmanager
async def _lifespan(_app: FastMCP) -> AsyncIterator[None]:
    try:
        yield
    finally:
        await _shutdown_active_session()


mcp = FastMCP("glasspane", lifespan=_lifespan)


def _format_error(exc: Exception) -> dict[str, Any]:
    return {"error": type(exc).__name__, "message": str(exc)}


async def _require_session() -> DebugSession:
    if _session is None or _session.state == SESSION_STATE_TERMINATED:
        raise NoActiveSessionError("No active debug session. Call `debug_launch` first.")
    return _session


_READ_ONLY_LOCAL = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
_EXECUTE_TOOL = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=True,
    idempotentHint=False,
    openWorldHint=True,
)
_STATEFUL_DEBUG = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
)
_TERMINATE_TOOL = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=True,
    idempotentHint=False,
    openWorldHint=False,
)


# ---------------------------------------------------------------------- tools


@mcp.tool(annotations=_EXECUTE_TOOL)
async def debug_launch(
    program: str | None = None,
    args: list[str] | None = None,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    adapter: str = "auto",
    stop_on_entry: bool = False,
    module: str | None = None,
    python_executable: str | None = None,
    breakpoints: list[dict[str, Any]] | None = None,
    exception_filters: list[str] | None = None,
    wait_for_stop: bool = False,
    timeout_seconds: float | None = None,
    include_snapshot: bool = False,
) -> dict:
    """Launch a local program or Python module under a DAP debugger (executes target code).

    Compound zero-race startup: pass `breakpoints` and/or `exception_filters` to
    register them after DAP `initialized` and before `configurationDone`, plus
    `wait_for_stop=True` and `include_snapshot=True` to launch, hit the first
    breakpoint, and receive source + locals + stack in a single tool call.

    Safety: spawns a local subprocess in its own process group. If glasspane is
    configured with `--allowed-root` (or `GLASSPANE_ALLOWED_ROOTS`), target paths
    and `cwd` must resolve inside an allowed root. For Python (`debugpy`), a
    project virtualenv (`.venv`/`venv` under `cwd`, or `$VIRTUAL_ENV`) is
    auto-detected unless `python_executable` is specified.

    Args:
        program: path to a script (`debugpy`), native debug binary (`lldb-dap`),
            or Go source/`_test.go`/binary (`delve`). Mutually exclusive with `module`.
        args: extra command-line arguments passed to the debuggee.
        cwd: working directory; defaults to the program's parent directory (or
            current directory for `module`).
        env: extra environment variables merged on top of the inherited env.
        adapter: `auto` (infer from extension/header/`module`), `debugpy`,
            `lldb-dap`, or `delve`.
        stop_on_entry: pause at entry before running user code.
        module: dotted Python module name (e.g. `"pytest"`) for `debugpy`.
        python_executable: explicit target Python interpreter for `debugpy`.
        breakpoints: initial breakpoints registered before `configurationDone`,
            each `{"file": ..., "line": ..., "condition"?: ..., "hit_condition"?: ...}`.
        exception_filters: initial DAP exception filters (e.g. `["uncaught"]`).
        wait_for_stop: wait for the first stop event before returning.
        timeout_seconds: timeout for `wait_for_stop`.
        include_snapshot: when stopping, include a side-effect-free `debug_inspect` snapshot.
    """
    global _session
    async with _state_lock:
        if _session is not None:
            previous = _session
            _session = None
            await previous.close()
        try:
            resolved_adapter = (
                infer_adapter(program, module) if adapter.strip().lower() == "auto" else adapter
            )
            adapter_impl = create_adapter(resolved_adapter)
            session = DebugSession(adapter=adapter_impl, policy=_policy)
            result = await session.start(
                program,
                args=args,
                cwd=cwd,
                env=env,
                module=module,
                python_executable=python_executable,
                stop_on_entry=stop_on_entry,
                breakpoints=breakpoints,
                exception_filters=exception_filters,
                wait_for_stop=wait_for_stop,
                wait_timeout_seconds=timeout_seconds,
                include_snapshot=include_snapshot,
            )
            _session = session
            return result
        except Exception as exc:  # noqa: BLE001
            return _format_error(exc)


@mcp.tool(annotations=_EXECUTE_TOOL)
async def debug_attach(
    adapter: str = "debugpy",
    host: str = "127.0.0.1",
    port: int | None = None,
    pid: int | None = None,
    cwd: str | None = None,
    breakpoints: list[dict[str, Any]] | None = None,
    exception_filters: list[str] | None = None,
    wait_for_stop: bool = False,
    timeout_seconds: float | None = None,
    include_snapshot: bool = False,
) -> dict:
    """Attach to an already-running debugger endpoint or local process.

    Safety: TCP attach is restricted to loopback hosts (`127.0.0.1`, `localhost`,
    `::1`) unless glasspane is started with `--allow-remote-attach` (or
    `GLASSPANE_ALLOW_REMOTE_ATTACH=1`). Calling `debug_terminate` after attach
    detaches without killing the target by default (`terminate_debuggee=False`).

    Args:
        adapter: `debugpy` (uses `port`), `delve` (`port` or `pid`), or `lldb-dap` (`pid`).
        host: DAP server host when attaching via `port` (default `"127.0.0.1"`).
        port: TCP port of a listening DAP server (e.g. `debugpy --listen`).
        pid: local process ID to attach to (`lldb-dap` or `delve`).
        cwd: optional working directory for the adapter process.
        breakpoints: optional initial breakpoints registered before `configurationDone`.
        exception_filters: optional initial DAP exception filters.
        wait_for_stop: wait for the first stop event before returning.
        timeout_seconds: timeout for `wait_for_stop`.
        include_snapshot: when stopping, include a side-effect-free `debug_inspect` snapshot.
    """
    global _session
    async with _state_lock:
        if _session is not None:
            previous = _session
            _session = None
            await previous.close()
        try:
            adapter_impl = create_adapter(adapter)
            session = DebugSession(adapter=adapter_impl, policy=_policy)
            result = await session.attach(
                host=host,
                port=port,
                pid=pid,
                cwd=cwd,
                breakpoints=breakpoints,
                exception_filters=exception_filters,
                wait_for_stop=wait_for_stop,
                wait_timeout_seconds=timeout_seconds,
                include_snapshot=include_snapshot,
            )
            _session = session
            return result
        except Exception as exc:  # noqa: BLE001
            return _format_error(exc)


@mcp.tool(annotations=_EXECUTE_TOOL)
async def debug_set_breakpoint(
    file: str,
    line: int,
    condition: str | None = None,
    hit_condition: str | None = None,
    log_message: str | None = None,
) -> dict:
    """Place or update a breakpoint or non-breaking logpoint at `(file, line)`.

    Warning: `condition`, `hit_condition`, and `{expression}` placeholders in
    `log_message` are evaluated inside the running debuggee whenever the line is
    reached and can execute arbitrary code or mutate program state.
    """
    try:
        session = await _require_session()
        return await session.set_breakpoint(file, line, condition, hit_condition, log_message)
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool(annotations=_STATEFUL_DEBUG)
async def debug_set_exception_breakpoints(filters: list[str]) -> dict:
    """Configure DAP exception breakpoint filters (e.g. `["uncaught"]` or `["raised"]`)."""
    try:
        session = await _require_session()
        return await session.set_exception_breakpoints(filters)
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool(annotations=_READ_ONLY_LOCAL)
async def debug_exception_info(thread_id: int | None = None) -> dict:
    """Fetch structured exception details when paused on an exception."""
    try:
        session = await _require_session()
        return await session.exception_info(thread_id)
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool(annotations=_STATEFUL_DEBUG)
async def debug_remove_breakpoint(file: str, line: int) -> dict:
    """Remove a previously set breakpoint at `(file, line)`."""
    try:
        session = await _require_session()
        return await session.remove_breakpoint(file, line)
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool(annotations=_STATEFUL_DEBUG)
async def debug_clear_breakpoints(file: str | None = None) -> dict:
    """Clear breakpoints in `file`, or across all files when omitted."""
    try:
        session = await _require_session()
        return await session.clear_breakpoints(file)
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool(annotations=_READ_ONLY_LOCAL)
async def debug_list_breakpoints() -> dict:
    """List all breakpoints set in this session, grouped by source file."""
    try:
        session = await _require_session()
        return await session.list_breakpoints()
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool(annotations=_STATEFUL_DEBUG)
async def debug_wait_for_stop(
    timeout_seconds: float | None = None,
    include_snapshot: bool = False,
) -> dict:
    """Wait until the debuggee pauses (breakpoint, step, exception) or terminates."""
    try:
        session = await _require_session()
        return await session.wait_for_stop(timeout_seconds, include_snapshot=include_snapshot)
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool(annotations=_STATEFUL_DEBUG)
async def debug_continue(
    wait: bool = False,
    timeout_seconds: float | None = None,
    include_snapshot: bool = False,
) -> dict:
    """Resume execution until the next breakpoint, exception, or program exit.

    Set `wait=True` (and optionally `include_snapshot=True`) to wait for the
    next stop and inspect in one tool call.
    """
    try:
        session = await _require_session()
        return await session.cont(
            wait=wait,
            timeout_seconds=timeout_seconds,
            include_snapshot=include_snapshot,
        )
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool(annotations=_STATEFUL_DEBUG)
async def debug_step_over(
    wait: bool = False,
    timeout_seconds: float | None = None,
    include_snapshot: bool = False,
) -> dict:
    """Execute the next source line, stepping over function calls.

    Set `wait=True` (and optionally `include_snapshot=True`) to pause and
    receive the updated source/locals snapshot in one tool call.
    """
    try:
        session = await _require_session()
        return await session.step_over(
            wait=wait,
            timeout_seconds=timeout_seconds,
            include_snapshot=include_snapshot,
        )
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool(annotations=_STATEFUL_DEBUG)
async def debug_step_in(
    wait: bool = False,
    timeout_seconds: float | None = None,
    include_snapshot: bool = False,
) -> dict:
    """Step into the next function call on the current line.

    Set `wait=True` (and optionally `include_snapshot=True`) to pause and
    receive the updated source/locals snapshot in one tool call.
    """
    try:
        session = await _require_session()
        return await session.step_in(
            wait=wait,
            timeout_seconds=timeout_seconds,
            include_snapshot=include_snapshot,
        )
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool(annotations=_STATEFUL_DEBUG)
async def debug_step_out(
    wait: bool = False,
    timeout_seconds: float | None = None,
    include_snapshot: bool = False,
) -> dict:
    """Run until the current function returns, then pause in the caller.

    Set `wait=True` (and optionally `include_snapshot=True`) to pause and
    receive the updated source/locals snapshot in one tool call.
    """
    try:
        session = await _require_session()
        return await session.step_out(
            wait=wait,
            timeout_seconds=timeout_seconds,
            include_snapshot=include_snapshot,
        )
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool(annotations=_READ_ONLY_LOCAL)
async def debug_inspect(
    frame_index: int = 0,
    context_lines: int = 5,
    max_locals: int = 40,
    include_subtle_frames: bool = False,
    include_output_tail: int = 20,
) -> dict:
    """Capture a pure, side-effect-free snapshot of the paused state.

    Returns stop metadata, filtered stack frames, source snippet (strictly
    enforcing `--allowed-root`), bounded locals via `scopes`+`variables` (zero
    `evaluate` calls), exception info when stopped on an exception, and output tails.
    """
    try:
        session = await _require_session()
        return await session.inspect(
            frame_index=frame_index,
            context_lines=context_lines,
            max_locals=max_locals,
            include_subtle_frames=include_subtle_frames,
            include_output_tail=include_output_tail,
        )
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool(annotations=_READ_ONLY_LOCAL)
async def debug_get_output(stream: str = "both", tail_lines: int = 100) -> dict:
    """Read captured stdout/stderr tail lines and truncation flags.

    Works both while the session is running/paused and after termination.
    """
    try:
        if _session is None:
            raise NoActiveSessionError("No active debug session. Call `debug_launch` first.")
        return await _session.get_output(stream=stream, tail_lines=tail_lines)
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool(annotations=_STATEFUL_DEBUG)
async def debug_pause(thread_id: int | None = None) -> dict:
    """Asynchronously interrupt running execution."""
    try:
        session = await _require_session()
        return await session.pause(thread_id)
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool(annotations=_EXECUTE_TOOL)
async def debug_evaluate(
    expression: str,
    frame_id: int | None = None,
    context: str = "watch",
) -> dict:
    """Evaluate an expression in the paused program's scope.

    Warning: evaluation executes inside the paused debuggee process and CAN
    have side effects (calling functions, mutating objects, I/O). Defaults to
    `context="watch"`, which rejects assignment statements in Python (`debugpy`);
    `context="repl"` (full statement execution) is disabled unless glasspane is
    started with `--allow-repl` (or `GLASSPANE_ALLOW_REPL=1`).

    Prefer `debug_scopes` + `debug_variables` for pure, side-effect-free
    inspection of locals and globals.
    """
    try:
        session = await _require_session()
        return await session.evaluate(expression, frame_id, context=context)
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool(annotations=_READ_ONLY_LOCAL)
async def debug_stack_trace(thread_id: int | None = None) -> dict:
    """Get the current call stack of the paused thread."""
    try:
        session = await _require_session()
        return await session.stack_trace(thread_id)
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool(annotations=_READ_ONLY_LOCAL)
async def debug_scopes(frame_id: int) -> dict:
    """List variable scopes (Locals, Globals, ...) for a stack frame."""
    try:
        session = await _require_session()
        return await session.scopes(frame_id)
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool(annotations=_READ_ONLY_LOCAL)
async def debug_variables(variables_reference: int) -> dict:
    """Expand a variable reference (from a scope or parent variable)."""
    try:
        session = await _require_session()
        return await session.variables(variables_reference)
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool(annotations=_READ_ONLY_LOCAL)
async def debug_threads() -> dict:
    """List the program's threads (id + name)."""
    try:
        session = await _require_session()
        return await session.threads()
    except Exception as exc:  # noqa: BLE001
        return _format_error(exc)


@mcp.tool(annotations=_TERMINATE_TOOL)
async def debug_terminate(terminate_debuggee: bool | None = None) -> dict:
    """End the debug session (terminates launched processes; detaches attached ones by default)."""
    global _session
    async with _state_lock:
        try:
            session = await _require_session()
            result = await session.terminate(terminate_debuggee=terminate_debuggee)
            _session = None
            return result
        except Exception as exc:  # noqa: BLE001
            if _session is not None and _session.state == SESSION_STATE_TERMINATED:
                _session = None
            return _format_error(exc)


# ---------------------------------------------------------------------- prompts


@mcp.prompt()
def debug_failing_test(test_target: str, failure_hint: str = "") -> str:
    """Workflow prompt to diagnose a failing test without temporary print() edits."""
    hint = f" Failure hint: {failure_hint}." if failure_hint.strip() else ""
    return (
        f"Use glasspane to debug `{test_target}` with zero edits to source files.{hint} "
        "Set a breakpoint at the failing assertion or suspect line via `debug_launch` "
        "(`module='pytest'` for Python tests, or point `program` at `*_test.go` for Go) "
        "with `wait_for_stop=True` and `include_snapshot=True`. Inspect `locals`, "
        "`changed_locals`, and `source_snippet`, step with `debug_step_over(wait=True, "
        "include_snapshot=True)` if needed, finish with `debug_terminate()`, and report "
        "the exact root cause."
    )


@mcp.prompt()
def diagnose_exception(program: str, args: str = "") -> str:
    """Workflow prompt to catch an uncaught exception at its origin frame."""
    arg_clause = f" with args `{args}`" if args.strip() else ""
    return (
        f"Launch `{program}`{arg_clause} using `debug_launch` with "
        "`exception_filters=['uncaught']`, `wait_for_stop=True`, and "
        "`include_snapshot=True`. Read `snapshot.exception`, `snapshot.frames`, and "
        "`snapshot.locals` (avoid `debug_evaluate` unless necessary), finish with "
        "`debug_terminate()`, and explain the root cause and fix."
    )


@mcp.prompt()
def trace_without_editing(program: str, file: str, line: int, expression: str) -> str:
    """Workflow prompt to trace runtime values using a non-breaking logpoint."""
    return (
        f"Launch `{program}` with `debug_launch` and a logpoint at `{file}:{line}` "
        f"(`log_message='{expression}'`), run to completion, read the captured trace "
        "with `debug_get_output(stream='stdout')`, and finish with `debug_terminate()`. "
        "Do not edit any source files."
    )


# ---------------------------------------------------------------------- resources


@mcp.resource("debug://session-state")
async def resource_session_state() -> str:
    if _session is None:
        return json.dumps({"state": "no_session"})
    return _json(
        {
            "state": _session.state,
            "adapter": _session.adapter.adapter_id,
            "program": _session.program,
            "module": _session.module,
            "python": _session.target_python,
            "cwd": _session.cwd,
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
            "disconnect_reason": _session.disconnect_reason,
            "stdout_truncated": _session.stdout_truncated,
            "stderr_truncated": _session.stderr_truncated,
        }
    )


@mcp.resource("debug://breakpoints")
async def resource_breakpoints() -> str:
    if _session is None:
        return json.dumps({"breakpoints": {}})
    return _json({"breakpoints": _session.breakpoints})


@mcp.resource("debug://output/stdout")
async def resource_output_stdout() -> str:
    if _session is None:
        return ""
    return _session.stdout_text


@mcp.resource("debug://output/stderr")
async def resource_output_stderr() -> str:
    if _session is None:
        return ""
    return _session.stderr_text


# ---------------------------------------------------------------------- CLI


def build_mcp_config(
    client: str,
    *,
    python_executable: str | None = None,
    allowed_roots: list[str] | None = None,
    timeout: float | None = None,
    allow_repl: bool = False,
    allow_remote_attach: bool = False,
) -> str:
    """Render copy-paste MCP configuration for a supported client."""
    command = python_executable or sys.executable
    args = ["-m", "glasspane.server"]
    for root in allowed_roots or []:
        args.extend(["--allowed-root", str(Path(root).expanduser().resolve())])
    if timeout is not None:
        args.extend(["--timeout", str(timeout)])
    if allow_repl:
        args.append("--allow-repl")
    if allow_remote_attach:
        args.append("--allow-remote-attach")

    normalized = client.strip().lower()
    if normalized == "claude-code":
        quoted_args = " ".join(json.dumps(arg) for arg in args)
        return f"claude mcp add glasspane -- {json.dumps(command)} {quoted_args}"
    if normalized == "codex":
        toml_args = ", ".join(json.dumps(arg) for arg in args)
        return f"[mcp_servers.glasspane]\ncommand = {json.dumps(command)}\nargs = [{toml_args}]"
    if normalized == "cursor":
        return json.dumps(
            {"mcpServers": {"glasspane": {"command": command, "args": args}}},
            indent=2,
        )
    if normalized == "warp":
        return json.dumps(
            {"glasspane": {"command": command, "args": args}},
            indent=2,
        )
    raise ValueError(
        f"Unsupported client {client!r}. Choose from: claude-code, codex, cursor, warp"
    )


def _format_doctor_report() -> str:
    lines = [
        f"glasspane doctor (Python {sys.version.split()[0]}, {sys.platform})",
        f"supported adapters: {', '.join(SUPPORTED_ADAPTERS)}",
        "",
    ]
    for entry in list_adapter_status():
        state = "available" if entry["available"] else "missing"
        exe = f" ({entry['executable']})" if entry["executable"] else ""
        lines.append(
            f"- {entry['adapter']}: {state}{exe} | {entry['languages']} | {entry['status']}"
        )
    return "\n".join(lines)


def _json(value: Any) -> str:
    return json.dumps(value, default=str)


def _add_server_policy_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--allowed-root",
        action="append",
        dest="allowed_roots",
        metavar="DIR",
        help="Restrict debug_launch targets, cwd, and breakpoints to DIR (repeatable).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        metavar="SECONDS",
        help=f"Per-request DAP timeout (default: {DEFAULT_REQUEST_TIMEOUT:.0f}s).",
    )
    parser.add_argument(
        "--max-output-bytes",
        type=int,
        default=None,
        metavar="BYTES",
        help=f"Max buffered stdout/stderr bytes per stream (default: {DEFAULT_MAX_OUTPUT_BYTES}).",
    )
    parser.add_argument(
        "--allow-repl",
        action="store_true",
        help="Allow debug_evaluate(context='repl') for full statement execution.",
    )
    parser.add_argument(
        "--allow-remote-attach",
        action="store_true",
        help="Allow debug_attach to connect to non-loopback hosts.",
    )


def main(argv: list[str] | None = None) -> None:
    args_list = list(sys.argv[1:] if argv is None else argv)

    if args_list and args_list[0] == "mcp-config":
        cfg_parser = argparse.ArgumentParser(
            prog="glasspane mcp-config",
            description="Print copy-paste MCP client configuration for glasspane.",
        )
        cfg_parser.add_argument(
            "--client",
            choices=("claude-code", "codex", "cursor", "warp"),
            required=True,
        )
        cfg_parser.add_argument(
            "--allowed-root",
            action="append",
            dest="allowed_roots",
            metavar="DIR",
        )
        cfg_parser.add_argument("--timeout", type=float, default=None)
        cfg_parser.add_argument("--allow-repl", action="store_true")
        cfg_parser.add_argument("--allow-remote-attach", action="store_true")
        parsed = cfg_parser.parse_args(args_list[1:])
        print(
            build_mcp_config(
                parsed.client,
                allowed_roots=parsed.allowed_roots,
                timeout=parsed.timeout,
                allow_repl=parsed.allow_repl,
                allow_remote_attach=parsed.allow_remote_attach,
            )
        )
        return

    if args_list and args_list[0] == "doctor":
        print(_format_doctor_report())
        return

    parser = argparse.ArgumentParser(
        prog="glasspane",
        description=("DAP-MCP bridge over stdio. Subcommands: `mcp-config`, `doctor`."),
    )
    _add_server_policy_args(parser)
    parsed = parser.parse_args(args_list)

    env_policy = LaunchPolicy.from_env()
    allowed_roots = (
        tuple(Path(r) for r in parsed.allowed_roots)
        if parsed.allowed_roots
        else env_policy.allowed_roots
    )
    policy = LaunchPolicy(
        allowed_roots=allowed_roots,
        request_timeout=(env_policy.request_timeout if parsed.timeout is None else parsed.timeout),
        max_output_bytes=(
            env_policy.max_output_bytes
            if parsed.max_output_bytes is None
            else parsed.max_output_bytes
        ),
        allow_repl_evaluate=env_policy.allow_repl_evaluate or parsed.allow_repl,
        allow_remote_attach=env_policy.allow_remote_attach or parsed.allow_remote_attach,
    )
    configure_policy(policy)
    logging.basicConfig(level=logging.INFO)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
