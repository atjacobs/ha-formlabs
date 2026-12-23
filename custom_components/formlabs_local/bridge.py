"""Client for formlabs-bridge (see bridge/ in the repository)."""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

import aiohttp


class BridgeError(Exception):
    """The bridge refused or could not be reached."""


class BridgeClient:
    def __init__(self, session: aiohttp.ClientSession, url: str, token: str) -> None:
        self._session = session
        self.url = url.rstrip("/")
        self._token = token

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"}

    async def _request(
        self, method: str, path: str, *, json: Any = None, data: Any = None,
        timeout: float = 30, raw: bool = False, content_type: str | None = None,
    ) -> Any:
        # One connection per call: a pooled keep-alive socket the bridge already
        # closed would fail the next request (a print) with "server disconnected".
        headers = {**self._headers(), "Connection": "close"}
        if content_type:
            headers["Content-Type"] = content_type
        try:
            async with self._session.request(
                method, self.url + path, json=json, data=data, headers=headers,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                if resp.status >= 400:
                    try:
                        message = (await resp.json(content_type=None)).get("error")
                    except (aiohttp.ContentTypeError, ValueError, AttributeError):
                        message = None
                    raise BridgeError(message or f"HTTP {resp.status} from bridge")
                if raw:
                    return await resp.read()
                return await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise BridgeError(f"bridge unreachable: {err or type(err).__name__}") from err

    @staticmethod
    def _file(folder: str, name: str) -> str:
        return f"/api/files/{quote(folder, safe='')}/{quote(name, safe='')}"

    async def info(self) -> dict[str, Any]:
        return await self._request("GET", "/api/info", timeout=15)

    async def list_files(self, folder: str) -> list[dict[str, Any]]:
        return await self._request("GET", f"/api/files/{quote(folder, safe='')}")

    async def thumbnail(self, folder: str, name: str) -> bytes:
        # May render the file in PreFormServer when it carries no thumbnail.
        return await self._request("GET", self._file(folder, name) + "/thumbnail", raw=True, timeout=180)

    async def upload(self, folder: str, name: str, data: Any) -> dict[str, Any]:
        return await self._request(
            "PUT", self._file(folder, name), data=data, timeout=600, content_type="application/octet-stream"
        )

    async def delete(self, folder: str, name: str) -> dict[str, Any]:
        return await self._request("DELETE", self._file(folder, name))

    async def move(self, folder: str, name: str, to: str) -> dict[str, Any]:
        return await self._request("POST", self._file(folder, name) + "/move", json={"to": to})

    async def print_file(
        self, folder: str, name: str, printer: str, job_name: str | None, archive: bool
    ) -> dict[str, Any]:
        return await self._request(
            "POST", "/api/print",
            json={"folder": folder, "name": name, "printer": printer, "job_name": job_name, "archive": archive},
            timeout=1800,
        )
