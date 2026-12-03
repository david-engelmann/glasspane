"""Async client for the Debug Adapter Protocol.

DAP wire format is JSON-RPC-shaped messages framed with `Content-Length` headers
(same framing scheme LSP uses):

    Content-Length: NNN\\r\\n
    \\r\\n
    {"seq": 1, "type": "request", "command": "launch", "arguments": {...}}

Spec: https://microsoft.github.io/debug-adapter-protocol/specification

This client speaks DAP over any pair of asyncio streams (TCP socket, subprocess
stdio). It handles:

  * sequencing, where every request gets a fresh `seq`; responses are matched back
    via `request_seq` and the matching Future is resolved.
  * event dispatch, where events arrive at any time and listeners receive (event_name, body).
  * graceful shutdown. `close()` cancels the reader task and resolves any
    in-flight requests with a `DAPDisconnected` error.

The DAP protocol's message-level guarantees (ordering of responses, well-formed
JSON, valid Content-Length) are assumed; malformed frames raise rather than
silently drop. Errors at the *protocol* level (debugger says `success: false`)
are surfaced as `DAPError` exceptions on the caller's `await`.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

EventListener = Callable[[str, dict | None], Awaitable[None] | None]


class DAPError(RuntimeError):
    """Debugger returned `success: false` for a request."""

    def __init__(self, message: str, body: dict | None = None):
        super().__init__(message)
        self.body = body


class DAPDisconnected(RuntimeError):
    """The DAP transport closed while a request was in flight."""


class DAPClient:
    """Async DAP JSON-RPC client over a pair of asyncio streams."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self._reader = reader
        self._writer = writer
        self._next_seq = 1
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._event_listeners: list[EventListener] = []
        self._reader_task: asyncio.Task[None] | None = None
        self._closed = False

    def add_event_listener(self, listener: EventListener) -> None:
        """Register a callback invoked for each DAP event."""
        self._event_listeners.append(listener)

    async def start(self) -> None:
        """Start the background reader loop that dispatches responses and events."""
        self._reader_task = asyncio.create_task(self._read_loop(), name="dap-reader")

    async def request(self, command: str, arguments: dict | None = None) -> dict | None:
        """Send one DAP request and wait for its matching response body."""
        if self._closed:
            raise DAPDisconnected("DAP client is closed")
        seq = self._next_seq
        self._next_seq += 1
        message: dict[str, Any] = {"seq": seq, "type": "request", "command": command}
        if arguments is not None:
            message["arguments"] = arguments
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[seq] = future
        await self._write_message(message)
        try:
            return await future
        finally:
            self._pending.pop(seq, None)

    async def close(self) -> None:
        """Stop the reader loop and fail any requests that are still in flight."""
        if self._closed:
            return
        self._closed = True
        if self._reader_task:
            self._reader_task.cancel()
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(DAPDisconnected("DAP client closed"))
        self._pending.clear()
        try:
            self._writer.close()
            await self._writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass

    async def _write_message(self, message: dict) -> None:
        body = json.dumps(message).encode("utf-8")
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        self._writer.write(header + body)
        await self._writer.drain()

    async def _read_message(self) -> dict:
        headers: dict[str, str] = {}
        while True:
            line = await self._reader.readuntil(b"\r\n")
            stripped = line.rstrip(b"\r\n")
            if not stripped:
                break
            key, _, value = stripped.partition(b":")
            headers[key.strip().decode("ascii").lower()] = value.strip().decode("ascii")
        try:
            length = int(headers["content-length"])
        except KeyError as exc:
            raise RuntimeError(f"DAP frame missing Content-Length: {headers!r}") from exc
        body = await self._reader.readexactly(length)
        return json.loads(body)

    async def _read_loop(self) -> None:
        try:
            while True:
                message = await self._read_message()
                msg_type = message.get("type")
                if msg_type == "response":
                    self._handle_response(message)
                elif msg_type == "event":
                    await self._dispatch_event(message)
                elif msg_type == "request":
                    # Reverse requests (e.g. runInTerminal) are out of scope for v1.
                    logger.debug("DAP reverse request ignored: %s", message.get("command"))
                else:
                    logger.warning("Unknown DAP message type: %r", message)
        except (asyncio.IncompleteReadError, ConnectionResetError, asyncio.CancelledError):
            pass
        except Exception:  # noqa: BLE001
            logger.exception("DAP read loop crashed")
        finally:
            for future in list(self._pending.values()):
                if not future.done():
                    future.set_exception(DAPDisconnected("DAP transport closed"))
            self._pending.clear()
            self._closed = True

    def _handle_response(self, message: dict) -> None:
        request_seq = message.get("request_seq")
        future = self._pending.get(request_seq) if request_seq is not None else None
        if future is None or future.done():
            return
        if message.get("success", True):
            future.set_result(message.get("body"))
        else:
            future.set_exception(
                DAPError(message.get("message", "DAP request failed"), message.get("body"))
            )

    async def _dispatch_event(self, message: dict) -> None:
        event = message.get("event", "")
        body = message.get("body")
        for listener in self._event_listeners:
            try:
                result = listener(event, body)
                if asyncio.iscoroutine(result):
                    await result
            except Exception:  # noqa: BLE001
                logger.exception("Event listener for %r raised", event)
