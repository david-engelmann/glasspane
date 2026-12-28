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
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .adapters import (
    Adapter,
    AdapterSession,
    DebugpyAdapter,
    cancel_tasks,
    terminate_process_group,
)
from .dap_client import DAPClient, DAPTimeoutError
from .security import (
    DEFAULT_MAX_OUTPUT_BYTES,
    DEFAULT_REQUEST_TIMEOUT,
    MAX_SOURCE_SNIPPET_FILE_BYTES,
    BoundedOutputBuffer,
    LaunchPolicy,
    SecurityError,
    is_path_within_allowed_roots,
    validate_args,
    validate_attach_target,
    validate_breakpoint_specs,
    validate_condition,
    validate_env,
    validate_evaluate_request,
    validate_exception_filters,
    validate_launch_target,
    validate_line,
    validate_python_executable,
    validate_source_file,
    validate_timeout,
)

logger = logging.getLogger(__name__)


SESSION_STATE_INITIALIZING = "initializing"
SESSION_STATE_RUNNING = "running"
SESSION_STATE_PAUSED = "paused"
SESSION_STATE_TERMINATED = "terminated"

_HANDSHAKE_TIMEOUT = 15.0
_DISCONNECT_TIMEOUT = 5.0
_VALID_OUTPUT_STREAMS = ("stdout", "stderr", "both")


def _validate_bounded_int(value: int, field_name: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SecurityError(f"{field_name} must be an integer")
    if value < minimum or value > maximum:
        raise SecurityError(f"{field_name} must be between {minimum} and {maximum}")
    return value


def _tail_lines(text: str, n: int) -> tuple[str, int]:
    if not text:
        return "", 0
    lines = text.splitlines()
    return "\n".join(lines[-n:]), len(lines)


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
        allow_remote_attach: bool | None = None,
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
            allow_remote_attach=(
                base_policy.allow_remote_attach
                if allow_remote_attach is None
                else allow_remote_attach
            ),
        )
        self.client: DAPClient | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._drain_tasks: list[asyncio.Task[None]] = []
        self._proc_stdout_buffer: BoundedOutputBuffer | None = None
        self._proc_stderr_buffer: BoundedOutputBuffer | None = None
        self._launch_arguments: dict | None = None
        self._launch_task: asyncio.Task[Any] | None = None
        self._launch_error: BaseException | None = None
        self._cleanup_paths: list[Path] = []
        self._capabilities: dict[str, Any] = {}
        self._is_attach = False
        self._last_frame_locals: dict[tuple[str | None, str | None], dict[str, str]] = {}

        self.program: str | None = None
        self.module: str | None = None
        self.target_python: str | None = None
        self.cwd: str | None = None
        self.state: str = SESSION_STATE_INITIALIZING
        self.stopped: StoppedInfo | None = None
        self.disconnect_reason: str | None = None
        self.breakpoints: dict[str, list[dict]] = {}  # canonical path -> breakpoints
        self.exception_filters: list[str] = []
        self._stdout_buffer = BoundedOutputBuffer(max_bytes=self.policy.max_output_bytes)
        self._stderr_buffer = BoundedOutputBuffer(max_bytes=self.policy.max_output_bytes)
        self.exit_code: int | None = None

        self._initialized_event = asyncio.Event()
        self._launch_failed_event = asyncio.Event()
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
        program: str | None = None,
        args: list[str] | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        *,
        module: str | None = None,
        python_executable: str | None = None,
        stop_on_entry: bool = False,
        breakpoints: list[dict[str, Any]] | None = None,
        exception_filters: list[str] | None = None,
        wait_for_stop: bool = False,
        wait_timeout_seconds: float | None = None,
        include_snapshot: bool = False,
    ) -> dict:
        resolved_program, clean_module, resolved_cwd = validate_launch_target(
            program, module, cwd, self.policy
        )
        clean_args = validate_args(args)
        clean_env = validate_env(env)
        clean_python = (
            validate_python_executable(python_executable) if python_executable is not None else None
        )
        clean_breakpoints = validate_breakpoint_specs(breakpoints, self.policy)
        clean_exception_filters = (
            validate_exception_filters(exception_filters) if exception_filters is not None else None
        )
        if wait_timeout_seconds is not None:
            validate_timeout(wait_timeout_seconds, field_name="wait_timeout_seconds")

        self.program = str(resolved_program) if resolved_program is not None else None
        self.module = clean_module
        self.cwd = str(resolved_cwd)
        self._launch_error = None
        self._launch_failed_event.clear()

        launch_kwargs: dict[str, Any] = {
            "args": clean_args,
            "cwd": str(resolved_cwd),
            "env": clean_env,
            "stop_on_entry": stop_on_entry,
            "max_output_bytes": self.policy.max_output_bytes,
        }
        if clean_module is not None:
            launch_kwargs["module"] = clean_module
        if clean_python is not None:
            launch_kwargs["python_executable"] = clean_python

        self._is_attach = False
        adapter_session = await self.adapter.launch(
            str(resolved_program) if resolved_program is not None else None,
            **launch_kwargs,
        )
        return await self._run_handshake(
            adapter_session,
            clean_breakpoints=clean_breakpoints,
            clean_exception_filters=clean_exception_filters,
            wait_for_stop=wait_for_stop,
            wait_timeout_seconds=wait_timeout_seconds,
            include_snapshot=include_snapshot,
        )

    async def attach(
        self,
        *,
        host: str | None = None,
        port: int | None = None,
        pid: int | None = None,
        cwd: str | None = None,
        breakpoints: list[dict[str, Any]] | None = None,
        exception_filters: list[str] | None = None,
        wait_for_stop: bool = False,
        wait_timeout_seconds: float | None = None,
        include_snapshot: bool = False,
    ) -> dict:
        clean_host, clean_port, clean_pid = validate_attach_target(host, port, pid, self.policy)
        clean_breakpoints = validate_breakpoint_specs(breakpoints, self.policy)
        clean_exception_filters = (
            validate_exception_filters(exception_filters) if exception_filters is not None else None
        )
        if wait_timeout_seconds is not None:
            validate_timeout(wait_timeout_seconds, field_name="wait_timeout_seconds")

        self.program = None
        self.module = None
        self.cwd = cwd
        self._launch_error = None
        self._launch_failed_event.clear()
        self._is_attach = True

        adapter_session = await self.adapter.attach(
            host=clean_host,
            port=clean_port,
            pid=clean_pid,
            cwd=cwd,
            max_output_bytes=self.policy.max_output_bytes,
        )
        return await self._run_handshake(
            adapter_session,
            clean_breakpoints=clean_breakpoints,
            clean_exception_filters=clean_exception_filters,
            wait_for_stop=wait_for_stop,
            wait_timeout_seconds=wait_timeout_seconds,
            include_snapshot=include_snapshot,
        )

    async def _run_handshake(
        self,
        adapter_session: AdapterSession,
        *,
        clean_breakpoints: list[dict[str, Any]],
        clean_exception_filters: list[str] | None,
        wait_for_stop: bool,
        wait_timeout_seconds: float | None,
        include_snapshot: bool,
    ) -> dict:
        self._process = adapter_session.process
        self._drain_tasks = list(adapter_session.drain_tasks)
        self._cleanup_paths = list(adapter_session.cleanup_paths)
        self._proc_stdout_buffer = adapter_session.stdout_buffer
        self._proc_stderr_buffer = adapter_session.stderr_buffer
        self._launch_arguments = adapter_session.launch_arguments
        launch_python = adapter_session.launch_arguments.get("python")
        if isinstance(launch_python, str):
            self.target_python = launch_python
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
            self._capabilities = dict(capabilities) if isinstance(capabilities, dict) else {}

            # DAP handshake ordering (required by debugpy, lldb-dap, delve, and node):
            #   1. Send `launch`/`attach` without awaiting yet — debugpy/node hold
            #      the response until after `configurationDone`, while delve resolves
            #      it early before emitting `initialized`.
            #   2. Wait for `initialized` (or early launch *error* / disconnect).
            #   3. Register initial breakpoints & exception filters before
            #      `configurationDone` for zero-race startup.
            #   4. Send `configurationDone` so execution begins (or stops at entry).
            self._launch_task = asyncio.create_task(
                self.client.request(
                    request_kind,
                    self._launch_arguments,
                    timeout=None,
                ),
                name=f"dap-{request_kind}",
            )
            self._launch_task.add_done_callback(self._consume_launch_task_result)

            init_wait = asyncio.create_task(self._initialized_event.wait(), name="wait-init")
            fail_wait = asyncio.create_task(
                self._launch_failed_event.wait(), name="wait-launch-fail"
            )
            try:
                done, pending = await asyncio.wait(
                    {init_wait, fail_wait},
                    timeout=handshake_timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
            except BaseException:
                init_wait.cancel()
                fail_wait.cancel()
                await asyncio.gather(init_wait, fail_wait, return_exceptions=True)
                raise

            if self.state == SESSION_STATE_TERMINATED or self.client.closed:
                stderr_tail = self._stderr_tail()
                detail = self.disconnect_reason or "adapter exited during handshake"
                suffix = f" ({stderr_tail})" if stderr_tail else ""
                raise RuntimeError(f"DAP session failed during handshake: {detail}{suffix}")

            self._raise_if_launch_failed()

            if not done:
                stderr_tail = self._stderr_tail()
                suffix = f" ({stderr_tail})" if stderr_tail else ""
                raise RuntimeError(
                    f"DAP adapter did not emit `initialized` within "
                    f"{handshake_timeout:.1f}s — handshake failed{suffix}"
                )

            initial_bp_results: dict[str, list[dict[str, Any]]] = {}
            if clean_breakpoints:
                grouped: dict[str, dict[int, dict[str, Any]]] = {}
                for bp in clean_breakpoints:
                    by_line = grouped.setdefault(bp["file"], {})
                    spec: dict[str, Any] = {"line": bp["line"]}
                    if bp["condition"] is not None:
                        spec["condition"] = bp["condition"]
                    if bp["hit_condition"] is not None:
                        spec["hitCondition"] = bp["hit_condition"]
                    if bp.get("log_message") is not None:
                        spec["logMessage"] = bp["log_message"]
                    by_line[bp["line"]] = spec
                for resolved_file, by_line in grouped.items():
                    ordered = [by_line[ln] for ln in sorted(by_line)]
                    synced = await self._sync_breakpoints(resolved_file, ordered)
                    initial_bp_results[resolved_file] = synced["breakpoints"]

            if clean_exception_filters is not None:
                await self.set_exception_breakpoints(clean_exception_filters)

            await self.client.request("configurationDone", timeout=handshake_timeout)
            # Do not overwrite PAUSED/TERMINATED if stop_on_entry or fast exit fired early.
            if self.state == SESSION_STATE_INITIALIZING:
                self.state = SESSION_STATE_RUNNING
            result: dict[str, Any] = {
                "status": self.state,
                "adapter": adapter_session.adapter_id or self.adapter.adapter_id,
                "program": self.program,
                "cwd": self.cwd,
                "attached": self._is_attach,
                "adapter_capabilities": dict(self._capabilities),
            }
            if self.module is not None:
                result["module"] = self.module
            if self.target_python is not None:
                result["python"] = self.target_python
            if clean_breakpoints:
                result["breakpoints"] = initial_bp_results
            if clean_exception_filters is not None:
                result["exception_filters"] = list(self.exception_filters)
            if self.stopped is not None:
                result["stopped"] = self._stopped_dict()

            if wait_for_stop or include_snapshot:
                stop_info = await self.wait_for_stop(
                    timeout_seconds=wait_timeout_seconds,
                    include_snapshot=include_snapshot,
                )
                result["status"] = stop_info["status"]
                if "stopped" in stop_info:
                    result["stopped"] = stop_info["stopped"]
                if "exit_code" in stop_info:
                    result["exit_code"] = stop_info["exit_code"]
                if "disconnect_reason" in stop_info:
                    result["disconnect_reason"] = stop_info["disconnect_reason"]
                if "snapshot" in stop_info:
                    result["snapshot"] = stop_info["snapshot"]
            return result
        except BaseException:
            await self.close()
            raise

    async def terminate(self, *, terminate_debuggee: bool | None = None) -> dict:
        self._require_active()
        should_terminate = (
            (not self._is_attach) if terminate_debuggee is None else terminate_debuggee
        )
        client = self.client
        if client is not None and not client.closed:
            try:
                await client.request(
                    "disconnect",
                    {"terminateDebuggee": should_terminate},
                    timeout=min(self.policy.request_timeout, _DISCONNECT_TIMEOUT),
                )
            except Exception:  # noqa: BLE001
                logger.debug("disconnect request failed; closing transport", exc_info=True)
        await self.close()
        return {
            "status": "terminated" if should_terminate else "detached",
            "exit_code": self.exit_code,
        }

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

            for path in self._cleanup_paths:
                with contextlib.suppress(OSError):
                    path.unlink(missing_ok=True)
            self._cleanup_paths.clear()
            self._last_frame_locals.clear()

    # ---------------------------------------------------------------- tools

    async def wait_for_stop(
        self,
        timeout_seconds: float | None = None,
        *,
        include_snapshot: bool = False,
    ) -> dict:
        """Wait until the session pauses (breakpoint/step/entry) or terminates."""
        timeout = validate_timeout(
            self.policy.request_timeout if timeout_seconds is None else timeout_seconds
        )
        if self.state == SESSION_STATE_PAUSED and self.stopped is not None:
            result: dict[str, Any] = {"status": self.state, "stopped": self._stopped_dict()}
            if include_snapshot:
                result["snapshot"] = await self.inspect()
            return result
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
            result = {"status": self.state, "stopped": self._stopped_dict()}
            if include_snapshot:
                result["snapshot"] = await self.inspect()
            return result
        return {
            "status": self.state,
            "exit_code": self.exit_code,
            "disconnect_reason": self.disconnect_reason,
        }

    async def set_breakpoint(
        self,
        file: str,
        line: int,
        condition: str | None = None,
        hit_condition: str | None = None,
        log_message: str | None = None,
    ) -> dict:
        self._require_active()
        resolved_file = str(validate_source_file(file, self.policy))
        clean_line = validate_line(line)
        clean_condition = validate_condition(condition, "condition")
        clean_hit_condition = validate_condition(hit_condition, "hit_condition")
        clean_log_message = validate_condition(log_message, "log_message")

        existing = self.breakpoints.get(resolved_file, [])
        specs_by_line: dict[int, dict[str, Any]] = {}
        for bp in existing:
            spec: dict[str, Any] = {"line": bp["line"]}
            if bp.get("condition"):
                spec["condition"] = bp["condition"]
            if bp.get("hit_condition"):
                spec["hitCondition"] = bp["hit_condition"]
            if bp.get("log_message"):
                spec["logMessage"] = bp["log_message"]
            specs_by_line[bp["line"]] = spec

        new_spec: dict[str, Any] = {"line": clean_line}
        if clean_condition:
            new_spec["condition"] = clean_condition
        if clean_hit_condition:
            new_spec["hitCondition"] = clean_hit_condition
        if clean_log_message:
            new_spec["logMessage"] = clean_log_message
        specs_by_line[clean_line] = new_spec

        breakpoints_to_set = [specs_by_line[ln] for ln in sorted(specs_by_line)]
        return await self._sync_breakpoints(resolved_file, breakpoints_to_set)

    async def remove_breakpoint(self, file: str, line: int) -> dict:
        self._require_active()
        resolved_file = str(validate_source_file(file, self.policy))
        clean_line = validate_line(line)
        existing = self.breakpoints.get(resolved_file, [])
        remaining: list[dict[str, Any]] = []
        for bp in existing:
            if bp["line"] == clean_line:
                continue
            spec: dict[str, Any] = {"line": bp["line"]}
            if bp.get("condition"):
                spec["condition"] = bp["condition"]
            if bp.get("hit_condition"):
                spec["hitCondition"] = bp["hit_condition"]
            if bp.get("log_message"):
                spec["logMessage"] = bp["log_message"]
            remaining.append(spec)
        return await self._sync_breakpoints(resolved_file, remaining)

    async def set_exception_breakpoints(self, filters: list[str]) -> dict:
        self._require_active()
        clean_filters = validate_exception_filters(filters)
        body = await self.client.request(  # type: ignore[union-attr]
            "setExceptionBreakpoints",
            {"filters": clean_filters},
        )
        self.exception_filters = list(clean_filters)
        return {
            "filters": list(clean_filters),
            "breakpoints": (body or {}).get("breakpoints", []),
        }

    async def exception_info(self, thread_id: int | None = None) -> dict:
        self._require_paused()
        tid = thread_id if thread_id is not None else self._stopped_thread_id()
        body = await self.client.request(  # type: ignore[union-attr]
            "exceptionInfo",
            {"threadId": tid},
        )
        return body or {}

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

    async def cont(
        self,
        *,
        wait: bool = False,
        timeout_seconds: float | None = None,
        include_snapshot: bool = False,
    ) -> dict:
        res = await self._issue_run_command("continue")
        if wait or include_snapshot:
            return await self.wait_for_stop(
                timeout_seconds=timeout_seconds,
                include_snapshot=include_snapshot,
            )
        return res

    async def step_over(
        self,
        *,
        wait: bool = False,
        timeout_seconds: float | None = None,
        include_snapshot: bool = False,
    ) -> dict:
        res = await self._issue_run_command("next")
        if wait or include_snapshot:
            return await self.wait_for_stop(
                timeout_seconds=timeout_seconds,
                include_snapshot=include_snapshot,
            )
        return res

    async def step_in(
        self,
        *,
        wait: bool = False,
        timeout_seconds: float | None = None,
        include_snapshot: bool = False,
    ) -> dict:
        res = await self._issue_run_command("stepIn")
        if wait or include_snapshot:
            return await self.wait_for_stop(
                timeout_seconds=timeout_seconds,
                include_snapshot=include_snapshot,
            )
        return res

    async def step_out(
        self,
        *,
        wait: bool = False,
        timeout_seconds: float | None = None,
        include_snapshot: bool = False,
    ) -> dict:
        res = await self._issue_run_command("stepOut")
        if wait or include_snapshot:
            return await self.wait_for_stop(
                timeout_seconds=timeout_seconds,
                include_snapshot=include_snapshot,
            )
        return res

    async def get_output(self, stream: str = "both", tail_lines: int = 100) -> dict:
        if stream not in _VALID_OUTPUT_STREAMS:
            allowed = ", ".join(_VALID_OUTPUT_STREAMS)
            raise SecurityError(f"stream must be one of: {allowed}")
        clean_tail = _validate_bounded_int(tail_lines, "tail_lines", minimum=1, maximum=10_000)

        stdout_tail, stdout_total = _tail_lines(self.stdout_text, clean_tail)
        stderr_tail, stderr_total = _tail_lines(self.stderr_text, clean_tail)
        result: dict[str, Any] = {
            "stream": stream,
            "stdout_truncated": self.stdout_truncated,
            "stderr_truncated": self.stderr_truncated,
            "stdout_total_lines": stdout_total,
            "stderr_total_lines": stderr_total,
        }
        if stream in {"stdout", "both"}:
            result["stdout"] = stdout_tail
        if stream in {"stderr", "both"}:
            result["stderr"] = stderr_tail
        return result

    async def inspect(
        self,
        frame_index: int = 0,
        context_lines: int = 5,
        max_locals: int = 40,
        include_subtle_frames: bool = False,
        include_output_tail: int = 20,
    ) -> dict:
        """Capture a side-effect-free inspection snapshot at the paused location."""
        self._require_paused()
        clean_frame_index = _validate_bounded_int(
            frame_index, "frame_index", minimum=0, maximum=1000
        )
        clean_context = _validate_bounded_int(context_lines, "context_lines", minimum=0, maximum=50)
        clean_max_locals = _validate_bounded_int(max_locals, "max_locals", minimum=0, maximum=200)
        clean_output_tail = _validate_bounded_int(
            include_output_tail, "include_output_tail", minimum=0, maximum=500
        )

        stack = await self.stack_trace()
        raw_frames = stack.get("stackFrames", []) or []
        if include_subtle_frames:
            display_frames = list(raw_frames)
        else:
            filtered = [f for f in raw_frames if f.get("presentationHint") != "subtle"]
            display_frames = filtered if filtered else list(raw_frames)

        if not display_frames:
            raise RuntimeError("No stack frames available at paused location")
        if clean_frame_index >= len(display_frames):
            raise ValueError(
                f"frame_index {clean_frame_index} out of range (0..{len(display_frames) - 1})"
            )

        selected = display_frames[clean_frame_index]
        selected_source = selected.get("source") or {}
        selected_file = selected_source.get("path")
        selected_line = selected.get("line")
        selected_frame_id = selected.get("id")

        compact_frames = [
            {
                "index": idx,
                "id": frame.get("id"),
                "name": frame.get("name"),
                "file": (frame.get("source") or {}).get("path"),
                "line": frame.get("line"),
                "subtle": frame.get("presentationHint") == "subtle",
            }
            for idx, frame in enumerate(display_frames[:15])
        ]

        source_snippet, source_lines, source_note = self._read_source_snippet(
            selected_file, selected_line, clean_context
        )

        locals_list: list[dict[str, Any]] = []
        locals_truncated = False
        if clean_max_locals > 0 and isinstance(selected_frame_id, int):
            scopes_body = await self.scopes(selected_frame_id)
            scope_entries = scopes_body.get("scopes", []) or []
            # In V8 (Node.js/TypeScript), `const`/`let` bindings live in `Block`
            # scopes while parameters live in `Local`. Merge non-expensive local
            # and block scopes so agents see all active variables in one pass.
            selected_scopes = [
                s
                for s in scope_entries
                if isinstance(s.get("name"), str)
                and s["name"].strip().lower() in {"locals", "local", "block"}
                and not s.get("expensive")
                and isinstance(s.get("variablesReference"), int)
                and s["variablesReference"] > 0
            ]
            if not selected_scopes:
                fallback = next(
                    (
                        s
                        for s in scope_entries
                        if not s.get("expensive")
                        and isinstance(s.get("variablesReference"), int)
                        and s["variablesReference"] > 0
                    ),
                    None,
                )
                if fallback is not None:
                    selected_scopes = [fallback]

            seen_names: set[str] = set()
            for scope_entry in selected_scopes:
                vars_body = await self.variables(scope_entry["variablesReference"])
                raw_vars = vars_body.get("variables", []) or []
                for var in raw_vars:
                    name = var.get("name")
                    if isinstance(name, str):
                        if name in seen_names:
                            continue
                        seen_names.add(name)
                    if len(locals_list) >= clean_max_locals:
                        locals_truncated = True
                        break
                    locals_list.append(
                        {
                            "name": name,
                            "value": var.get("value"),
                            "type": var.get("type"),
                            "variables_reference": var.get("variablesReference", 0),
                        }
                    )
                if locals_truncated:
                    break

        frame_key = (selected_file, selected.get("name"))
        current_local_map = {
            str(entry["name"]): str(entry["value"])
            for entry in locals_list
            if entry.get("name") is not None
        }
        prev_local_map = self._last_frame_locals.get(frame_key)
        changed_locals: dict[str, dict[str, str]] = {}
        added_locals: dict[str, str] = {}
        if prev_local_map is not None:
            for name, val in current_local_map.items():
                if name not in prev_local_map:
                    added_locals[name] = val
                elif prev_local_map[name] != val:
                    changed_locals[name] = {"before": prev_local_map[name], "after": val}
        self._last_frame_locals[frame_key] = current_local_map

        snapshot: dict[str, Any] = {
            "stopped": self._stopped_dict(),
            "location": {
                "frame_id": selected_frame_id,
                "function": selected.get("name"),
                "file": selected_file,
                "line": selected_line,
                "column": selected.get("column"),
            },
            "source_snippet": source_snippet,
            "source_lines": source_lines,
            "frames": compact_frames,
            "total_frames": len(raw_frames),
            "locals": locals_list,
            "locals_truncated": locals_truncated,
            "changed_locals": changed_locals,
            "added_locals": added_locals,
        }
        if source_note is not None:
            snapshot["source_note"] = source_note

        if (
            self.stopped is not None
            and self.stopped.reason == "exception"
            and self._capabilities.get("supportsExceptionInfoRequest")
        ):
            with contextlib.suppress(Exception):
                snapshot["exception"] = await self.exception_info()

        if clean_output_tail > 0:
            stdout_tail, _ = _tail_lines(self.stdout_text, clean_output_tail)
            stderr_tail, _ = _tail_lines(self.stderr_text, clean_output_tail)
            snapshot["stdout_tail"] = stdout_tail
            snapshot["stderr_tail"] = stderr_tail
            snapshot["stdout_truncated"] = self.stdout_truncated
            snapshot["stderr_truncated"] = self.stderr_truncated

        return snapshot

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
                    "hit_condition": spec.get("hitCondition"),
                    "log_message": spec.get("logMessage"),
                    "verified": bool(v.get("verified", False)),
                    "id": v.get("id"),
                    "message": v.get("message"),
                }
            )
        self.breakpoints[resolved_file] = merged
        return {"breakpoints": merged}

    def _read_source_snippet(
        self,
        file_path: str | None,
        line: int | None,
        context_lines: int,
    ) -> tuple[str | None, list[dict[str, Any]] | None, str | None]:
        if not file_path or not isinstance(line, int) or line < 1:
            return None, None, "no source location available"
        try:
            resolved = Path(file_path).resolve(strict=True)
        except OSError:
            return None, None, "source file not readable"
        if not is_path_within_allowed_roots(resolved, self.policy):
            return None, None, "source file is outside allowed roots"
        try:
            st = os.stat(resolved)
        except OSError:
            return None, None, "source file not readable"
        if not stat.S_ISREG(st.st_mode):
            return None, None, "source path is not a regular file"
        if st.st_size > MAX_SOURCE_SNIPPET_FILE_BYTES:
            return None, None, "source file exceeds snippet size limit"
        try:
            all_lines = resolved.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return None, None, "source file not readable"

        start = max(1, line - context_lines)
        end = min(len(all_lines), line + context_lines)
        if start > end:
            return None, None, "line outside source file bounds"

        width = len(str(end))
        snippet_lines: list[str] = []
        structured: list[dict[str, Any]] = []
        for lineno in range(start, end + 1):
            text = all_lines[lineno - 1]
            is_current = lineno == line
            marker = "→" if is_current else " "
            snippet_lines.append(f"{marker} {lineno:>{width}} | {text}")
            structured.append({"line": lineno, "text": text, "current": is_current})
        return "\n".join(snippet_lines), structured, None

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

    def _raise_if_launch_failed(self) -> None:
        if self._launch_error is not None:
            stderr_tail = self._stderr_tail()
            suffix = f" ({stderr_tail})" if stderr_tail else ""
            raise RuntimeError(
                f"DAP launch failed: {self._launch_error}{suffix}"
            ) from self._launch_error

    def _consume_launch_task_result(self, task: asyncio.Task[Any]) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            self._launch_error = exc
            self._launch_failed_event.set()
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
