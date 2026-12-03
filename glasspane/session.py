"""High-level debug session that orchestrates the DAP handshake and the tool surface.

A `DebugSession` wraps:
  * an `Adapter` that knows how to spawn the DAP server
  * a `DAPClient` that speaks the wire protocol
  * the user-facing operations the MCP server tools call

Lifecycle:
  1. `start(...)` spawns the debugger, connects, sends `initialize`,
     wait for `initialized` event, send breakpoints (none yet) + `configurationDone`
     and `launch`. Then the program runs until it hits a breakpoint or exits.
  2. tool methods (`set_breakpoint`, `evaluate`, `stack_trace`, and others) each map
     to one DAP request.
  3. `terminate()` / `close()` send `disconnect` and kill the subprocess if needed.

The session also accumulates state from DAP events so the MCP resource layer
(`current-frame`, `breakpoints`, `output/...`, `session-state`) can be served
without an extra DAP round trip on every read.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

from .adapters import Adapter, DebugpyAdapter
from .dap_client import DAPClient

logger = logging.getLogger(__name__)


SESSION_STATE_INITIALIZING = "initializing"
SESSION_STATE_RUNNING = "running"
SESSION_STATE_PAUSED = "paused"
SESSION_STATE_TERMINATED = "terminated"


@dataclass
class StoppedInfo:
    """Captured from the DAP `stopped` event so we know which thread to query."""

    thread_id: int
    reason: str
    description: str | None = None
    hit_breakpoint_ids: list[int] = field(default_factory=list)


class NoActiveSessionError(RuntimeError):
    """Raised when a session method is called before start or after the session ends."""


class SessionNotPausedError(RuntimeError):
    """Operation requires the debugger to be paused (e.g. `evaluate`, `stack_trace`)."""


class DebugSession:
    """Launch a program through an Adapter, then expose DAP operations as methods."""

    def __init__(self, adapter: Adapter | None = None):
        self.adapter: Adapter = adapter or DebugpyAdapter()
        self.client: DAPClient | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._launch_arguments: dict | None = None
        self._launch_task: asyncio.Task[Any] | None = None

        self.state: str = SESSION_STATE_INITIALIZING
        self.stopped: StoppedInfo | None = None
        self.breakpoints: dict[str, list[dict]] = {}  # source path -> verified breakpoints
        self.output_stdout: list[str] = []
        self.output_stderr: list[str] = []
        self.exit_code: int | None = None

        self._initialized_event = asyncio.Event()
        self._stopped_event = asyncio.Event()
        self._terminated_event = asyncio.Event()

    # ---------------------------------------------------------------- lifecycle

    async def start(
        self,
        program: str,
        args: list[str] | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
    ) -> dict:
        """Spawn the adapter, complete the DAP handshake, and start the program."""
        adapter_session = await self.adapter.launch(program, args=args, cwd=cwd, env=env)
        self._process = adapter_session.process
        self._launch_arguments = adapter_session.launch_arguments
        # The adapter chooses launch vs attach based on its DAP topology.
        # debugpy in `--listen` mode requires `attach`; a future
        # `debugpy.adapter`-based adapter will use `launch`. Read off the
        # arguments dict so the session doesn't need to care.
        request_kind = adapter_session.launch_arguments.get("request", "launch")

        self.client = DAPClient(adapter_session.reader, adapter_session.writer)
        self.client.add_event_listener(self._on_event)
        await self.client.start()

        capabilities = await self.client.request(
            "initialize",
            {
                "clientID": "glasspane",
                "clientName": "glasspane",
                "adapterID": "debugpy",
                "pathFormat": "path",
                "linesStartAt1": True,
                "columnsStartAt1": True,
                "supportsRunInTerminalRequest": False,
                "supportsVariableType": True,
                "supportsVariablePaging": False,
                "supportsProgressReporting": False,
            },
        )

        # DAP handshake ordering with debugpy:
        #   1. We send `launch`. debugpy then starts setting up the debuggee but
        #      doesn't yet let it run. The `launch` response stays in flight
        #      until after `configurationDone`.
        #   2. debugpy emits `initialized` once it's ready for configuration
        #      (breakpoints, exception filters, …).
        #   3. We send `configurationDone`. *Now* the debuggee starts running
        #      and `launch` finally responds.
        # If we await `launch` before `configurationDone` we deadlock, hence
        # the fire-and-forget task.
        self._launch_task = asyncio.create_task(
            self.client.request(request_kind, self._launch_arguments),
            name=f"dap-{request_kind}",
        )
        try:
            await asyncio.wait_for(self._initialized_event.wait(), timeout=10.0)
        except asyncio.TimeoutError as exc:
            await self.close()
            raise RuntimeError(
                "DAP adapter did not emit `initialized` within 10s, handshake failed"
            ) from exc

        await self.client.request("configurationDone")
        self.state = SESSION_STATE_RUNNING
        return {
            "status": "running",
            "adapter_capabilities": capabilities or {},
        }

    async def terminate(self) -> dict:
        """Disconnect the debugger, stop the program, and close the session."""
        self._require_active()
        try:
            await self.client.request("disconnect", {"terminateDebuggee": True})  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            logger.debug("disconnect request failed; killing process", exc_info=True)
        await self.close()
        return {"status": "terminated", "exit_code": self.exit_code}

    async def close(self) -> None:
        """Close the DAP client and stop the adapter process if it is still running."""
        if self.client is not None:
            await self.client.close()
            self.client = None
        if self._process is not None and self._process.returncode is None:
            try:
                self._process.terminate()
                await asyncio.wait_for(self._process.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                self._process.kill()
                await self._process.wait()
            except ProcessLookupError:
                pass
        self.state = SESSION_STATE_TERMINATED

    # ---------------------------------------------------------------- tools

    async def set_breakpoint(
        self, file: str, line: int, condition: str | None = None
    ) -> dict:
        """Set or replace breakpoints in one source file and return the verified set."""
        self._require_active()
        existing = self.breakpoints.get(file, [])
        existing_specs = [
            {"line": bp["line"], **({"condition": bp["condition"]} if bp.get("condition") else {})}
            for bp in existing
        ]
        new_spec: dict[str, Any] = {"line": line}
        if condition:
            new_spec["condition"] = condition
        breakpoints_to_set = existing_specs + [new_spec]
        body = await self.client.request(  # type: ignore[union-attr]
            "setBreakpoints",
            {
                "source": {"path": file},
                "breakpoints": breakpoints_to_set,
                "lines": [bp["line"] for bp in breakpoints_to_set],
            },
        )
        verified = (body or {}).get("breakpoints", [])
        self.breakpoints[file] = [
            {
                "line": spec["line"],
                "condition": spec.get("condition"),
                "verified": v.get("verified", False),
                "id": v.get("id"),
                "message": v.get("message"),
            }
            for spec, v in zip(breakpoints_to_set, verified)
        ]
        return {"breakpoints": self.breakpoints[file]}

    async def list_breakpoints(self) -> dict:
        """Return all breakpoints recorded on this session, grouped by source path."""
        return {"breakpoints": dict(self.breakpoints)}

    async def cont(self) -> dict:
        """Resume the paused program until the next stop or exit."""
        return await self._issue_run_command("continue")

    async def step_over(self) -> dict:
        """Step over the current source line."""
        return await self._issue_run_command("next")

    async def step_in(self) -> dict:
        """Step into the next function call on the current line."""
        return await self._issue_run_command("stepIn")

    async def step_out(self) -> dict:
        """Run until the current function returns, then pause in the caller."""
        return await self._issue_run_command("stepOut")

    async def pause(self) -> dict:
        """Request that the running program pause."""
        self._require_active()
        thread_id = self._first_thread_id()
        await self.client.request("pause", {"threadId": thread_id})  # type: ignore[union-attr]
        return {"status": "pause requested"}

    async def evaluate(
        self, expression: str, frame_id: int | None = None, context: str = "repl"
    ) -> dict:
        """Evaluate an expression in a paused frame and return the DAP result body."""
        self._require_paused()
        body = await self.client.request(  # type: ignore[union-attr]
            "evaluate",
            {"expression": expression, "frameId": frame_id, "context": context},
        )
        return body or {}

    async def stack_trace(self, thread_id: int | None = None) -> dict:
        """Return the call stack of the paused thread."""
        self._require_paused()
        tid = thread_id if thread_id is not None else self._stopped_thread_id()
        body = await self.client.request("stackTrace", {"threadId": tid})  # type: ignore[union-attr]
        return body or {"stackFrames": []}

    async def scopes(self, frame_id: int) -> dict:
        """Return the variable scopes for one stack frame."""
        self._require_paused()
        body = await self.client.request("scopes", {"frameId": frame_id})  # type: ignore[union-attr]
        return body or {"scopes": []}

    async def variables(self, variables_reference: int) -> dict:
        """Expand one variable reference into its children."""
        self._require_paused()
        body = await self.client.request(  # type: ignore[union-attr]
            "variables", {"variablesReference": variables_reference}
        )
        return body or {"variables": []}

    async def threads(self) -> dict:
        """List the threads in the debuggee."""
        self._require_active()
        body = await self.client.request("threads")  # type: ignore[union-attr]
        return body or {"threads": []}

    # ---------------------------------------------------------------- helpers

    def _require_active(self) -> None:
        if self.client is None or self.state == SESSION_STATE_TERMINATED:
            raise NoActiveSessionError(
                "No active debug session. Call `debug.launch` first."
            )

    def _require_paused(self) -> None:
        self._require_active()
        if self.state != SESSION_STATE_PAUSED or self.stopped is None:
            raise SessionNotPausedError(
                "Operation requires the debugger to be paused. Set a breakpoint and "
                "wait for the program to hit it, or call `debug.pause`."
            )

    def _stopped_thread_id(self) -> int:
        if self.stopped is None:
            raise SessionNotPausedError("Cannot infer thread: debugger isn't paused.")
        return self.stopped.thread_id

    def _first_thread_id(self) -> int:
        # Used for `pause` (no stopped state to read from yet). Callers can still
        # override by passing an explicit thread id; for v1 we keep the surface
        # simple and pause "the" thread.
        if self.stopped is not None:
            return self.stopped.thread_id
        return 1

    async def _issue_run_command(self, dap_command: str) -> dict:
        self._require_paused()
        thread_id = self._stopped_thread_id()
        # Reset paused state proactively so callers can't misuse this between
        # a step request and the resulting stopped event.
        self._stopped_event.clear()
        self.state = SESSION_STATE_RUNNING
        prior_stopped = self.stopped
        self.stopped = None
        try:
            await self.client.request(dap_command, {"threadId": thread_id})  # type: ignore[union-attr]
        except Exception:
            # Restore prior state on failure so callers get an accurate read.
            self.state = SESSION_STATE_PAUSED
            self.stopped = prior_stopped
            raise
        return {"status": "running"}

    # ---------------------------------------------------------------- events

    async def _on_event(self, event: str, body: dict | None) -> None:
        body = body or {}
        if event == "initialized":
            self._initialized_event.set()
        elif event == "stopped":
            self.stopped = StoppedInfo(
                thread_id=int(body.get("threadId", 1)),
                reason=str(body.get("reason", "unknown")),
                description=body.get("description"),
                hit_breakpoint_ids=list(body.get("hitBreakpointIds", []) or []),
            )
            self.state = SESSION_STATE_PAUSED
            self._stopped_event.set()
        elif event == "continued":
            self.state = SESSION_STATE_RUNNING
            self.stopped = None
        elif event == "output":
            category = body.get("category", "console")
            text = body.get("output", "")
            if category == "stderr":
                self.output_stderr.append(text)
            else:
                self.output_stdout.append(text)
        elif event == "exited":
            self.exit_code = body.get("exitCode")
        elif event == "terminated":
            self.state = SESSION_STATE_TERMINATED
            self._terminated_event.set()
