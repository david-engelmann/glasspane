"""Unit tests for `DAPClient` framing + request/response/event dispatch.

These exercise the protocol layer in isolation by feeding the client a pair of
in-memory streams; no debugpy or subprocess is involved.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from glasspane.dap_client import DAPClient, DAPDisconnected, DAPError


def _frame(message: dict) -> bytes:
    body = json.dumps(message).encode("utf-8")
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


async def _make_client() -> tuple[DAPClient, asyncio.StreamReader, "_RecordingTransport"]:
    """Build a `DAPClient` wired to in-memory streams.

    Tests pump bytes into `reader.feed_data(...)` to simulate the DAP server.
    Tests inspect `transport.written` to verify what the client sent.
    """
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    protocol = asyncio.StreamReaderProtocol(reader)
    transport = _RecordingTransport()
    transport.set_protocol(protocol)
    protocol.connection_made(transport)
    writer = asyncio.StreamWriter(transport, protocol, reader, loop)
    client = DAPClient(reader, writer)
    await client.start()
    return client, reader, transport


class _RecordingTransport(asyncio.Transport):
    """Minimal Transport that records writes and supports the FlowControl
    handshake `StreamWriter.drain()` expects (via `set_write_buffer_limits`,
    `pause_writing`/`resume_writing`)."""

    def __init__(self) -> None:
        super().__init__()
        self.written = bytearray()
        self._closed = False
        self._protocol: asyncio.BaseProtocol | None = None

    def set_protocol(self, protocol: asyncio.BaseProtocol) -> None:  # type: ignore[override]
        self._protocol = protocol

    def get_protocol(self) -> asyncio.BaseProtocol:  # type: ignore[override]
        assert self._protocol is not None
        return self._protocol

    def write(self, data: bytes) -> None:  # type: ignore[override]
        self.written.extend(data)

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

    # `StreamWriter.drain` calls `_protocol._drain_helper`, which checks these.
    def get_write_buffer_size(self) -> int:  # type: ignore[override]
        return 0

    def get_write_buffer_limits(self):  # type: ignore[override]
        return (0, 0)

    def set_write_buffer_limits(self, high=None, low=None) -> None:  # type: ignore[override]
        pass


async def test_client_serializes_request_with_content_length_framing():
    client, reader, transport = await _make_client()
    request_task = asyncio.create_task(client.request("threads"))

    # Pump a response so the request resolves
    await asyncio.sleep(0.01)
    reader.feed_data(
        _frame({"type": "response", "request_seq": 1, "command": "threads", "success": True, "body": {"threads": []}})
    )
    await request_task

    raw = bytes(transport.written)
    assert raw.startswith(b"Content-Length: ")
    header_end = raw.index(b"\r\n\r\n")
    header = raw[:header_end].decode("ascii")
    body = raw[header_end + 4:]
    length = int(header.split(":", 1)[1].strip())
    assert len(body) == length
    parsed = json.loads(body)
    assert parsed["type"] == "request"
    assert parsed["command"] == "threads"
    assert parsed["seq"] == 1

    await client.close()


async def test_client_resolves_response_to_correct_request():
    client, reader, _transport = await _make_client()
    a = asyncio.create_task(client.request("threads"))
    b = asyncio.create_task(client.request("stackTrace", {"threadId": 1}))

    await asyncio.sleep(0.01)
    # Reply to the second request first to confirm out-of-order matching works.
    reader.feed_data(
        _frame({"type": "response", "request_seq": 2, "command": "stackTrace", "success": True, "body": {"stackFrames": [{"id": 7}]}})
    )
    reader.feed_data(
        _frame({"type": "response", "request_seq": 1, "command": "threads", "success": True, "body": {"threads": [{"id": 1}]}})
    )
    a_body = await a
    b_body = await b
    assert a_body == {"threads": [{"id": 1}]}
    assert b_body == {"stackFrames": [{"id": 7}]}

    await client.close()


async def test_client_raises_dap_error_on_unsuccessful_response():
    client, reader, _transport = await _make_client()
    task = asyncio.create_task(client.request("evaluate", {"expression": "x"}))
    await asyncio.sleep(0.01)
    reader.feed_data(
        _frame({"type": "response", "request_seq": 1, "command": "evaluate", "success": False, "message": "name 'x' is not defined"})
    )
    with pytest.raises(DAPError, match="not defined"):
        await task
    await client.close()


async def test_client_dispatches_events_to_listeners():
    client, reader, _transport = await _make_client()
    seen: list[tuple[str, dict | None]] = []

    def listener(event: str, body: dict | None) -> None:
        seen.append((event, body))

    client.add_event_listener(listener)
    reader.feed_data(_frame({"type": "event", "event": "initialized"}))
    reader.feed_data(_frame({"type": "event", "event": "stopped", "body": {"threadId": 1, "reason": "breakpoint"}}))
    await asyncio.sleep(0.05)

    assert ("initialized", None) in seen
    assert ("stopped", {"threadId": 1, "reason": "breakpoint"}) in seen
    await client.close()


async def test_close_cancels_pending_requests_with_disconnected_error():
    client, _reader, _transport = await _make_client()
    pending = asyncio.create_task(client.request("threads"))
    await asyncio.sleep(0.01)
    await client.close()
    with pytest.raises(DAPDisconnected):
        await pending
