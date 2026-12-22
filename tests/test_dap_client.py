"""Unit tests for `DAPClient` framing, timeouts, malformed frames, and shutdown."""

from __future__ import annotations

import asyncio
import json

import pytest

from glasspane.dap_client import (
    MAX_BODY_BYTES,
    DAPClient,
    DAPDisconnected,
    DAPError,
    DAPTimeoutError,
)


def _frame(message: dict) -> bytes:
    body = json.dumps(message).encode("utf-8")
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


def _parse_frames(raw: bytes) -> list[dict]:
    frames: list[dict] = []
    pos = 0
    while pos < len(raw):
        header_end = raw.index(b"\r\n\r\n", pos)
        header = raw[pos:header_end].decode("ascii")
        length = int(header.split(":", 1)[1].strip())
        body_start = header_end + 4
        body_end = body_start + length
        frames.append(json.loads(raw[body_start:body_end]))
        pos = body_end
    return frames


class _RecordingTransport(asyncio.Transport):
    """Minimal Transport recording writes for StreamWriter tests."""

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

    def get_write_buffer_size(self) -> int:  # type: ignore[override]
        return 0

    def get_write_buffer_limits(self):  # type: ignore[override]
        return (0, 0)

    def set_write_buffer_limits(self, high=None, low=None) -> None:  # type: ignore[override]
        pass


async def _make_client(
    *,
    request_timeout: float = 5.0,
    on_disconnect=None,
) -> tuple[DAPClient, asyncio.StreamReader, _RecordingTransport]:
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    protocol = asyncio.StreamReaderProtocol(reader)
    transport = _RecordingTransport()
    transport.set_protocol(protocol)
    protocol.connection_made(transport)
    writer = asyncio.StreamWriter(transport, protocol, reader, loop)
    client = DAPClient(
        reader,
        writer,
        request_timeout=request_timeout,
        on_disconnect=on_disconnect,
    )
    await client.start()
    return client, reader, transport


async def test_client_serializes_request_with_content_length_framing():
    client, reader, transport = await _make_client()
    request_task = asyncio.create_task(client.request("threads"))

    await asyncio.sleep(0.01)
    reader.feed_data(
        _frame(
            {
                "type": "response",
                "request_seq": 1,
                "command": "threads",
                "success": True,
                "body": {"threads": []},
            }
        )
    )
    await request_task

    frames = _parse_frames(bytes(transport.written))
    assert len(frames) == 1
    assert frames[0] == {"seq": 1, "type": "request", "command": "threads"}
    await client.close()


async def test_client_resolves_response_to_correct_request():
    client, reader, _transport = await _make_client()
    a = asyncio.create_task(client.request("threads"))
    b = asyncio.create_task(client.request("stackTrace", {"threadId": 1}))

    await asyncio.sleep(0.01)
    reader.feed_data(
        _frame(
            {
                "type": "response",
                "request_seq": 2,
                "command": "stackTrace",
                "success": True,
                "body": {"stackFrames": [{"id": 7}]},
            }
        )
    )
    reader.feed_data(
        _frame(
            {
                "type": "response",
                "request_seq": 1,
                "command": "threads",
                "success": True,
                "body": {"threads": [{"id": 1}]},
            }
        )
    )
    assert await a == {"threads": [{"id": 1}]}
    assert await b == {"stackFrames": [{"id": 7}]}
    await client.close()


async def test_client_raises_dap_error_on_unsuccessful_response():
    client, reader, _transport = await _make_client()
    task = asyncio.create_task(client.request("evaluate", {"expression": "x"}))
    await asyncio.sleep(0.01)
    reader.feed_data(
        _frame(
            {
                "type": "response",
                "request_seq": 1,
                "command": "evaluate",
                "success": False,
                "message": "name 'x' is not defined",
            }
        )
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
    reader.feed_data(
        _frame(
            {
                "type": "event",
                "event": "stopped",
                "body": {"threadId": 1, "reason": "breakpoint"},
            }
        )
    )
    await asyncio.sleep(0.03)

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


async def test_request_times_out_and_cleans_pending_map():
    client, _reader, _transport = await _make_client(request_timeout=0.05)
    with pytest.raises(DAPTimeoutError, match="timed out"):
        await client.request("evaluate", {"expression": "slow()"})
    assert client._pending == {}
    await client.close()


@pytest.mark.parametrize(
    "raw_frame",
    [
        b"X-Foo: bar\r\n\r\n{}",
        b"NotAHeader\r\n\r\n{}",
        b"Content-Length: abc\r\n\r\n{}",
        b"Content-Length: -5\r\n\r\n",
        f"Content-Length: {MAX_BODY_BYTES + 1}\r\n\r\n".encode("ascii"),
        b"Content-Length: 4\r\n\r\n{bad",
        b"Content-Length: 2\r\n\r\n[]",
    ],
)
async def test_malformed_frames_fail_cleanly_and_notify_disconnect(raw_frame: bytes):
    reasons: list[str] = []

    def on_disconnect(reason: str) -> None:
        reasons.append(reason)

    client, reader, _transport = await _make_client(on_disconnect=on_disconnect)
    pending = asyncio.create_task(client.request("threads"))
    await asyncio.sleep(0.01)
    reader.feed_data(raw_frame)

    with pytest.raises(DAPDisconnected):
        await pending
    assert client.closed
    assert len(reasons) == 1
    await client.close()


async def test_reverse_request_receives_error_response():
    client, reader, transport = await _make_client()
    reader.feed_data(
        _frame(
            {
                "seq": 99,
                "type": "request",
                "command": "runInTerminal",
                "arguments": {"args": ["echo", "hi"]},
            }
        )
    )
    await asyncio.sleep(0.02)
    frames = _parse_frames(bytes(transport.written))
    assert len(frames) == 1
    assert frames[0]["type"] == "response"
    assert frames[0]["request_seq"] == 99
    assert frames[0]["success"] is False
    assert frames[0]["command"] == "runInTerminal"
    await client.close()


async def test_eof_triggers_disconnect_callback_once():
    reasons: list[str] = []
    client, reader, _transport = await _make_client(on_disconnect=reasons.append)
    pending = asyncio.create_task(client.request("threads"))
    await asyncio.sleep(0.01)
    reader.feed_eof()

    with pytest.raises(DAPDisconnected):
        await pending
    assert reasons == ["DAP transport closed"]
    await client.close()
