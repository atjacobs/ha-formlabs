"""Async client for the Formlabs printer protocol on TCP port 35 ("Formule").

Frames are a little-endian uint32 JSON length, the JSON, a little-endian uint64
attachment length and the attachment. Requests are
``{"Id": "{guid}", "Method": "PROTOCOL_METHOD_...", "Version": n, "Parameters": {...}}``
and replies carry ``ReplyToMethod``, ``Success``, ``Parameters`` and ``Error``.
This is the same protocol PreForm uses; only read-only methods are used here.

No Home Assistant imports, so it can be tested and reused on its own.
"""
from __future__ import annotations

import asyncio
import json
import struct
import uuid
from typing import Any

DEFAULT_PORT = 35
MAX_FRAME = 64 * 1024 * 1024
MAX_ATTACHMENT = 64 * 1024 * 1024


class FormlabsProtocolError(Exception):
    """The printer answered with an error or broke the protocol."""


class FormlabsConnectionError(FormlabsProtocolError):
    """The printer could not be reached."""


class FormlabsPrinterClient:
    """One TCP connection to a printer; calls are serialized."""

    def __init__(self, host: str, port: int = DEFAULT_PORT, timeout: float = 15.0) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._lock = asyncio.Lock()

    async def _connect(self) -> None:
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), self.timeout
            )
        except (OSError, asyncio.TimeoutError) as err:
            raise FormlabsConnectionError(f"cannot connect to {self.host}:{self.port}: {err}") from err

    async def close(self) -> None:
        writer, self._reader, self._writer = self._writer, None, None
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except (OSError, asyncio.TimeoutError):
                pass

    async def _read_frame(self) -> tuple[dict[str, Any], bytes]:
        assert self._reader is not None
        reader = self._reader
        (length,) = struct.unpack("<I", await reader.readexactly(4))
        if length > MAX_FRAME:
            raise FormlabsProtocolError(f"frame of {length} bytes is too large")
        body = await reader.readexactly(length)
        (att_len,) = struct.unpack("<Q", await reader.readexactly(8))
        if att_len > MAX_ATTACHMENT:
            raise FormlabsProtocolError(f"attachment of {att_len} bytes is too large")
        attachment = await reader.readexactly(att_len) if att_len else b""
        try:
            message = json.loads(body)
        except ValueError as err:
            raise FormlabsProtocolError("printer sent a frame that is not JSON") from err
        return message, attachment

    async def call(
        self, method: str, params: dict[str, Any] | None = None, version: int = 1
    ) -> tuple[dict[str, Any], bytes]:
        """Send one request and return (Parameters, attachment)."""
        if not method.startswith("PROTOCOL_METHOD_"):
            method = "PROTOCOL_METHOD_" + method
        request_id = "{" + str(uuid.uuid4()) + "}"
        request: dict[str, Any] = {"Id": request_id, "Method": method, "Version": version}
        if params is not None:
            request["Parameters"] = params
        body = json.dumps(request).encode()
        frame = struct.pack("<I", len(body)) + body + struct.pack("<Q", 0)
        async with self._lock:
            for attempt in (1, 2):
                try:
                    if self._writer is None:
                        await self._connect()
                    assert self._writer is not None
                    self._writer.write(frame)
                    await asyncio.wait_for(self._writer.drain(), self.timeout)
                    while True:
                        reply, attachment = await asyncio.wait_for(self._read_frame(), self.timeout)
                        # Ignore anything that is not the answer to this request.
                        if reply.get("Id") in (request_id, None) or reply.get("ReplyToMethod") == method:
                            break
                    break
                except FormlabsConnectionError:
                    raise
                except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError, struct.error) as err:
                    await self.close()
                    if attempt == 2:
                        raise FormlabsConnectionError(f"{self.host}: {err or type(err).__name__}") from err
                except FormlabsProtocolError:
                    await self.close()
                    raise
        if not reply.get("Success", False):
            raise FormlabsProtocolError(f"{method} v{version}: {reply.get('Error', 'failed')}")
        params_out = reply.get("Parameters")
        return (params_out if isinstance(params_out, dict) else {}), attachment

    async def get_information(self) -> dict[str, Any]:
        return (await self.call("GET_INFORMATION"))[0]

    async def get_status(self, version: int = 1) -> dict[str, Any]:
        return (await self.call("GET_STATUS", version=version))[0]

    async def get_snapshot(self, attempts: int = 20, delay: float = 0.4) -> bytes:
        """Take a camera photo (JPEG). The printer may answer TAKING_PHOTO first; ask again."""
        request_id = "{" + str(uuid.uuid4()) + "}"
        state = None
        for _ in range(attempts):
            params, attachment = await self.call("GET_SNAPSHOT", {"requestId": request_id})
            if attachment:
                return attachment
            state = params.get("requestState")
            if state == "UNAVAILABLE":
                break
            await asyncio.sleep(delay)
        raise FormlabsProtocolError(f"no snapshot from printer (state {state})")
