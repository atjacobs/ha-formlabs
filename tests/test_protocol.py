import asyncio
import json
import struct

import pytest

from conftest import protocol as P


async def _serve(handler):
    async def on_conn(reader, writer):
        try:
            while True:
                (n,) = struct.unpack("<I", await reader.readexactly(4))
                req = json.loads(await reader.readexactly(n))
                (a,) = struct.unpack("<Q", await reader.readexactly(8))
                if a:
                    await reader.readexactly(a)
                for reply, attachment in handler(req):
                    body = json.dumps(reply).encode()
                    writer.write(struct.pack("<I", len(body)) + body + struct.pack("<Q", len(attachment)) + attachment)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError):
            writer.close()

    server = await asyncio.start_server(on_conn, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


def ok(req, params=None, success=True, error=None):
    out = {"Id": req["Id"], "ReplyToMethod": req["Method"], "Version": req.get("Version", 1), "Success": success,
           "Parameters": params or {}}
    if error:
        out["Error"] = error
    return out


def test_status_and_errors():
    async def run():
        def handler(req):
            if req["Method"] == "PROTOCOL_METHOD_GET_STATUS" and req["Version"] == 9:
                yield ok(req, success=False, error="PROTOCOL_ERROR_INVALID_PACKET"), b""
            elif req["Method"] == "PROTOCOL_METHOD_GET_STATUS":
                # an unrelated frame first, which the client must skip
                yield {"Id": "{other}", "ReplyToMethod": "PROTOCOL_METHOD_HEARTBEAT", "Success": True}, b""
                yield ok(req, {"printerState": "USER_STATE_READY", "v": req["Version"]}), b""
            else:
                yield ok(req, success=False, error="PROTOCOL_ERROR_NO_HANDLER"), b""

        server, port = await _serve(handler)
        client = P.FormlabsPrinterClient("127.0.0.1", port, timeout=5)
        try:
            assert (await client.get_status(3))["v"] == 3
            with pytest.raises(P.FormlabsProtocolError, match="INVALID_PACKET"):
                await client.get_status(9)
            assert (await client.get_status(1))["printerState"] == "USER_STATE_READY"
        finally:
            await client.close()
            server.close()

    asyncio.run(run())


def test_snapshot_retries_until_attachment():
    async def run():
        calls = {"n": 0}

        def handler(req):
            calls["n"] += 1
            assert req["Parameters"]["requestId"]
            if calls["n"] < 3:
                yield ok(req, {"requestState": "TAKING_PHOTO"}), b""
            else:
                yield ok(req, {"requestState": "UPLOADING"}), b"\xff\xd8jpeg"

        server, port = await _serve(handler)
        client = P.FormlabsPrinterClient("127.0.0.1", port, timeout=5)
        try:
            assert await client.get_snapshot(delay=0.01) == b"\xff\xd8jpeg"
            assert calls["n"] == 3
        finally:
            await client.close()
            server.close()

    asyncio.run(run())


def test_connection_refused():
    async def run():
        client = P.FormlabsPrinterClient("127.0.0.1", 1, timeout=2)
        with pytest.raises(P.FormlabsConnectionError):
            await client.get_status()

    asyncio.run(run())
