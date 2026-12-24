"""Client for PreFormServer's v1 Local API (PreForm 3.64 and later).

PreFormServer is headless PreForm: it opens .form files, slices them and uploads
the result to a printer. It runs as the PreFormServer app on Home Assistant OS, or
as a container you run yourself: https://developer.formlabs.com/api-reference/
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from http import HTTPStatus
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)

OPERATION_POLL_S = 0.5
APP_SLUG = "preformserver"
APP_PORT = 44388


class PreFormError(Exception):
    """PreFormServer refused a request, failed it, or could not be reached."""


class PreFormUnavailable(PreFormError):
    """No PreFormServer is configured or running."""


def _error_text(path: str, envelope: object, fallback: str) -> str:
    """'<message> (<code>)' from a v1 error envelope {"error": {"code", "message"}}."""
    error = envelope.get("error") if isinstance(envelope, dict) else None
    if isinstance(error, dict) and (error.get("code") or error.get("message")):
        code, message = error.get("code"), error.get("message")
        return f"PreFormServer {path}: {message or code}" + (f" ({code})" if code and message else "")
    return f"PreFormServer {path}: {fallback}"


class PreFormClient:
    """Talks to one PreFormServer. Scenes live in its memory, so heavy calls are serialized."""

    def __init__(self, session: aiohttp.ClientSession, url: str) -> None:
        self._session = session
        self.url = url.rstrip("/")
        self.lock = asyncio.Lock()

    async def _raw(
        self, method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 120
    ) -> tuple[int, dict[str, Any]]:
        try:
            async with self._session.request(
                method,
                self.url + path,
                json=body,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                raw = await resp.read()
                status = resp.status
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            raise PreFormUnavailable(f"PreFormServer at {self.url} unreachable: {err or type(err).__name__}") from err
        try:
            data = _json(raw)
        except ValueError:
            data = {}
        if status >= 400:
            raise PreFormError(_error_text(path.split("?")[0], data, raw[:500].decode("utf-8", "replace") or str(status)))
        return status, data

    async def request(self, method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 120) -> dict[str, Any]:
        return (await self._raw(method, path, body, timeout))[1]

    async def operation(self, path: str, body: dict[str, Any], timeout: float) -> dict[str, Any]:
        """Run a long call as an asynchronous operation and wait for its result.

        Avoids the server's limit on synchronous calls and returns the operation's
        error (code and message) when it fails.
        """
        status, reply = await self._raw("POST", f"{path}?async=true", body, timeout=60)
        operation_id = reply.get("operation_id")
        if status != HTTPStatus.ACCEPTED or not operation_id:
            return reply  # finished synchronously
        deadline = time.monotonic() + timeout
        while True:
            op = await self.request("GET", f"/v1/operation/get/?operation_id={operation_id}&mode=oneshot", timeout=30)
            state = op.get("status")
            if state == "SUCCEEDED":
                return op.get("result") or {}
            if state in ("FAILED", "CANCELED"):
                raise PreFormError(_error_text(path, op.get("result"), state.lower()))
            if state != "IN_PROGRESS":
                raise PreFormError(f"PreFormServer {path}: unexpected operation status {state!r}")
            if time.monotonic() > deadline:
                try:  # don't leave it running; not every operation can be canceled
                    await self.request("POST", "/v1/operation/cancel/", {"operation_id": operation_id}, timeout=30)
                except PreFormError:
                    pass
                raise PreFormError(f"PreFormServer {path}: no result after {timeout:.0f} s")
            await asyncio.sleep(OPERATION_POLL_S)

    async def version(self) -> str | None:
        return (await self.request("GET", "/v1/", timeout=10)).get("version")

    async def devices(self) -> list[dict[str, Any]]:
        return (await self.request("GET", "/v1/device/list/", timeout=60)).get("devices") or []

    async def discover(self, ip: str, timeout_s: int = 20) -> list[dict[str, Any]]:
        found = await self.request(
            "POST", "/v1/device/discover/", {"timeout_seconds": timeout_s, "printer": ip}, timeout=timeout_s + 40
        )
        return found.get("devices") or []

    async def open_scene(self, file: str) -> dict[str, Any]:
        """Open a .form file; return its (first) scene's state plus ``scene_count``.

        A .form file can hold several print jobs, each opened as its own scene. All
        but the first are closed right away; ``scene_count`` tells the caller.
        """
        opened = await self.operation("/v1/scene/open/", {"file": file}, timeout=600)
        scene_ids = [s.get("scene_id") for s in opened.get("scenes") or [] if s.get("scene_id")]
        if not scene_ids:
            raise PreFormError(f"{file.rsplit('/', 1)[-1]} holds no print job")
        for extra in scene_ids[1:]:
            await self.close_scene(extra)
        try:
            scene = await self.request("POST", "/v1/scene/get/", {"scene_id": scene_ids[0]})
        except PreFormError:
            await self.close_scene(scene_ids[0])
            raise
        scene.setdefault("id", scene_ids[0])
        scene["scene_count"] = len(scene_ids)
        return scene

    async def close_scene(self, scene_id: str) -> None:
        try:
            await self.request("DELETE", "/v1/scene/delete/", {"scene_id": scene_id}, timeout=60)
        except PreFormError as err:
            _LOGGER.warning("Could not close PreFormServer scene %s: %s", scene_id, err)

    async def render(self, scene_id: str, file: str, size_px: int = 512) -> None:
        await self.operation("/v1/scene/render/", {"scene_id": scene_id, "file": file, "image_size_px": size_px}, timeout=300)

    async def print_time(self, scene_id: str) -> dict[str, Any]:
        """The full calculation works for every machine; the fast estimate (fallback) not for Form 4."""
        try:
            return await self.operation("/v1/scene/calculate-print-time/", {"scene_id": scene_id}, timeout=900)
        except PreFormUnavailable:
            raise
        except PreFormError as err:
            _LOGGER.debug("calculate-print-time failed, trying the estimate: %s", err)
        return await self.request("POST", "/v1/scene/estimate-print-time/", {"scene_id": scene_id}, timeout=600)

    async def print_scene(self, scene_id: str, printer: str, job_name: str) -> dict[str, Any]:
        return await self.operation(
            "/v1/scene/print/", {"scene_id": scene_id, "printer": printer, "job_name": job_name}, timeout=1800
        )


def _json(raw: bytes) -> dict[str, Any]:
    if not raw:
        return {}
    data = json.loads(raw)
    return data if isinstance(data, dict) else {"result": data}
