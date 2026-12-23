"""Polls the printer, tracks jobs and history, and talks to the bridge."""
from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .bridge import BridgeClient, BridgeError
from .const import (
    CONF_ARCHIVE_PRINTED,
    CONF_BRIDGE_TOKEN,
    CONF_BRIDGE_URL,
    CONF_HISTORY_SIZE,
    CONF_SCAN_INTERVAL,
    DEFAULT_ARCHIVE_PRINTED,
    DEFAULT_HISTORY_SIZE,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    EVENT_NAME,
    FOLDER_ARCHIVE,
    FOLDER_QUEUE,
    MANUFACTURER,
    QUEUE_REFRESH,
    SIGNAL_JOBS_UPDATED,
    material_name,
)
from .protocol import FormlabsConnectionError, FormlabsPrinterClient, FormlabsProtocolError
from .state import Event, Job, JobTracker, PrinterStatus, find_reasons, parse_status

_LOGGER = logging.getLogger(__name__)

MACHINE_MODELS = {
    "FORM-4-0": "Form 4",
    "FRML-4-0": "Form 4L",
    "FRBL-4-0": "Form 4BL",
    "FORM-3-0": "Form 3",
    "FORM-3-1": "Form 3+",
    "FRML-3-0": "Form 3L",
    "FORM-2-0": "Form 2",
}
OFFLINE_AFTER = 3  # failed polls in a row
STORE_VERSION = 1

type FormlabsConfigEntry = ConfigEntry["FormlabsCoordinator"]


class FormlabsCoordinator(DataUpdateCoordinator[PrinterStatus]):
    """One printer."""

    config_entry: FormlabsConfigEntry

    def __init__(self, hass: HomeAssistant, entry: FormlabsConfigEntry, info: dict[str, Any]) -> None:
        interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=f"{DOMAIN} {entry.data[CONF_HOST]}",
            update_interval=timedelta(seconds=interval), always_update=True,
        )
        self.host: str = entry.data[CONF_HOST]
        self.client = FormlabsPrinterClient(self.host)
        self.camera_client = FormlabsPrinterClient(self.host, timeout=20)
        self.info = info
        printer = info.get("printer") or {}
        self.serial: str = printer.get("Serial") or entry.unique_id or self.host
        self.alias: str = printer.get("DeviceAlias") or self.serial
        self.machine_type: str | None = printer.get("MachineTypeId")
        self.model = MACHINE_MODELS.get(self.machine_type or "", self.machine_type or "Formlabs printer")
        self.firmware: str | None = ((info.get("version") or {}).get("build") or {}).get("name")
        self.capabilities: list[str] = list(info.get("capabilities") or [])

        bridge_url = entry.options.get(CONF_BRIDGE_URL, entry.data.get(CONF_BRIDGE_URL))
        bridge_token = entry.options.get(CONF_BRIDGE_TOKEN, entry.data.get(CONF_BRIDGE_TOKEN))
        self.bridge: BridgeClient | None = (
            BridgeClient(async_get_clientsession(hass), bridge_url, bridge_token or "") if bridge_url else None
        )
        self.bridge_error: str | None = None
        self.queue: list[dict[str, Any]] = []
        self.archive: list[dict[str, Any]] = []

        self.tracker = JobTracker()
        self.history: list[dict[str, Any]] = []
        self._store: Store[dict[str, Any]] = Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self.thumb_dir = Path(hass.config.path(".storage", DOMAIN, entry.entry_id))
        self._failures = 0
        self._unsupported: set[int] = set()
        # Raw statuses seen while a print was aborting or in error, kept with the job.
        self._end_statuses: list[dict[str, Any]] = []
        self.last_end_statuses: list[dict[str, Any]] = []
        self._event_listeners: list[Callable[[Event], None]] = []
        self._unsub_queue: CALLBACK_TYPE | None = None
        self.last_event: Event | None = None
        self._thumb_cache: dict[tuple[str, str, float], bytes] = {}
        self._pending_thumb: bytes | None = None

    # -- setup / teardown ---------------------------------------------------------------
    async def async_setup(self) -> None:
        stored = await self._store.async_load() or {}
        self.history = [j for j in stored.get("history", []) if isinstance(j, dict)]
        self.tracker.load(stored.get("tracker"))
        await self.hass.async_add_executor_job(lambda: self.thumb_dir.mkdir(parents=True, exist_ok=True))
        if self.bridge:
            await self.async_refresh_queue()
            self._unsub_queue = async_track_time_interval(
                self.hass, self._async_queue_tick, QUEUE_REFRESH, name=f"{DOMAIN} queue"
            )

    async def async_shutdown(self) -> None:
        if self._unsub_queue:
            self._unsub_queue()
            self._unsub_queue = None
        await self._async_save()
        await self.client.close()
        await self.camera_client.close()
        await super().async_shutdown()

    @property
    def device_info(self) -> dr.DeviceInfo:
        return dr.DeviceInfo(
            identifiers={(DOMAIN, self.serial)},
            name=self.alias,
            manufacturer=MANUFACTURER,
            model=self.model,
            model_id=self.machine_type,
            serial_number=self.serial,
            sw_version=self.firmware,
            configuration_url=None,
        )

    # -- polling --------------------------------------------------------------------------
    async def _async_update_data(self) -> PrinterStatus:
        try:
            v1 = await self.client.get_status(1)
            v3 = await self._optional_status(3)
            v4 = await self._optional_status(4)
            status = parse_status(v1, v3, v4)
            self._failures = 0
        except FormlabsProtocolError as err:
            self._failures += 1
            _LOGGER.debug("status poll %s failed (%s in a row): %s", self.host, self._failures, err)
            if self.data is not None and self._failures < OFFLINE_AFTER:
                return self.data
            status = PrinterStatus(online=False, state="offline")
        self._process(status)
        return status

    async def _optional_status(self, version: int) -> dict[str, Any] | None:
        if version in self._unsupported:
            return None
        try:
            return await self.client.get_status(version)
        except FormlabsConnectionError:
            raise
        except FormlabsProtocolError as err:  # this firmware has no such version
            _LOGGER.debug("%s: GET_STATUS v%s not supported: %s", self.host, version, err)
            self._unsupported.add(version)
            return None

    def _process(self, status: PrinterStatus) -> None:
        prev_state = self.tracker.prev_state
        events = self.tracker.feed(status, dt_util.utcnow())
        if status.online and prev_state != status.state:
            _LOGGER.debug("%s: %s -> %s; raw v4 %s", self.alias, prev_state, status.state, status.raw.get("v4"))
        if status.online and status.state in ("aborting", "error"):
            snap = {"at": dt_util.utcnow().isoformat(), "state": status.state, **status.raw}
            if not self._end_statuses or {k: v for k, v in snap.items() if k != "at"} != {
                k: v for k, v in self._end_statuses[-1].items() if k != "at"
            }:
                self._end_statuses = [*self._end_statuses, snap][-5:]
                _LOGGER.info("%s: printer is %s; full status: %s", self.alias, status.state, snap)
        changed = bool(events) or prev_state != self.tracker.prev_state
        for event in events:
            self._handle_event(event, status)
        if changed:
            self.hass.async_create_task(self._async_save(), eager_start=False)

    def _handle_event(self, event: Event, status: PrinterStatus) -> None:
        data = dict(event.data)
        finished = data.pop("finished_job", None)
        if finished and event.type in ("print_canceled", "print_failed"):
            ends = self._end_statuses
            reasons = list(dict.fromkeys(r for snap in ends for r in find_reasons(snap)))
            finished["end_status"] = ends
            if reasons:
                data["reason"] = "; ".join(reasons)
                finished["error"] = finished.get("error") or data["reason"]
            if ends:
                self.last_end_statuses = ends
        if finished or event.type == "print_started":
            self._end_statuses = []
        if finished:
            self._add_history(finished)
        if event.type == "print_started" and self.tracker.job:
            job = self.tracker.job
            pending, self._pending_thumb = self._pending_thumb, None
            if pending and job.source == "home_assistant":
                # Thumbnail fetched when the job was sent: store it now so the event can link it.
                job.has_thumbnail = True
                self.hass.async_add_executor_job(self.thumb_path(job.id).write_bytes, pending)
            else:
                self.hass.async_create_task(self._async_attach_thumbnail(job))
        payload = {
            "type": event.type,
            "device_id": self._device_id(),
            "entry_id": self.config_entry.entry_id,
            "printer": self.alias,
            "serial": self.serial,
            **data,
        }
        job = self.tracker.job if self.tracker.job else (Job.from_dict(finished) if finished else None)
        if job:
            payload.setdefault("material", material_name(job.material_code))
            if job.has_thumbnail:
                payload["thumbnail"] = f"/api/{DOMAIN}/{self.config_entry.entry_id}/thumbnail/job/{job.id}"
        self.last_event = Event(event.type, payload)
        _LOGGER.info("%s: %s %s", self.alias, event.type, {k: v for k, v in payload.items() if k != "issue"})
        self.hass.bus.async_fire(EVENT_NAME, payload)
        for listener in list(self._event_listeners):
            listener(self.last_event)
        if finished or event.type == "print_started":
            self._signal_jobs()

    def _device_id(self) -> str | None:
        registry = dr.async_get(self.hass)
        identifier = (DOMAIN, self.serial)
        if hasattr(registry, "async_get_device_by_identifier"):  # HA 2026.11+
            device = registry.async_get_device_by_identifier(identifier, self.config_entry.entry_id)
        else:
            device = registry.async_get_device(identifiers={identifier})
        return device.id if device else None

    @callback
    def async_add_event_listener(self, listener: Callable[[Event], None]) -> CALLBACK_TYPE:
        self._event_listeners.append(listener)

        @callback
        def remove() -> None:
            self._event_listeners.remove(listener)

        return remove

    # -- history -----------------------------------------------------------------------------
    def _add_history(self, job: dict[str, Any]) -> None:
        self.history.insert(0, job)
        limit = self.config_entry.options.get(CONF_HISTORY_SIZE, DEFAULT_HISTORY_SIZE)
        dropped, self.history = self.history[limit:], self.history[:limit]
        for old in dropped:
            self.hass.async_add_executor_job(self._remove_thumb, old.get("id"))

    def _remove_thumb(self, job_id: str | None) -> None:
        if job_id:
            try:
                os.remove(self.thumb_dir / f"{job_id}.png")
            except OSError:
                pass

    async def async_remove_history(self, job_id: str | None) -> None:
        """Remove one history entry, or all of them when job_id is None."""
        removed = [j for j in self.history if job_id is None or j.get("id") == job_id]
        if job_id is not None and not removed:
            raise HomeAssistantError(f"No history entry {job_id}")
        self.history = [j for j in self.history if j not in removed]
        for job in removed:
            await self.hass.async_add_executor_job(self._remove_thumb, job.get("id"))
        await self._async_save()
        self._signal_jobs()

    def history_entry(self, job_id: str) -> dict[str, Any] | None:
        return next((j for j in self.history if j.get("id") == job_id), None)

    async def _async_save(self) -> None:
        await self._store.async_save({"history": self.history, "tracker": self.tracker.to_dict()})

    def _signal_jobs(self) -> None:
        async_dispatcher_send(self.hass, SIGNAL_JOBS_UPDATED.format(self.config_entry.entry_id))

    # -- thumbnails ---------------------------------------------------------------------------
    def thumb_path(self, job_id: str) -> Path:
        return self.thumb_dir / f"{job_id}.png"

    async def async_job_thumbnail(self, job_id: str) -> bytes | None:
        path = self.thumb_path(job_id)

        def read() -> bytes | None:
            try:
                return path.read_bytes()
            except OSError:
                return None

        return await self.hass.async_add_executor_job(read)

    async def async_file_thumbnail(self, folder: str, name: str) -> bytes | None:
        if not self.bridge:
            return None
        entry = next((f for f in self._files(folder) if f["name"] == name), None)
        key = (folder, name, entry["modified"] if entry else 0.0)
        if key in self._thumb_cache:
            return self._thumb_cache[key]
        try:
            data = await self.bridge.thumbnail(folder, name)
        except BridgeError:
            return None
        if len(self._thumb_cache) > 200:
            self._thumb_cache.clear()
        self._thumb_cache[key] = data
        return data

    async def _async_attach_thumbnail(self, job: Job) -> None:
        """Give a newly started job a thumbnail, from the file it was printed from if known."""
        if not self.bridge:
            return
        file = job.file
        if not file:
            # Started at the printer or from PreForm: look for a file with the job's name.
            await self.async_refresh_queue()
            wanted = job.name.lower()
            for folder in (FOLDER_QUEUE, FOLDER_ARCHIVE):
                match = next((f for f in self._files(folder) if f["name"][:-5].lower() == wanted), None)
                if match:
                    file = {"folder": folder, "name": match["name"]}
                    break
        if not file:
            return
        data = await self.async_file_thumbnail(file["folder"], file["name"])
        if not data:
            return
        await self.hass.async_add_executor_job(self.thumb_path(job.id).write_bytes, data)
        if self.tracker.job and self.tracker.job.id == job.id:
            self.tracker.job.has_thumbnail = True
            self.tracker.job.file = self.tracker.job.file or file
            await self._async_save()
            self.async_update_listeners()
            self._signal_jobs()

    # -- queue ------------------------------------------------------------------------------
    def _files(self, folder: str) -> list[dict[str, Any]]:
        return self.queue if folder == FOLDER_QUEUE else self.archive

    async def _async_queue_tick(self, _now: datetime) -> None:
        await self.async_refresh_queue()

    async def async_refresh_queue(self) -> None:
        if not self.bridge:
            return
        try:
            queue, archive = await asyncio.gather(
                self.bridge.list_files(FOLDER_QUEUE), self.bridge.list_files(FOLDER_ARCHIVE)
            )
        except BridgeError as err:
            if self.bridge_error != str(err):
                _LOGGER.warning("Formlabs bridge: %s", err)
            self.bridge_error = str(err)
            self.async_update_listeners()
            return
        changed = queue != self.queue or archive != self.archive or self.bridge_error is not None
        self.queue, self.archive, self.bridge_error = queue, archive, None
        if changed:
            self.async_update_listeners()
            self._signal_jobs()

    def _require_bridge(self) -> BridgeClient:
        if not self.bridge:
            raise HomeAssistantError("Configure the formlabs-bridge URL in the integration options to manage jobs")
        return self.bridge

    async def async_print_file(
        self, folder: str, name: str, job_name: str | None = None, keep: bool | None = None
    ) -> dict[str, Any]:
        bridge = self._require_bridge()
        if keep is None:
            archive = self.config_entry.options.get(CONF_ARCHIVE_PRINTED, DEFAULT_ARCHIVE_PRINTED)
        else:
            archive = not keep
        archive = archive and folder == FOLDER_QUEUE
        listing = next((f for f in self._files(folder) if f["name"] == name), None)
        meta = (listing or {}).get("meta") or {}
        thumb = await self.async_file_thumbnail(folder, name)
        try:
            result = await bridge.print_file(folder, name, self.serial, job_name or name[:-5], archive)
        except BridgeError as err:
            raise HomeAssistantError(f"Could not print {name}: {err}") from err
        file = result.get("moved_to") or {"folder": folder, "name": name}
        self._pending_thumb = thumb
        self.tracker.expect(
            dt_util.utcnow(),
            job_name=result.get("job_name") or job_name or name[:-5],
            job_id=result.get("job_id"),
            file=file,
            has_thumbnail=False,
            material_code=result.get("material_code") or meta.get("material_code"),
            layer_count=result.get("layer_count") or meta.get("layer_count"),
            print_time_s=meta.get("print_time_s"),
        )
        await self._async_save()
        await self.async_refresh_queue()
        await self.async_request_refresh()
        return result

    async def async_print_history(self, job_id: str, job_name: str | None = None) -> dict[str, Any]:
        job = self.history_entry(job_id)
        if not job:
            raise HomeAssistantError(f"No history entry {job_id}")
        file = job.get("file")
        if not file:
            raise HomeAssistantError(f"{job.get('name')} was not started from a file the bridge has; it cannot be reprinted")
        if not any(f["name"] == file["name"] for f in self._files(file["folder"])):
            raise HomeAssistantError(f"{file['folder']}/{file['name']} is no longer on the bridge")
        return await self.async_print_file(file["folder"], file["name"], job_name or job.get("name"), keep=True)

    async def async_print_next(self) -> dict[str, Any]:
        await self.async_refresh_queue()
        if not self.queue:
            raise HomeAssistantError("The queue is empty")
        return await self.async_print_file(FOLDER_QUEUE, self.queue[0]["name"])

    async def async_upload(self, folder: str, name: str, data: Any) -> dict[str, Any]:
        bridge = self._require_bridge()
        try:
            result = await bridge.upload(folder, name, data)
        except BridgeError as err:
            raise HomeAssistantError(f"Upload failed: {err}") from err
        await self.async_refresh_queue()
        return result

    async def async_delete_file(self, folder: str, name: str) -> None:
        try:
            await self._require_bridge().delete(folder, name)
        except BridgeError as err:
            raise HomeAssistantError(f"Could not delete {name}: {err}") from err
        await self.async_refresh_queue()

    async def async_move_file(self, folder: str, name: str, to: str) -> None:
        try:
            await self._require_bridge().move(folder, name, to)
        except BridgeError as err:
            raise HomeAssistantError(f"Could not move {name}: {err}") from err
        await self.async_refresh_queue()

    # -- preheat ---------------------------------------------------------------------------
    PREHEAT_ERRORS = {
        "IDLE_ROUTINE_PRECONDITION": "The printer declined to preheat right now. Check its screen for a warning "
        "(for example tank debris) and that a tank with resin is in place.",
        "IDLE_ROUTINE_NOT_IDLE": "The printer is busy; it can only preheat while idle.",
        "IDLE_ROUTINE_NOT_FOUND": "This printer's firmware has no preheat routine.",
    }

    async def async_preheat(self) -> None:
        """Ask the printer to warm its resin (the routine PreForm starts before a print)."""
        try:
            await self.client.call("START_IDLE_ROUTINE", {"routineName": "PreheatPrinter"})
        except FormlabsProtocolError as err:
            reason = next((msg for code, msg in self.PREHEAT_ERRORS.items() if code in str(err)), str(err))
            raise HomeAssistantError(reason) from err
        _LOGGER.info("%s: preheat started", self.alias)
        await self.async_request_refresh()

    # -- camera ----------------------------------------------------------------------------
    async def async_snapshot(self) -> bytes:
        return await self.camera_client.get_snapshot()

    # -- what the cards and websocket get ----------------------------------------------------
    def current_job(self) -> dict[str, Any] | None:
        job = self.tracker.job
        if not job:
            return None
        data = job.as_dict()
        status = self.data
        if status and status.online:
            if status.remaining_ms is not None:
                data["remaining_s"] = round(status.remaining_ms / 1000)
            data["state"] = status.state
        data["material"] = material_name(job.material_code)
        return data
