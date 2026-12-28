"""Unit tests for `DebugSession` exercising the real `start()` handshake."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from glasspane.adapters import Adapter, AdapterSession
from glasspane.dap_client import DAPTimeoutError
from glasspane.security import LaunchPolicy, SecurityError
from glasspane.session import (
    SESSION_STATE_PAUSED,
    SESSION_STATE_RUNNING,
    SESSION_STATE_TERMINATED,
    DebugSession,
    NoActiveSessionError,
    SessionNotPausedError,
)


def _frame(message: dict[str, Any]) -> bytes:
    body = json.dumps(message).encode("utf-8")
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


class _MockDAPTransport(asyncio.Transport):
    """In-memory bidirectional DAP endpoint wired to a `StreamReader`."""

    def __init__(
        self,
        incoming_reader: asyncio.StreamReader,
        handler: Callable[[dict[str, Any], _MockDAPTransport], None],
    ) -> None:
        super().__init__()
        self._incoming = incoming_reader
        self._handler = handler
        self._buf = bytearray()
        self._closed = False
        self._protocol: asyncio.BaseProtocol | None = None
        self.received: list[dict[str, Any]] = []

    def send(self, message: dict[str, Any]) -> None:
        if not self._closed:
            self._incoming.feed_data(_frame(message))

    def send_eof(self) -> None:
        if not self._closed:
            self._incoming.feed_eof()

    def set_protocol(self, protocol: asyncio.BaseProtocol) -> None:  # type: ignore[override]
        self._protocol = protocol

    def get_protocol(self) -> asyncio.BaseProtocol:  # type: ignore[override]
        assert self._protocol is not None
        return self._protocol

    def write(self, data: bytes) -> None:  # type: ignore[override]
        self._buf.extend(data)
        while True:
            sep = self._buf.find(b"\r\n\r\n")
            if sep == -1:
                return
            header = self._buf[:sep].decode("ascii")
            length = int(header.split(":", 1)[1].strip())
            end = sep + 4 + length
            if len(self._buf) < end:
                return
            body = bytes(self._buf[sep + 4 : end])
            del self._buf[:end]
            message = json.loads(body)
            self.received.append(message)
            self._handler(message, self)

    def close(self) -> None:  # type: ignore[override]
        if self._closed:
            return
        self._closed = True
        if self._protocol is not None:
            self._protocol.connection_lost(None)

    def is_closing(self) -> bool:  # type: ignore[override]
        return self._closed

    def get_extra_info(self, name: str, default=None):  # type: ignore[override]
        return default

    def get_write_buffer_size(self) -> int:  # type: ignore[override]
        return 0

    def get_write_buffer_limits(self):  # type: ignore[override]
        return (0, 0)

    def set_write_buffer_limits(self, high=None, low=None) -> None:  # type: ignore[override]
        pass


class _InMemoryAdapter(Adapter):
    adapter_id = "mock-dap"
    display_name = "Mock DAP"

    def __init__(self, handler: Callable[[dict[str, Any], _MockDAPTransport], None]) -> None:
        self._handler = handler
        self.transport: _MockDAPTransport | None = None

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
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader()
        protocol = asyncio.StreamReaderProtocol(reader)
        transport = _MockDAPTransport(reader, self._handler)
        transport.set_protocol(protocol)
        protocol.connection_made(transport)
        writer = asyncio.StreamWriter(transport, protocol, reader, loop)
        self.transport = transport
        return AdapterSession(
            process=None,  # type: ignore[arg-type]
            reader=reader,
            writer=writer,
            launch_arguments={
                "request": "launch",
                "program": program,
                "args": list(args or []),
                "cwd": cwd,
                "stopOnEntry": stop_on_entry,
            },
            adapter_id=self.adapter_id,
        )


def _standard_handler(
    responses: dict[str, dict[str, Any]] | None = None,
) -> Callable[[dict[str, Any], _MockDAPTransport], None]:
    extra = responses or {}
    held_launch_seq: list[int] = []

    def handle(msg: dict[str, Any], transport: _MockDAPTransport) -> None:
        cmd = msg.get("command")
        seq = msg["seq"]
        if cmd == "initialize":
            transport.send(
                {
                    "type": "response",
                    "request_seq": seq,
                    "command": cmd,
                    "success": True,
                    "body": {"supportsConfigurationDoneRequest": True},
                }
            )
        elif cmd == "launch":
            held_launch_seq.append(seq)
            transport.send({"type": "event", "event": "initialized"})
        elif cmd == "configurationDone":
            transport.send(
                {"type": "response", "request_seq": seq, "command": cmd, "success": True}
            )
            for lseq in held_launch_seq:
                transport.send(
                    {
                        "type": "response",
                        "request_seq": lseq,
                        "command": "launch",
                        "success": True,
                    }
                )
            held_launch_seq.clear()
        elif cmd == "setBreakpoints":
            bps = msg.get("arguments", {}).get("breakpoints", [])
            transport.send(
                {
                    "type": "response",
                    "request_seq": seq,
                    "command": cmd,
                    "success": True,
                    "body": {
                        "breakpoints": [
                            {"verified": True, "id": idx + 1, "line": bp["line"]}
                            for idx, bp in enumerate(bps)
                        ]
                    },
                }
            )
        elif cmd in extra:
            transport.send(
                {
                    "type": "response",
                    "request_seq": seq,
                    "command": cmd,
                    "success": True,
                    "body": extra[cmd],
                }
            )
        else:
            transport.send(
                {"type": "response", "request_seq": seq, "command": cmd, "success": True}
            )

    return handle


def _make_target(tmp_path: Path) -> Path:
    script = tmp_path / "prog.py"
    script.write_text("x = 1\n", encoding="utf-8")
    return script


async def test_real_start_handshake_uses_adapter_id_and_correct_order(tmp_path: Path):
    adapter = _InMemoryAdapter(_standard_handler())
    session = DebugSession(adapter=adapter)
    started = await session.start(str(_make_target(tmp_path)))

    assert adapter.transport is not None
    commands = [m["command"] for m in adapter.transport.received]
    assert commands == ["initialize", "launch", "configurationDone"]
    assert adapter.transport.received[0]["arguments"]["adapterID"] == "mock-dap"
    assert started["status"] == SESSION_STATE_RUNNING
    assert started["adapter"] == "mock-dap"
    await session.close()


async def test_handshake_crash_fails_cleanly_without_hanging(tmp_path: Path):
    def crashing_handler(msg: dict[str, Any], transport: _MockDAPTransport) -> None:
        if msg["command"] == "initialize":
            transport.send(
                {
                    "type": "response",
                    "request_seq": msg["seq"],
                    "command": "initialize",
                    "success": True,
                }
            )
        elif msg["command"] == "launch":
            transport.send_eof()

    adapter = _InMemoryAdapter(crashing_handler)
    session = DebugSession(adapter=adapter, request_timeout=1.0)
    with pytest.raises(RuntimeError, match="handshake"):
        await session.start(str(_make_target(tmp_path)))
    assert session.state == SESSION_STATE_TERMINATED


async def test_set_breakpoint_updates_in_place_and_removes(tmp_path: Path):
    script = _make_target(tmp_path)
    adapter = _InMemoryAdapter(_standard_handler())
    session = DebugSession(adapter=adapter)
    await session.start(str(script))

    await session.set_breakpoint(str(script), 10)
    await session.set_breakpoint(str(script), 10, condition="x > 0")
    await session.set_breakpoint(str(script), 20)

    resolved = str(script.resolve())
    assert len(session.breakpoints[resolved]) == 2
    assert session.breakpoints[resolved][0]["line"] == 10
    assert session.breakpoints[resolved][0]["condition"] == "x > 0"

    await session.remove_breakpoint(str(script), 10)
    assert [bp["line"] for bp in session.breakpoints[resolved]] == [20]

    await session.clear_breakpoints()
    assert session.breakpoints == {}
    await session.close()


async def test_evaluate_defaults_to_watch_and_blocks_repl_unless_opted_in(tmp_path: Path):
    adapter = _InMemoryAdapter(
        _standard_handler(
            {
                "stackTrace": {"stackFrames": [{"id": 7, "name": "f", "line": 3}]},
                "evaluate": {"result": "42", "type": "int", "variablesReference": 0},
            }
        )
    )
    session = DebugSession(adapter=adapter)
    await session.start(str(_make_target(tmp_path)))
    assert adapter.transport is not None

    with pytest.raises(SessionNotPausedError):
        await session.evaluate("x")

    adapter.transport.send(
        {"type": "event", "event": "stopped", "body": {"threadId": 3, "reason": "breakpoint"}}
    )
    stopped = await session.wait_for_stop(timeout_seconds=1.0)
    assert stopped["status"] == SESSION_STATE_PAUSED
    assert stopped["stopped"]["thread_id"] == 3

    body = await session.evaluate("x + 1")
    assert body["result"] == "42"
    eval_msg = [m for m in adapter.transport.received if m["command"] == "evaluate"][-1]
    assert eval_msg["arguments"] == {"expression": "x + 1", "context": "watch", "frameId": 7}

    with pytest.raises(SecurityError, match="--allow-repl"):
        await session.evaluate("x = 2", context="repl")

    await session.close()


async def test_evaluate_allows_repl_when_policy_enabled(tmp_path: Path):
    adapter = _InMemoryAdapter(
        _standard_handler(
            {
                "stackTrace": {"stackFrames": [{"id": 4, "name": "f", "line": 1}]},
                "evaluate": {"result": "", "variablesReference": 0},
            }
        )
    )
    policy = LaunchPolicy(allow_repl_evaluate=True)
    session = DebugSession(adapter=adapter, policy=policy)
    await session.start(str(_make_target(tmp_path)))
    assert adapter.transport is not None

    adapter.transport.send(
        {"type": "event", "event": "stopped", "body": {"threadId": 1, "reason": "step"}}
    )
    await session.wait_for_stop(timeout_seconds=1.0)
    await session.evaluate("x = 2", context="repl")
    eval_msg = [m for m in adapter.transport.received if m["command"] == "evaluate"][-1]
    assert eval_msg["arguments"]["context"] == "repl"
    await session.close()


async def test_pause_discovers_thread_id_instead_of_guessing_one(tmp_path: Path):
    adapter = _InMemoryAdapter(
        _standard_handler({"threads": {"threads": [{"id": 42, "name": "main"}]}})
    )
    session = DebugSession(adapter=adapter)
    await session.start(str(_make_target(tmp_path)))
    res = await session.pause()
    assert res["thread_id"] == 42
    assert adapter.transport is not None
    pause_msg = [m for m in adapter.transport.received if m["command"] == "pause"][-1]
    assert pause_msg["arguments"]["threadId"] == 42
    await session.close()


async def test_disconnect_mid_session_wakes_wait_for_stop(tmp_path: Path):
    adapter = _InMemoryAdapter(_standard_handler())
    session = DebugSession(adapter=adapter)
    await session.start(str(_make_target(tmp_path)))
    assert adapter.transport is not None

    async def drop_soon() -> None:
        await asyncio.sleep(0.02)
        assert adapter.transport is not None
        adapter.transport.send_eof()

    asyncio.create_task(drop_soon())
    result = await session.wait_for_stop(timeout_seconds=2.0)
    assert result["status"] == SESSION_STATE_TERMINATED
    assert result["disconnect_reason"] == "DAP transport closed"

    with pytest.raises(NoActiveSessionError):
        await session.set_breakpoint(str(_make_target(tmp_path)), 1)


async def test_wait_for_stop_timeout_does_not_wedge_session(tmp_path: Path):
    adapter = _InMemoryAdapter(_standard_handler())
    session = DebugSession(adapter=adapter)
    await session.start(str(_make_target(tmp_path)))
    with pytest.raises(DAPTimeoutError, match="did not pause"):
        await session.wait_for_stop(timeout_seconds=0.1)
    assert session.state == SESSION_STATE_RUNNING
    await session.terminate()


async def test_output_buffers_are_bounded_and_segregated(tmp_path: Path):
    adapter = _InMemoryAdapter(_standard_handler())
    session = DebugSession(adapter=adapter, max_output_bytes=1024)
    await session.start(str(_make_target(tmp_path)))
    assert adapter.transport is not None

    adapter.transport.send(
        {"type": "event", "event": "output", "body": {"category": "stdout", "output": "a" * 2000}}
    )
    adapter.transport.send(
        {"type": "event", "event": "output", "body": {"category": "stderr", "output": "boom\n"}}
    )
    await asyncio.sleep(0.02)

    assert len(session.stdout_text) == 1024
    assert session.stdout_truncated is True
    assert session.stderr_text == "boom\n"
    assert session.stderr_truncated is False
    await session.close()


async def test_continue_resets_stopped_state_and_restores_on_failure(tmp_path: Path):
    def failing_continue(msg: dict[str, Any], transport: _MockDAPTransport) -> None:
        if msg["command"] == "continue":
            transport.send(
                {
                    "type": "response",
                    "request_seq": msg["seq"],
                    "command": "continue",
                    "success": False,
                    "message": "not stopped",
                }
            )
            return
        _standard_handler()(msg, transport)

    adapter = _InMemoryAdapter(failing_continue)
    session = DebugSession(adapter=adapter)
    await session.start(str(_make_target(tmp_path)))
    assert adapter.transport is not None

    adapter.transport.send(
        {"type": "event", "event": "stopped", "body": {"threadId": 1, "reason": "breakpoint"}}
    )
    await session.wait_for_stop(timeout_seconds=1.0)
    with pytest.raises(RuntimeError, match="not stopped"):
        await session.cont()
    assert session.state == SESSION_STATE_PAUSED
    await session.close()


async def test_compound_start_sets_breakpoints_and_exceptions_before_config_done(
    tmp_path: Path,
):
    script = _make_target(tmp_path)
    commands: list[str] = []
    base = _standard_handler(
        {
            "stackTrace": {
                "stackFrames": [
                    {
                        "id": 10,
                        "name": "main",
                        "line": 1,
                        "column": 1,
                        "source": {"path": str(script)},
                    }
                ]
            },
            "scopes": {"scopes": [{"name": "Locals", "variablesReference": 7}]},
            "variables": {
                "variables": [{"name": "x", "value": "1", "type": "int", "variablesReference": 0}]
            },
        }
    )

    def handler(msg: dict[str, Any], transport: _MockDAPTransport) -> None:
        cmd = msg["command"]
        commands.append(cmd)
        base(msg, transport)
        if cmd == "configurationDone":
            transport.send(
                {
                    "type": "event",
                    "event": "stopped",
                    "body": {"threadId": 1, "reason": "breakpoint"},
                }
            )

    adapter = _InMemoryAdapter(handler)
    session = DebugSession(adapter=adapter)
    res = await session.start(
        str(script),
        breakpoints=[{"file": str(script), "line": 1, "hit_condition": "2"}],
        exception_filters=["uncaught"],
        wait_for_stop=True,
        include_snapshot=True,
    )
    assert res["status"] == SESSION_STATE_PAUSED
    assert commands.index("setBreakpoints") < commands.index("configurationDone")
    assert commands.index("setExceptionBreakpoints") < commands.index("configurationDone")
    assert res["exception_filters"] == ["uncaught"]
    assert res["snapshot"]["locals"][0]["name"] == "x"
    assert res["snapshot"]["source_snippet"] is not None
    assert "→" in res["snapshot"]["source_snippet"]
    await session.close()


async def test_launch_error_fails_immediately_without_handshake_hang(tmp_path: Path):
    def fail_launch(msg: dict[str, Any], transport: _MockDAPTransport) -> None:
        if msg["command"] == "launch":
            transport.send(
                {
                    "type": "response",
                    "request_seq": msg["seq"],
                    "command": "launch",
                    "success": False,
                    "message": "build failed",
                }
            )
            return
        _standard_handler()(msg, transport)

    adapter = _InMemoryAdapter(fail_launch)
    session = DebugSession(adapter=adapter, request_timeout=10.0)
    with pytest.raises(RuntimeError, match="build failed"):
        await asyncio.wait_for(session.start(str(_make_target(tmp_path))), timeout=2.0)
    assert session.state == SESSION_STATE_TERMINATED


async def test_hit_condition_preserved_and_inspect_enforces_allowed_roots(tmp_path: Path):
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    prog = allowed / "app.py"
    prog.write_text("x = 1\ny = 2\n", encoding="utf-8")
    secret = outside / "secret.py"
    secret.write_text("SECRET_TOKEN = 'hunter2'\n", encoding="utf-8")

    recorded_bps: list[list[dict[str, Any]]] = []
    base = _standard_handler(
        {
            "stackTrace": {
                "stackFrames": [
                    {
                        "id": 1,
                        "name": "secret_fn",
                        "line": 1,
                        "source": {"path": str(secret)},
                    },
                    {
                        "id": 2,
                        "name": "stdlib_frame",
                        "line": 10,
                        "presentationHint": "subtle",
                        "source": {"path": str(secret)},
                    },
                ]
            },
            "scopes": {"scopes": [{"name": "Locals", "variablesReference": 3}]},
            "variables": {"variables": []},
        }
    )

    def handler(msg: dict[str, Any], transport: _MockDAPTransport) -> None:
        if msg["command"] == "setBreakpoints":
            recorded_bps.append(msg["arguments"]["breakpoints"])
        base(msg, transport)

    adapter = _InMemoryAdapter(handler)
    session = DebugSession(adapter=adapter, policy=LaunchPolicy(allowed_roots=(allowed,)))
    await session.start(str(prog))
    assert adapter.transport is not None

    await session.set_breakpoint(str(prog), 1, condition="x == 1", hit_condition="3")
    await session.set_breakpoint(str(prog), 2)
    assert recorded_bps[-1][0]["hitCondition"] == "3"
    assert recorded_bps[-1][0]["condition"] == "x == 1"
    await session.remove_breakpoint(str(prog), 2)
    assert recorded_bps[-1] == [{"line": 1, "condition": "x == 1", "hitCondition": "3"}]

    adapter.transport.send(
        {"type": "event", "event": "stopped", "body": {"threadId": 1, "reason": "breakpoint"}}
    )
    await session.wait_for_stop(timeout_seconds=1.0)
    snap = await session.inspect(include_subtle_frames=False)
    assert snap["source_snippet"] is None
    assert "outside allowed roots" in snap["source_note"]
    assert "hunter2" not in json.dumps(snap)
    assert len(snap["frames"]) == 1  # subtle frame filtered out

    # Step over with wait + snapshot in one call
    async def send_stop_after_next() -> None:
        await asyncio.sleep(0.02)
        assert adapter.transport is not None
        adapter.transport.send(
            {"type": "event", "event": "stopped", "body": {"threadId": 1, "reason": "step"}}
        )

    asyncio.create_task(send_stop_after_next())
    stepped = await session.step_over(wait=True, include_snapshot=True)
    assert stepped["status"] == SESSION_STATE_PAUSED
    assert "snapshot" in stepped

    # Output remains readable after termination
    adapter.transport.send(
        {
            "type": "event",
            "event": "output",
            "body": {"category": "stdout", "output": "l1\nl2\nl3\n"},
        }
    )
    await asyncio.sleep(0.02)
    await session.close()
    out = await session.get_output(stream="stdout", tail_lines=2)
    assert out["stdout"] == "l2\nl3"
    assert out["stdout_total_lines"] == 3


async def test_close_cleans_up_adapter_temp_files(tmp_path: Path):
    temp_bin = tmp_path / "dlv_temp_bin"
    temp_bin.write_bytes(b"binary")

    class _CleanupAdapter(_InMemoryAdapter):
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
            sess = await super().launch(
                program,
                args=args,
                cwd=cwd,
                env=env,
                module=module,
                python_executable=python_executable,
                stop_on_entry=stop_on_entry,
                max_output_bytes=max_output_bytes,
            )
            sess.cleanup_paths.append(temp_bin)
            return sess

    adapter = _CleanupAdapter(_standard_handler())
    session = DebugSession(adapter=adapter)
    await session.start(str(_make_target(tmp_path)))
    assert temp_bin.exists()
    await session.close()
    assert not temp_bin.exists()


async def test_logpoint_preserved_changed_locals_and_attach_detach(tmp_path: Path):
    script = _make_target(tmp_path)
    recorded_bps: list[list[dict[str, Any]]] = []
    disconnect_args: list[dict[str, Any]] = []
    var_step = {"count": 0}

    class _AttachableInMemoryAdapter(_InMemoryAdapter):
        async def attach(
            self,
            *,
            host: str | None = None,
            port: int | None = None,
            pid: int | None = None,
            cwd: str | None = None,
            max_output_bytes: int = 1_048_576,
        ) -> AdapterSession:
            sess = await self.launch(str(script), cwd=cwd, max_output_bytes=max_output_bytes)
            sess.launch_arguments = {"request": "attach"}
            return sess

    base = _standard_handler(
        {
            "stackTrace": {
                "stackFrames": [
                    {
                        "id": 1,
                        "name": "worker",
                        "line": 1,
                        "source": {"path": str(script)},
                    }
                ]
            },
            "scopes": {"scopes": [{"name": "Locals", "variablesReference": 9}]},
        }
    )

    def handler(msg: dict[str, Any], transport: _MockDAPTransport) -> None:
        cmd = msg["command"]
        if cmd == "attach":
            transport.send({"type": "event", "event": "initialized"})
            return
        if cmd == "setBreakpoints":
            recorded_bps.append(msg["arguments"]["breakpoints"])
        elif cmd == "disconnect":
            disconnect_args.append(msg.get("arguments", {}))
        elif cmd == "variables":
            var_step["count"] += 1
            vars_out = (
                [{"name": "total", "value": "0", "type": "int", "variablesReference": 0}]
                if var_step["count"] == 1
                else [
                    {"name": "total", "value": "100", "type": "int", "variablesReference": 0},
                    {"name": "item", "value": "50", "type": "int", "variablesReference": 0},
                ]
            )
            transport.send(
                {
                    "type": "response",
                    "request_seq": msg["seq"],
                    "command": cmd,
                    "success": True,
                    "body": {"variables": vars_out},
                }
            )
            return
        base(msg, transport)

    adapter = _AttachableInMemoryAdapter(handler)
    session = DebugSession(adapter=adapter)
    attached = await session.attach(host="127.0.0.1", port=5678)
    assert attached["attached"] is True
    assert adapter.transport is not None

    await session.set_breakpoint(str(script), 1, log_message="total={total}")
    await session.set_breakpoint(str(script), 2)
    assert recorded_bps[-1][0]["logMessage"] == "total={total}"
    await session.remove_breakpoint(str(script), 2)
    assert recorded_bps[-1] == [{"line": 1, "logMessage": "total={total}"}]

    adapter.transport.send(
        {"type": "event", "event": "stopped", "body": {"threadId": 1, "reason": "breakpoint"}}
    )
    await session.wait_for_stop(timeout_seconds=1.0)
    snap1 = await session.inspect()
    assert snap1["changed_locals"] == {}
    assert snap1["added_locals"] == {}

    snap2 = await session.inspect()
    assert snap2["changed_locals"] == {"total": {"before": "0", "after": "100"}}
    assert snap2["added_locals"] == {"item": "50"}

    # Detach defaults to terminateDebuggee=False for attach sessions.
    res = await session.terminate()
    assert res["status"] == "detached"
    assert disconnect_args == [{"terminateDebuggee": False}]
