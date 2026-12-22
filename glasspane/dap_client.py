"""Async client for the Debug Adapter Protocol.

DAP wire format is JSON-RPC-shaped messages framed with `Content-Length` headers
(same framing scheme LSP uses):

    Content-Length: NNN\\r\\n
    \\r\\n
    {"seq": 1, "type": "request", "command": "launch", "arguments": {...}}

Spec: https://microsoft.github.io/debug-adapter-protocol/specification

This client speaks DAP over any pair of asyncio streams (TCP socket, subprocess
stdio). It handles:

  * sequencing — every request gets a fresh `seq`; responses are matched back
    via `request_seq` and the matching Future is resolved.
  * serialized writes — an internal write lock prevents interleaved frames.
  * timeouts & framing limits — every request enforces a timeout and every
    incoming frame is bounded and validated before decoding.
  * event dispatch — events arrive at any time; listeners receive (event_name, body).
  * graceful shutdown — `close()` cancels and awaits the reader task, closes
    the writer with a timeout, and resolves in-flight requests with
    `DAPDisconnected`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

logger = logging.getLogger(__name__)

EventListener = Callable[[str, dict | None], Awaitable[None] | None]
DisconnectCallback = Callable[[str], Awaitable[None] | None]

DEFAULT_REQUEST_TIMEOUT = 30.0
MAX_HEADER_BYTES = 16 * 1024
MAX_HEADER_COUNT = 32
MAX_BODY_BYTES = 16 * 1024 * 1024
_DEFAULT_TIMEOUT: Any = object()


class DAPError(RuntimeError):
    """Debugger returned `success: false` for a request."""

    def __init__(self, message: str, body: dict | None = None):
        super().__init__(message)
        self.body = body


class DAPDisconnected(RuntimeError):
    """The DAP transport closed while a request was in flight."""


class DAPTimeoutError(TimeoutError):
    """A DAP request did not receive a response before its timeout expired."""


class DAPProtocolError(RuntimeError):
    """Malformed or oversized DAP frame received from the adapter."""


class DAPClient:
    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
        on_disconnect: DisconnectCallback | None = None,
    ):
        self._reader = reader
        self._writer = writer
        self._request_timeout = request_timeout
        self._on_disconnect = on_disconnect
        self._next_seq = 1
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._event_listeners: list[EventListener] = []
        self._reader_task: asyncio.Task[None] | None = None
        self._write_lock = asyncio.Lock()
        self._closed = False
        self._closing_explicitly = False

    @property
    def closed(self) -> bool:
        return self._closed

    def add_event_listener(self, listener: EventListener) -> None:
        self._event_listeners.append(listener)

    async def start(self) -> None:
        if self._reader_task is None:
            self._reader_task = asyncio.create_task(self._read_loop(), name="dap-reader")

    async def request(
        self,
        command: str,
        arguments: dict | None = None,
        *,
        timeout: float | None = _DEFAULT_TIMEOUT,
    ) -> dict | None:
        if self._closed:
            raise DAPDisconnected("DAP client is closed")
        seq = self._next_seq
        self._next_seq += 1
        message: dict[str, Any] = {"seq": seq, "type": "request", "command": command}
        if arguments is not None:
            message["arguments"] = arguments
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[seq] = future
        effective_timeout: float | None = (
            self._request_timeout if timeout is _DEFAULT_TIMEOUT else timeout
        )
        try:
            try:
                await self._write_message(message)
            except Exception as exc:
                self._closed = True
                raise DAPDisconnected(f"Failed to write DAP request {command!r}: {exc}") from exc
            if effective_timeout is None:
                return await future
            try:
                return await asyncio.wait_for(future, timeout=effective_timeout)
            except asyncio.TimeoutError as exc:
                raise DAPTimeoutError(
                    f"DAP request {command!r} (seq={seq}) timed out after {effective_timeout:.1f}s"
                ) from exc
        finally:
            self._pending.pop(seq, None)

    async def close(self) -> None:
        if self._closed and self._reader_task is None:
            return
        self._closing_explicitly = True
        self._closed = True
        reader_task = self._reader_task
        self._reader_task = None
        if reader_task is not None and reader_task is not asyncio.current_task():
            reader_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await reader_task
        self._fail_pending("DAP client closed")
        try:
            self._writer.close()
            await asyncio.wait_for(self._writer.wait_closed(), timeout=1.0)
        except Exception:  # noqa: BLE001
            pass

    def _fail_pending(self, reason: str) -> None:
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(DAPDisconnected(reason))
        self._pending.clear()

    async def _write_message(self, message: dict[str, Any]) -> None:
        body = json.dumps(message).encode("utf-8")
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        async with self._write_lock:
            self._writer.write(header + body)
            await self._writer.drain()

    async def _read_message(self) -> dict[str, Any]:
        headers: dict[str, str] = {}
        header_bytes = 0
        header_count = 0
        while True:
            try:
                line = await self._reader.readuntil(b"\r\n")
            except asyncio.LimitOverrunError as exc:
                raise DAPProtocolError("DAP header line exceeded stream buffer limit") from exc
            header_bytes += len(line)
            if header_bytes > MAX_HEADER_BYTES:
                raise DAPProtocolError(
                    f"DAP headers exceeded maximum size of {MAX_HEADER_BYTES} bytes"
                )
            stripped = line[:-2]
            if not stripped:
                break
            header_count += 1
            if header_count > MAX_HEADER_COUNT:
                raise DAPProtocolError(f"DAP headers exceeded maximum count of {MAX_HEADER_COUNT}")
            if b":" not in stripped:
                raise DAPProtocolError(f"Malformed DAP header line: {stripped!r}")
            key_raw, _, value_raw = stripped.partition(b":")
            try:
                key = key_raw.strip().decode("ascii").lower()
                value = value_raw.strip().decode("ascii")
            except UnicodeDecodeError as exc:
                raise DAPProtocolError("DAP header contains non-ASCII bytes") from exc
            headers[key] = value

        raw_length = headers.get("content-length")
        if raw_length is None:
            raise DAPProtocolError(f"DAP frame missing Content-Length: {headers!r}")
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise DAPProtocolError(f"DAP frame has invalid Content-Length: {raw_length!r}") from exc
        if length < 0:
            raise DAPProtocolError(f"DAP frame has negative Content-Length: {length}")
        if length > MAX_BODY_BYTES:
            raise DAPProtocolError(
                f"DAP frame Content-Length {length} exceeds maximum of {MAX_BODY_BYTES} bytes"
            )

        body = await self._reader.readexactly(length)
        try:
            message = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise DAPProtocolError(f"DAP frame body is not valid JSON: {exc}") from exc
        if not isinstance(message, dict):
            raise DAPProtocolError(
                f"DAP frame body must be a JSON object, got {type(message).__name__}"
            )
        return message

    async def _send_reverse_request_error(self, message: dict[str, Any]) -> None:
        req_seq = message.get("seq")
        command = message.get("command")
        if not isinstance(req_seq, int) or isinstance(req_seq, bool):
            return
        reply = {
            "seq": self._next_seq,
            "type": "response",
            "request_seq": req_seq,
            "success": False,
            "command": command if isinstance(command, str) else "",
            "message": f"Reverse request {command!r} is not supported by glasspane",
        }
        self._next_seq += 1
        try:
            await self._write_message(reply)
        except Exception:  # noqa: BLE001
            logger.debug("Failed to send reverse request error response", exc_info=True)

    async def _read_loop(self) -> None:
        disconnect_reason = "DAP transport closed"
        try:
            while True:
                message = await self._read_message()
                msg_type = message.get("type")
                if msg_type == "response":
                    self._handle_response(message)
                elif msg_type == "event":
                    await self._dispatch_event(message)
                elif msg_type == "request":
                    logger.debug("DAP reverse request rejected: %s", message.get("command"))
                    await self._send_reverse_request_error(message)
                else:
                    logger.warning("Unknown DAP message type: %r", message)
        except asyncio.CancelledError:
            disconnect_reason = "DAP client closed"
            raise
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError, OSError):
            disconnect_reason = "DAP transport closed"
        except DAPProtocolError as exc:
            disconnect_reason = str(exc)
            logger.warning("DAP protocol error: %s", exc)
        except Exception as exc:  # noqa: BLE001
            disconnect_reason = f"DAP read loop crashed: {exc}"
            logger.exception("DAP read loop crashed")
        finally:
            self._closed = True
            self._fail_pending(disconnect_reason)
            if not self._closing_explicitly and self._on_disconnect is not None:
                try:
                    result = self._on_disconnect(disconnect_reason)
                    if asyncio.iscoroutine(result):
                        await result
                except Exception:  # noqa: BLE001
                    logger.exception("DAP disconnect callback raised")

    def _handle_response(self, message: dict[str, Any]) -> None:
        request_seq = message.get("request_seq")
        if not isinstance(request_seq, int) or isinstance(request_seq, bool):
            return
        future = self._pending.get(request_seq)
        if future is None or future.done():
            return
        if message.get("success", True):
            future.set_result(message.get("body"))
        else:
            future.set_exception(
                DAPError(message.get("message", "DAP request failed"), message.get("body"))
            )

    async def _dispatch_event(self, message: dict[str, Any]) -> None:
        event = message.get("event", "")
        if not isinstance(event, str):
            return
        body = message.get("body")
        if body is not None and not isinstance(body, dict):
            body = None
        for listener in self._event_listeners:
            try:
                result = listener(event, body)
                if asyncio.iscoroutine(result):
                    await result
            except Exception:  # noqa: BLE001
                logger.exception("Event listener for %r raised", event)
