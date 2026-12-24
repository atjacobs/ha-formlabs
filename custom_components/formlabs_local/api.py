"""Websocket commands and HTTP views used by the cards."""
from __future__ import annotations

import os
import uuid
from http import HTTPStatus
from typing import Any
from urllib.parse import quote

import voluptuous as vol
from aiohttp import web

from homeassistant.components import websocket_api
from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.util import dt as dt_util

from .const import DOMAIN, FOLDER_ARCHIVE, FOLDER_QUEUE, SIGNAL_JOBS_UPDATED, material_name
from .coordinator import FormlabsCoordinator
from .library import LibraryError
from .services import async_add_uploaded_file, coordinator_for_device

MAX_UPLOAD = 1024 * 1024 * 1024


def _thumb_url(entry_id: str, kind: str, key: str) -> str:
    return f"/api/{DOMAIN}/{entry_id}/thumbnail/{kind}/{quote(key, safe='')}"


def jobs_payload(coordinator: FormlabsCoordinator) -> dict[str, Any]:
    entry_id = coordinator.config_entry.entry_id

    def file_item(item: dict[str, Any]) -> dict[str, Any]:
        meta = item.get("meta") or {}
        return {
            **item,
            "title": item["name"][:-5] if item["name"].lower().endswith(".form") else item["name"],
            "material": material_name(meta.get("material_code")),
            "thumbnail": _thumb_url(entry_id, item["folder"], item["name"]),
        }

    history = []
    for job in coordinator.history:
        history.append({
            **job,
            "material": material_name(job.get("material_code")),
            "thumbnail": _thumb_url(entry_id, "job", job["id"]) if job.get("has_thumbnail") else None,
            "can_reprint": coordinator.can_print and coordinator.has_file(job.get("file")),
        })
    current = coordinator.current_job()
    if current and current.get("has_thumbnail"):
        current["thumbnail"] = _thumb_url(entry_id, "job", current["id"])
    sent = coordinator.tracker.pending_job(dt_util.utcnow())
    pending = None
    if sent:
        file = sent.get("file") or {}
        pending = {
            "name": sent.get("job_name"),
            "sent": sent.get("at"),
            "file": file or None,
            "material": material_name(sent.get("material_code")),
            "print_time_s": sent.get("print_time_s"),
            "thumbnail": _thumb_url(entry_id, file["folder"], file["name"]) if file.get("name") else None,
        }
    status = coordinator.data
    return {
        "entry_id": entry_id,
        "device_id": coordinator._device_id(),  # noqa: SLF001
        "printer": coordinator.alias,
        "model": coordinator.model,
        "serial": coordinator.serial,
        "state": status.state if status else None,
        "activity": status.activity if status else [],
        "tank_material_code": status.tank_material if status else None,
        "tank_material": material_name(status.tank_material) if status else None,
        "pending": pending,
        "can_print": coordinator.can_print,
        "library_error": coordinator.library_error,
        "current": current,
        "queue": [file_item(f) for f in coordinator.queue],
        "archive": [file_item(f) for f in coordinator.archive],
        "history": history,
    }


def _resolve(hass: HomeAssistant, msg: dict[str, Any]) -> FormlabsCoordinator:
    if msg.get("device_id"):
        return coordinator_for_device(hass, msg["device_id"])
    entries = [e for e in hass.config_entries.async_entries(DOMAIN) if e.state is ConfigEntryState.LOADED]
    if msg.get("entry_id"):
        entries = [e for e in entries if e.entry_id == msg["entry_id"]]
    if not entries:
        raise HomeAssistantError("No loaded Formlabs printer")
    return entries[0].runtime_data


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/jobs",
    vol.Optional("device_id"): str,
    vol.Optional("entry_id"): str,
})
@websocket_api.async_response
async def ws_jobs(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    try:
        coordinator = _resolve(hass, msg)
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return
    connection.send_result(msg["id"], jobs_payload(coordinator))


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/subscribe_jobs",
    vol.Optional("device_id"): str,
    vol.Optional("entry_id"): str,
})
@callback
def ws_subscribe_jobs(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    try:
        coordinator = _resolve(hass, msg)
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return

    @callback
    def forward() -> None:
        connection.send_message(websocket_api.event_message(msg["id"], jobs_payload(coordinator)))

    unsub_signal = async_dispatcher_connect(
        hass, SIGNAL_JOBS_UPDATED.format(coordinator.config_entry.entry_id), forward
    )
    # Progress and state changes arrive with each poll; send the current job along.
    last: dict[str, Any] = {}

    @callback
    def on_update() -> None:
        job = coordinator.tracker.job
        status = coordinator.data
        # Only send when something the lists show changed, not on every progress tick.
        key = {"current": (job.id, job.has_thumbnail, job.name) if job else None,
               "state": status.state if status else None,
               "activity": status.activity if status else None,
               "tank": status.tank_material if status else None,
               "pending": bool(coordinator.tracker.pending_job(dt_util.utcnow()))}
        if key != last:
            last.clear()
            last.update(key)
            forward()

    unsub_update = coordinator.async_add_listener(on_update)

    @callback
    def unsubscribe() -> None:
        unsub_signal()
        unsub_update()

    connection.subscriptions[msg["id"]] = unsubscribe
    connection.send_result(msg["id"])
    forward()


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/printers"})
@callback
def ws_printers(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    result = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is not ConfigEntryState.LOADED:
            continue
        coordinator: FormlabsCoordinator = entry.runtime_data
        result.append({
            "entry_id": entry.entry_id,
            "device_id": coordinator._device_id(),  # noqa: SLF001
            "name": coordinator.alias,
            "model": coordinator.model,
            "serial": coordinator.serial,
            "can_print": coordinator.can_print,
        })
    connection.send_result(msg["id"], result)


def _coordinator(hass: HomeAssistant, entry_id: str) -> FormlabsCoordinator:
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        raise web.HTTPNotFound()
    return entry.runtime_data


class ThumbnailView(HomeAssistantView):
    """Thumbnails of queued, archived, current and past jobs."""

    url = f"/api/{DOMAIN}/{{entry_id}}/thumbnail/{{kind}}/{{key}}"
    name = f"api:{DOMAIN}:thumbnail"

    async def get(self, request: web.Request, entry_id: str, kind: str, key: str) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        coordinator = _coordinator(hass, entry_id)
        if kind == "job":
            data = await coordinator.async_job_thumbnail(key)
        elif kind in (FOLDER_QUEUE, FOLDER_ARCHIVE):
            data = await coordinator.async_file_thumbnail(kind, key)
        else:
            raise web.HTTPNotFound()
        if not data:
            raise web.HTTPNotFound()
        return web.Response(body=data, content_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


class UploadView(HomeAssistantView):
    """Add a .form file to the job library: POST the raw file, ?name=part.form.

    For files over the 100 MB that Home Assistant's file_upload takes; the cards use
    file_upload (then the add_file action) for anything smaller.
    """

    url = f"/api/{DOMAIN}/{{entry_id}}/upload"
    name = f"api:{DOMAIN}:upload"

    async def post(self, request: web.Request, entry_id: str) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        coordinator = _coordinator(hass, entry_id)
        library = coordinator.library
        name = os.path.basename(request.query.get("name", ""))
        folder = request.query.get("folder", FOLDER_QUEUE)
        if library is None:
            return self.json_message("job library unavailable", HTTPStatus.SERVICE_UNAVAILABLE)
        if not name.lower().endswith(".form") or folder not in (FOLDER_QUEUE, FOLDER_ARCHIVE):
            return self.json_message("name must end in .form", HTTPStatus.BAD_REQUEST)

        # Spool into the library folder itself, so adding it is a rename.
        incoming = library.root / ".incoming"
        spool_path = incoming / f"{uuid.uuid4().hex}.part"

        def open_spool():
            incoming.mkdir(parents=True, exist_ok=True)
            return spool_path.open("wb")

        spool = await hass.async_add_executor_job(open_spool)
        try:
            size = 0
            try:
                async for chunk in request.content.iter_chunked(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_UPLOAD:
                        return self.json_message("file too large", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                    await hass.async_add_executor_job(spool.write, chunk)
            finally:
                await hass.async_add_executor_job(spool.close)
            if size == 0:
                return self.json_message("empty upload", HTTPStatus.BAD_REQUEST)
            try:
                result = await library.async_add(spool_path, name, folder)
            except (LibraryError, OSError) as err:
                return self.json_message(str(err), HTTPStatus.BAD_REQUEST)
        finally:
            await hass.async_add_executor_job(lambda: spool_path.unlink(missing_ok=True))
        return self.json(result)


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/add_file",
    vol.Required("file_id"): str,
    vol.Optional("folder", default=FOLDER_QUEUE): vol.In([FOLDER_QUEUE, FOLDER_ARCHIVE]),
    vol.Optional("device_id"): str,
    vol.Optional("entry_id"): str,
})
@websocket_api.async_response
async def ws_add_file(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Move a file uploaded with /api/file_upload into the job library."""
    try:
        coordinator = _resolve(hass, msg)
        result = await async_add_uploaded_file(hass, coordinator, msg["file_id"], msg["folder"])
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "add_failed", str(err))
        return
    connection.send_result(msg["id"], result)


@callback
def async_register_api(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_jobs)
    websocket_api.async_register_command(hass, ws_subscribe_jobs)
    websocket_api.async_register_command(hass, ws_printers)
    websocket_api.async_register_command(hass, ws_add_file)
    hass.http.register_view(ThumbnailView())
    hass.http.register_view(UploadView())
