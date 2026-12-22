"""High-level debug session — orchestrates DAP handshake + tool surface.

A `DebugSession` wraps:
  * an `Adapter` that knows how to spawn the DAP server
  * a `DAPClient` that speaks the wire protocol with timeouts and limits
  * bounded stdout/stderr buffers and deterministic process-group teardown

Lifecycle:
  1. `start(...)` — spawn debugger, connect, send `initialize`, fire-and-forget
     `launch`/`attach`, wait for `initialized` event, send `configurationDone`.
     If any step fails, the subprocess group and client are cleaned up immediately.
  2. tool methods (`set_breakpoint`, `wait_for_stop`, `evaluate`, `stack_trace`, …)
  3. `terminate()` / `close()` — send `disconnect` (with timeout), close DAP
     transport, terminate & reap the adapter/debuggee process group.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from typing import Any

from .adapters import (
    Adapter,
    DebugpyAdapter,
    cancel_tasks,
    terminate_process_group,
)
from .dap_client import DAPClient, DAPTimeoutError
from .security import (
    DEFAULT_MAX_OUTPUT_BYTES,
    DEFAULT_REQUEST_TIMEOUT,
    BoundedOutputBuffer,
    LaunchPolicy,
    SecurityError,
    validate_args,
    validate_env,
    validate_evaluate_request,
    validate_line,
    validate_program_and_cwd,
    validate_source_file,
    validate_timeout,
)

logger = logging.getLogger(__name__)


SESSION_STATE_INITIALIZING = "initializing"
SESSION_STATE_RUNNING = "running"
SESSION_STATE_PAUSED = "paused"
SESSION_STATE_TERMINATED = "terminated"

_HANDSHAKE_TIMEOUT = 10.0
_DISCONNECT_TIMEOUT = 5.0


@dataclass
class StoppedInfo:
    """Captured from the DAP `stopped` event so we know which thread to query."""

    thread_id: int
    reason: str
    description: str | None = None
    hit_breakpoint_ids: list[int] = field(default_factory=list)


class NoActiveSessionError(RuntimeError):
    pass


class SessionNotPausedError(RuntimeError):
    """Operation requires the debugger to be paused (e.g. `evaluate`, `stack_trace`)."""


class DebugSession:
    def __init__(
        self,
        adapter: Adapter | None = None,
        *,
        policy: LaunchPolicy | None = None,
        request_timeout: float | None = None,
        max_output_bytes: int | None = None,
        allow_repl_evaluate: bool | None = None,
    ):
        self.adapter: Adapter = adapter or DebugpyAdapter()
        base_policy = policy or LaunchPolicy()
        self.policy = LaunchPolicy(
            allowed_roots=base_policy.allowed_roots,
            request_timeout=(
                base_policy.request_timeout if request_timeout is None else request_timeout
            ),
            max_output_bytes=(
                base_policy.max_output_bytes if max_output_bytes is None else max_output_bytes
            ),
            allow_repl_evaluate=(
                base_policy.allow_repl_evaluate
                if allow_repl_evaluate is None
                else allow_repl_evaluate
            ),
        )
        self.client: DAPClient | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._drain_tasks: list[asyncio.Task[None]] = []
        self._proc_stdout_buffer: BoundedOutputBuffer | None = None
        self._proc_stderr_buffer: BoundedOutputBuffer | None = None
        self._launch_arguments: dict | None = None
        self._launch_task: asyncio.Task[Any] | None = None

        self.program: str | None = None
        self.cwd: str | None = None
        self.state: str = SESSION_STATE_INITIALIZING
        self.stopped: StoppedInfo | None = None
        self.disconnect_reason: str | None = None
        self.breakpoints: dict[str, list[dict]] = {}  # canonical path -> breakpoints
        self._stdout_buffer = BoundedOutputBuffer(max_bytes=self.policy.max_output_bytes)
        self._stderr_buffer = BoundedOutputBuffer(max_bytes=self.policy.max_output_bytes)
        self.exit_code: int | None = None

        self._initialized_event = asyncio.Event()
        self._stopped_event = asyncio.Event()
        self._terminated_event = asyncio.Event()
        self._close_lock = asyncio.Lock()

    @property
    def output_stdout(self) -> list[str]:
        return self._stdout_buffer.chunks()

    @property
    def output_stderr(self) -> list[str]:
        return self._stderr_buffer.chunks()

    @property
    def stdout_text(self) -> str:
        text = self._stdout_buffer.get_text()
        if text:
            return text
        if self._proc_stdout_buffer is not None:
            return self._proc_stdout_buffer.get_text()
        return ""

    @property
    def stderr_text(self) -> str:
        text = self._stderr_buffer.get_text()
        if text:
            return text
        if self._proc_stderr_buffer is not None:
            return self._proc_stderr_buffer.get_text()
        return ""

    @property
    def stdout_truncated(self) -> bool:
        return self._stdout_buffer.truncated or bool(
            self._proc_stdout_buffer is not None and self._proc_stdout_buffer.truncated
        )

    @property
    def stderr_truncated(self) -> bool:
        return self._stderr_buffer.truncated or bool(
            self._proc_stderr_buffer is not None and self._proc_stderr_buffer.truncated
        )

    @property
    def pid(self) -> int | None:
        return self._process.pid if self._process is not None else None

    # ---------------------------------------------------------------- lifecycle

    async def start(
        self,
        program: str,
        args: list[str] | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        *,
        stop_on_entry: bool = False,
    ) -> dict:
        resolved_program, resolved_cwd = validate_program_and_cwd(program, cwd, self.policy)
        clean_args = validate_args(args)
        clean_env = validate_env(env)
        self.program = str(resolved_program)
        self.cwd = str(resolved_cwd)

        adapter_session = await self.adapter.launch(
            str(resolved_program),
            args=clean_args,
            cwd=str(resolved_cwd),
            env=clean_env,
            stop_on_entry=stop_on_entry,
            max_output_bytes=self.policy.max_output_bytes,
        )
        self._process = adapter_session.process
        self._drain_tasks = list(adapter_session.drain_tasks)
        self._proc_stdout_buffer = adapter_session.stdout_buffer
        self._proc_stderr_buffer = adapter_session.stderr_buffer
        self._launch_arguments = adapter_session.launch_arguments
        request_kind = str(adapter_session.launch_arguments.get("request", "launch"))

        self.client = DAPClient(
            adapter_session.reader,
            adapter_session.writer,
            request_timeout=self.policy.request_timeout,
            on_disconnect=self._on_disconnect,
        )
        self.client.add_event_listener(self._on_event)

        try:
            await self.client.start()
            handshake_timeout = min(self.policy.request_timeout, _HANDSHAKE_TIMEOUT)
            capabilities = await self.client.request(
                "initialize",
                {
                    "clientID": "glasspane",
                    "clientName": "glasspane",
                    "adapterID": adapter_session.adapter_id or self.adapter.adapter_id,
                    "pathFormat": "path",
                    "linesStartAt1": True,
                    "columnsStartAt1": True,
                    "supportsRunInTerminalRequest": False,
                    "supportsVariableType": True,
                    "supportsVariablePaging": False,
                    "supportsProgressReporting": False,
                },
                timeout=handshake_timeout,
            )

            # DAP handshake ordering (required by debugpy and lldb-dap):
            #   1. Send `launch`/`attach` without awaiting yet — adapters hold the
            #      response until after `configurationDone`.
            #   2. Wait for the `initialized` event (or early disconnect).
            #   3. Send `configurationDone` so the debuggee begins running (or
            #      pauses at entry if `stop_on_entry=True`).
            self._launch_task = asyncio.create_task(
                self.client.request(
                    request_kind,
                    self._launch_arguments,
                    timeout=None,
                ),
                name=f"dap-{request_kind}",
            )
            self._launch_task.add_done_callback(self._consume_launch_task_result)

            try:
                await asyncio.wait_for(self._initialized_event.wait(), timeout=handshake_timeout)
            except asyncio.TimeoutError as exc:
                stderr_tail = self._stderr_tail()
                suffix = f" ({stderr_tail})" if stderr_tail else ""
                raise RuntimeError(
                    f"DAP adapter did not emit `initialized` within "
                    f"{handshake_timeout:.1f}s — handshake failed{suffix}"
                ) from exc

            if self.state == SESSION_STATE_TERMINATED or self.client.closed:
                stderr_tail = self._stderr_tail()
                detail = self.disconnect_reason or "adapter exited during handshake"
                suffix = f" ({stderr_tail})" if stderr_tail else ""
                raise RuntimeError(f"DAP session failed during handshake: {detail}{suffix}")

            await self.client.request("configurationDone", timeout=handshake_timeout)
            # Do not overwrite PAUSED/TERMINATED if stop_on_entry or fast exit fired early.
            if self.state == SESSION_STATE_INITIALIZING:
                self.state = SESSION_STATE_RUNNING
            result: dict[str, Any] = {
                "status": self.state,
                "adapter": adapter_session.adapter_id or self.adapter.adapter_id,
                "program": self.program,
                "cwd": self.cwd,
                "adapter_capabilities": capabilities or {},
            }
            if self.stopped is not None:
                result["stopped"] = self._stopped_dict()
            return result
        except BaseException:
            await self.close()
            raise

    async def terminate(self) -> dict:
        self._require_active()
        client = self.client
        if client is not None and not client.closed:
            try:
                await client.request(
                    "disconnect",
                    {"terminateDebuggee": True},
                    timeout=min(self.policy.request_timeout, _DISCONNECT_TIMEOUT),
                )
            except Exception:  # noqa: BLE001
                logger.debug("disconnect request failed; terminating process group", exc_info=True)
        await self.close()
        return {"status": "terminated", "exit_code": self.exit_code}

    async def close(self) -> None:
        async with self._close_lock:
            self.state = SESSION_STATE_TERMINATED
            self.stopped = None
            self._terminated_event.set()
            self._initialized_event.set()

            client = self.client
            self.client = None
            if client is not None:
                await client.close()

            launch_task = self._launch_task
            self._launch_task = None
            if launch_task is not None and not launch_task.done():
                launch_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await launch_task

            process = self._process
            if process is not None and process.returncode is None:
                await terminate_process_group(process)

            await cancel_tasks(self._drain_tasks)

    # ---------------------------------------------------------------- tools

    async def wait_for_stop(self, timeout_seconds: float | None = None) -> dict:
        """Wait until the session pauses (breakpoint/step/entry) or terminates."""
        timeout = validate_timeout(
            self.policy.request_timeout if timeout_seconds is None else timeout_seconds
        )
        if self.state == SESSION_STATE_PAUSED and self.stopped is not None:
            return {"status": self.state, "stopped": self._stopped_dict()}
        if self.state == SESSION_STATE_TERMINATED:
            return {
                "status": self.state,
                "exit_code": self.exit_code,
                "disconnect_reason": self.disconnect_reason,
            }

        self._stopped_event.clear()
        stop_wait = asyncio.create_task(self._stopped_event.wait(), name="wait-stopped")
        term_wait = asyncio.create_task(self._terminated_event.wait(), name="wait-terminated")
        try:
            done, pending = await asyncio.wait(
                {stop_wait, term_wait},
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        except BaseException:
            stop_wait.cancel()
            term_wait.cancel()
            await asyncio.gather(stop_wait, term_wait, return_exceptions=True)
            raise

        if not done:
            raise DAPTimeoutError(
                f"Program did not pause or terminate within {timeout:.1f}s "
                f"(current state: {self.state})"
            )

        if self.state == SESSION_STATE_PAUSED and self.stopped is not None:
            return {"status": self.state, "stopped": self._stopped_dict()}
        return {
            "status": self.state,
            "exit_code": self.exit_code,
            "disconnect_reason": self.disconnect_reason,
        }

    async def set_breakpoint(self, file: str, line: int, condition: str | None = None) -> dict:
        self._require_active()
        resolved_file = str(validate_source_file(file, self.policy))
        clean_line = validate_line(line)
        if condition is not None:
            if not isinstance(condition, str) or "\x00" in condition:
                raise SecurityError("condition must be a string without null bytes")
            condition = condition.strip() or None

        existing = self.breakpoints.get(resolved_file, [])
        specs_by_line: dict[int, dict[str, Any]] = {}
        for bp in existing:
            spec: dict[str, Any] = {"line": bp["line"]}
            if bp.get("condition"):
                spec["condition"] = bp["condition"]
            specs_by_line[bp["line"]] = spec

        new_spec: dict[str, Any] = {"line": clean_line}
        if condition:
            new_spec["condition"] = condition
        specs_by_line[clean_line] = new_spec

        breakpoints_to_set = [specs_by_line[ln] for ln in sorted(specs_by_line)]
        return await self._sync_breakpoints(resolved_file, breakpoints_to_set)

    async def remove_breakpoint(self, file: str, line: int) -> dict:
        self._require_active()
        resolved_file = str(validate_source_file(file, self.policy))
        clean_line = validate_line(line)
        existing = self.breakpoints.get(resolved_file, [])
        remaining = [
            {
                "line": bp["line"],
                **({"condition": bp["condition"]} if bp.get("condition") else {}),
            }
            for bp in existing
            if bp["line"] != clean_line
        ]
        return await self._sync_breakpoints(resolved_file, remaining)

    async def clear_breakpoints(self, file: str | None = None) -> dict:
        self._require_active()
        if file is not None:
            resolved_file = str(validate_source_file(file, self.policy))
            await self._sync_breakpoints(resolved_file, [])
            return {"breakpoints": dict(self.breakpoints)}
        for resolved_file in list(self.breakpoints):
            await self._sync_breakpoints(resolved_file, [])
        return {"breakpoints": {}}

    async def list_breakpoints(self) -> dict:
        return {"breakpoints": dict(self.breakpoints)}

    async def cont(self) -> dict:
        return await self._issue_run_command("continue")

    async def step_over(self) -> dict:
        return await self._issue_run_command("next")

    async def step_in(self) -> dict:
        return await self._issue_run_command("stepIn")

    async def step_out(self) -> dict:
        return await self._issue_run_command("stepOut")

    async def pause(self, thread_id: int | None = None) -> dict:
        self._require_active()
        if thread_id is not None:
            tid = thread_id
        elif self.stopped is not None:
            tid = self.stopped.thread_id
        else:
            tid = await self._discover_thread_id()
        await self.client.request("pause", {"threadId": tid})  # type: ignore[union-attr]
        return {"status": "pause requested", "thread_id": tid}

    async def evaluate(
        self,
        expression: str,
        frame_id: int | None = None,
        context: str = "watch",
    ) -> dict:
        self._require_paused()
        clean_expr, clean_ctx = validate_evaluate_request(expression, context, self.policy)
        effective_frame_id = frame_id
        if effective_frame_id is None:
            # Resolve the top frame explicitly so adapters like lldb-dap don't reject
            # missing/null frameId values.
            stack = await self.stack_trace()
            frames = stack.get("stackFrames", [])
            if frames and isinstance(frames[0].get("id"), int):
                effective_frame_id = frames[0]["id"]
        arguments: dict[str, Any] = {"expression": clean_expr, "context": clean_ctx}
        if effective_frame_id is not None:
            arguments["frameId"] = effective_frame_id
        body = await self.client.request("evaluate", arguments)  # type: ignore[union-attr]
        return body or {}

    async def stack_trace(self, thread_id: int | None = None) -> dict:
        self._require_paused()
        tid = thread_id if thread_id is not None else self._stopped_thread_id()
        body = await self.client.request("stackTrace", {"threadId": tid})  # type: ignore[union-attr]
        return body or {"stackFrames": []}

    async def scopes(self, frame_id: int) -> dict:
        self._require_paused()
        body = await self.client.request("scopes", {"frameId": frame_id})  # type: ignore[union-attr]
        return body or {"scopes": []}

    async def variables(self, variables_reference: int) -> dict:
        self._require_paused()
        body = await self.client.request(  # type: ignore[union-attr]
            "variables", {"variablesReference": variables_reference}
        )
        return body or {"variables": []}

    async def threads(self) -> dict:
        self._require_active()
        body = await self.client.request("threads")  # type: ignore[union-attr]
        return body or {"threads": []}

    # ---------------------------------------------------------------- helpers

    async def _sync_breakpoints(
        self, resolved_file: str, breakpoints_to_set: list[dict[str, Any]]
    ) -> dict:
        body = await self.client.request(  # type: ignore[union-attr]
            "setBreakpoints",
            {
                "source": {"path": resolved_file},
                "breakpoints": breakpoints_to_set,
                "lines": [bp["line"] for bp in breakpoints_to_set],
            },
        )
        if not breakpoints_to_set:
            self.breakpoints.pop(resolved_file, None)
            return {"breakpoints": []}
        verified = (body or {}).get("breakpoints", [])
        merged: list[dict[str, Any]] = []
        for idx, spec in enumerate(breakpoints_to_set):
            v = verified[idx] if idx < len(verified) and isinstance(verified[idx], dict) else {}
            merged.append(
                {
                    "line": v.get("line", spec["line"]),
                    "requested_line": spec["line"],
                    "condition": spec.get("condition"),
                    "verified": bool(v.get("verified", False)),
                    "id": v.get("id"),
                    "message": v.get("message"),
                }
            )
        self.breakpoints[resolved_file] = merged
        return {"breakpoints": merged}

    def _stopped_dict(self) -> dict[str, Any] | None:
        if self.stopped is None:
            return None
        return {
            "thread_id": self.stopped.thread_id,
            "reason": self.stopped.reason,
            "description": self.stopped.description,
            "hit_breakpoint_ids": self.stopped.hit_breakpoint_ids,
        }

    def _stderr_tail(self) -> str:
        text = self.stderr_text.strip()
        if len(text) > 512:
            return text[-512:]
        return text

    @staticmethod
    def _consume_launch_task_result(task: asyncio.Task[Any]) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.debug("DAP launch/attach task ended with error: %s", exc)

    def _require_active(self) -> None:
        if self.client is None or self.client.closed or self.state == SESSION_STATE_TERMINATED:
            raise NoActiveSessionError("No active debug session. Call `debug_launch` first.")

    def _require_paused(self) -> None:
        self._require_active()
        if self.state != SESSION_STATE_PAUSED or self.stopped is None:
            raise SessionNotPausedError(
                "Operation requires the debugger to be paused. Set a breakpoint and "
                "call `debug_wait_for_stop`, or call `debug_pause`."
            )

    def _stopped_thread_id(self) -> int:
        if self.stopped is None:
            raise SessionNotPausedError("Cannot infer thread: debugger isn't paused.")
        return self.stopped.thread_id

    async def _discover_thread_id(self) -> int:
        try:
            body = await self.threads()
            threads = body.get("threads", [])
            if threads and isinstance(threads[0].get("id"), int):
                return threads[0]["id"]
        except Exception:  # noqa: BLE001
            logger.debug("Failed to discover thread id for pause; falling back to 1", exc_info=True)
        return 1

    async def _issue_run_command(self, dap_command: str) -> dict:
        self._require_paused()
        thread_id = self._stopped_thread_id()
        # Reset paused state proactively so callers can't misuse this between
        # a step request and the resulting stopped event.
        self._stopped_event.clear()
        prior_stopped = self.stopped
        self.state = SESSION_STATE_RUNNING
        self.stopped = None
        try:
            await self.client.request(dap_command, {"threadId": thread_id})  # type: ignore[union-attr]
        except Exception:
            if self.state != SESSION_STATE_TERMINATED:
                self.state = SESSION_STATE_PAUSED
                self.stopped = prior_stopped
            raise
        return {"status": "running"}

    # ---------------------------------------------------------------- events

    async def _on_disconnect(self, reason: str) -> None:
        if self.state == SESSION_STATE_TERMINATED:
            return
        self.disconnect_reason = reason
        self.state = SESSION_STATE_TERMINATED
        self.stopped = None
        self._initialized_event.set()
        self._terminated_event.set()

    async def _on_event(self, event: str, body: dict | None) -> None:
        body = body or {}
        if event == "initialized":
            self._initialized_event.set()
        elif event == "stopped":
            raw_tid = body.get("threadId", 1)
            is_int = isinstance(raw_tid, int) and not isinstance(raw_tid, bool)
            thread_id = raw_tid if is_int else 1
            self.stopped = StoppedInfo(
                thread_id=thread_id,
                reason=str(body.get("reason", "unknown")),
                description=body.get("description"),
                hit_breakpoint_ids=list(body.get("hitBreakpointIds", []) or []),
            )
            self.state = SESSION_STATE_PAUSED
            self._stopped_event.set()
        elif event == "continued":
            # Guard against racing with an already-received stopped event.
            if self.state == SESSION_STATE_PAUSED and not body.get("allThreadsContinued", True):
                return
            self.state = SESSION_STATE_RUNNING
            self.stopped = None
        elif event == "output":
            category = body.get("category", "console")
            text = str(body.get("output", ""))
            if category == "stderr":
                self._stderr_buffer.append(text)
            elif category in {"stdout", "console"}:
                self._stdout_buffer.append(text)
        elif event == "exited":
            exit_code = body.get("exitCode")
            if isinstance(exit_code, int) and not isinstance(exit_code, bool):
                self.exit_code = exit_code
        elif event == "terminated":
            self.state = SESSION_STATE_TERMINATED
            self.stopped = None
            self._terminated_event.set()


__all__ = [
    "DEFAULT_MAX_OUTPUT_BYTES",
    "DEFAULT_REQUEST_TIMEOUT",
    "DebugSession",
    "NoActiveSessionError",
    "SESSION_STATE_INITIALIZING",
    "SESSION_STATE_PAUSED",
    "SESSION_STATE_RUNNING",
    "SESSION_STATE_TERMINATED",
    "SessionNotPausedError",
    "StoppedInfo",
]
