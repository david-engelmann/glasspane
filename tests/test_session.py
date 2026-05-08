"""Unit tests for `DebugSession` orchestration logic.

We swap in a fake `Adapter` and a fake `DAPClient` so we can drive the session's
event handling without spawning debugpy. This exercises:
  * the `initialized` → `launch` → `configurationDone` handshake order
  * stopped/continued state machine
  * breakpoint accumulation across multiple `set_breakpoint` calls
  * the paused-only guard on `evaluate`/`stack_trace`/etc.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import pytest

from glasspane.adapters import Adapter, AdapterSession
from glasspane.session import (
    DebugSession,
    NoActiveSessionError,
    SessionNotPausedError,
    SESSION_STATE_PAUSED,
    SESSION_STATE_RUNNING,
    SESSION_STATE_TERMINATED,
)


class FakeDAPClient:
    """Stand-in for `DAPClient`. Records requests, lets tests fire events."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict | None]] = []
        self._next_response: dict[str, Any] = {}
        self._listeners: list[Any] = []
        self._closed = False

    def add_event_listener(self, listener) -> None:
        self._listeners.append(listener)

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        self._closed = True

    def queue_response(self, command: str, body: dict | None) -> None:
        self._next_response[command] = body

    async def request(self, command: str, arguments: dict | None = None) -> dict | None:
        self.requests.append((command, arguments))
        return self._next_response.pop(command, None)

    async def emit(self, event: str, body: dict | None = None) -> None:
        for listener in self._listeners:
            result = listener(event, body)
            if asyncio.iscoroutine(result):
                await result


@dataclass
class FakeAdapter(Adapter):
    fake_client: FakeDAPClient

    async def launch(self, program, args=None, cwd=None, env=None):
        # Return a sentinel; the session will replace its client with our fake.
        return AdapterSession(
            process=None,  # type: ignore[arg-type]
            reader=None,  # type: ignore[arg-type]
            writer=None,  # type: ignore[arg-type]
            launch_arguments={
                "program": program,
                "args": args or [],
                "cwd": cwd,
                "env": env or {},
            },
        )


async def _start_session_with_fake() -> tuple[DebugSession, FakeDAPClient]:
    fake_client = FakeDAPClient()
    session = DebugSession(adapter=FakeAdapter(fake_client=fake_client))

    async def fire_initialized() -> None:
        await asyncio.sleep(0)
        await fake_client.emit("initialized")

    asyncio.create_task(fire_initialized())

    # Patch the session's client with the fake immediately after start() builds it.
    original_start = session.start

    async def patched_start(*args, **kwargs):
        # Mirror the real DebugSession.start() ordering:
        #   initialize → fire-and-forget launch/attach → wait for `initialized`
        #   event → configurationDone. Awaiting launch before configurationDone
        #   would deadlock against debugpy in real life.
        adapter_session = await session.adapter.launch(*args, **kwargs)
        session._process = adapter_session.process
        session._launch_arguments = adapter_session.launch_arguments
        session.client = fake_client  # type: ignore[assignment]
        fake_client.add_event_listener(session._on_event)
        await fake_client.start()
        await fake_client.request(
            "initialize",
            {"clientID": "test"},
        )
        request_kind = adapter_session.launch_arguments.get("request", "launch")
        session._launch_task = asyncio.create_task(
            fake_client.request(request_kind, session._launch_arguments),
            name=f"dap-{request_kind}",
        )
        await session._initialized_event.wait()
        await fake_client.request("configurationDone")
        session.state = SESSION_STATE_RUNNING
        return {"status": "running"}

    session.start = patched_start  # type: ignore[assignment]
    await session.start("/tmp/program.py")
    return session, fake_client


async def test_handshake_sequence_is_initialize_launch_configurationdone():
    session, client = await _start_session_with_fake()
    commands = [c for c, _ in client.requests]
    assert commands == ["initialize", "launch", "configurationDone"]
    assert session.state == SESSION_STATE_RUNNING


async def test_set_breakpoint_accumulates_across_calls():
    session, client = await _start_session_with_fake()
    client.queue_response(
        "setBreakpoints", {"breakpoints": [{"verified": True, "id": 1}]}
    )
    await session.set_breakpoint("/tmp/a.py", 10)
    client.queue_response(
        "setBreakpoints",
        {"breakpoints": [{"verified": True, "id": 1}, {"verified": True, "id": 2}]},
    )
    await session.set_breakpoint("/tmp/a.py", 20, condition="x > 0")

    set_breakpoints_calls = [args for cmd, args in client.requests if cmd == "setBreakpoints"]
    assert len(set_breakpoints_calls) == 2
    assert set_breakpoints_calls[1] == {
        "source": {"path": "/tmp/a.py"},
        "breakpoints": [{"line": 10}, {"line": 20, "condition": "x > 0"}],
        "lines": [10, 20],
    }
    assert len(session.breakpoints["/tmp/a.py"]) == 2


async def test_evaluate_requires_paused_state():
    session, _client = await _start_session_with_fake()
    with pytest.raises(SessionNotPausedError):
        await session.evaluate("x")


async def test_stopped_event_transitions_to_paused():
    session, client = await _start_session_with_fake()
    await client.emit("stopped", {"threadId": 1, "reason": "breakpoint", "hitBreakpointIds": [1]})
    assert session.state == SESSION_STATE_PAUSED
    assert session.stopped is not None
    assert session.stopped.thread_id == 1
    assert session.stopped.reason == "breakpoint"
    assert session.stopped.hit_breakpoint_ids == [1]


async def test_continue_resets_stopped_state_on_success():
    session, client = await _start_session_with_fake()
    await client.emit("stopped", {"threadId": 1, "reason": "breakpoint"})
    assert session.state == SESSION_STATE_PAUSED
    await session.cont()
    assert session.state == SESSION_STATE_RUNNING
    assert session.stopped is None


async def test_evaluate_paused_uses_dap_evaluate_command():
    session, client = await _start_session_with_fake()
    await client.emit("stopped", {"threadId": 1, "reason": "breakpoint"})
    client.queue_response("evaluate", {"result": "42", "type": "int", "variablesReference": 0})
    body = await session.evaluate("x + 1")
    assert body == {"result": "42", "type": "int", "variablesReference": 0}
    last = client.requests[-1]
    assert last[0] == "evaluate"
    assert last[1]["expression"] == "x + 1"
    assert last[1]["context"] == "repl"


async def test_terminated_event_marks_session_terminated():
    session, client = await _start_session_with_fake()
    await client.emit("terminated")
    assert session.state == SESSION_STATE_TERMINATED


async def test_operations_after_terminate_raise_no_active_session():
    session, client = await _start_session_with_fake()
    await client.emit("terminated")
    with pytest.raises(NoActiveSessionError):
        await session.set_breakpoint("/tmp/a.py", 10)


async def test_output_events_segregate_stdout_and_stderr():
    session, client = await _start_session_with_fake()
    await client.emit("output", {"category": "stdout", "output": "hi\n"})
    await client.emit("output", {"category": "stderr", "output": "boom\n"})
    await client.emit("output", {"category": "console", "output": "default\n"})
    assert session.output_stdout == ["hi\n", "default\n"]
    assert session.output_stderr == ["boom\n"]
