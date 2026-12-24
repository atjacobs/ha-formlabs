"""Services: print from the queue or history, manage files and history."""
from __future__ import annotations

import re
import shutil
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, device_registry as dr

from .const import DOMAIN, FOLDER_ARCHIVE, FOLDER_QUEUE
from .coordinator import FormlabsCoordinator

ATTR_DEVICE_ID = "device_id"
ATTR_FILE = "file"
ATTR_FOLDER = "folder"
ATTR_TO = "to"
ATTR_JOB_NAME = "job_name"
ATTR_KEEP = "keep_in_queue"
ATTR_HISTORY_ID = "history_id"
ATTR_ALL = "all"
ATTR_UPLOAD = "upload"

FOLDER = vol.In([FOLDER_QUEUE, FOLDER_ARCHIVE])
BASE = {vol.Required(ATTR_DEVICE_ID): cv.string}

SCHEMAS = {
    "print_job": vol.Schema({
        **BASE,
        vol.Required(ATTR_FILE): cv.string,
        vol.Optional(ATTR_FOLDER, default=FOLDER_QUEUE): FOLDER,
        vol.Optional(ATTR_JOB_NAME): cv.string,
        vol.Optional(ATTR_KEEP): cv.boolean,
    }),
    "reprint": vol.Schema({
        **BASE,
        vol.Required(ATTR_HISTORY_ID): cv.string,
        vol.Optional(ATTR_JOB_NAME): cv.string,
    }),
    "print_next": vol.Schema(BASE),
    "delete_file": vol.Schema({
        **BASE,
        vol.Required(ATTR_FILE): cv.string,
        vol.Optional(ATTR_FOLDER, default=FOLDER_QUEUE): FOLDER,
    }),
    "move_file": vol.Schema({
        **BASE,
        vol.Required(ATTR_FILE): cv.string,
        vol.Required(ATTR_FOLDER): FOLDER,
        vol.Required(ATTR_TO): FOLDER,
    }),
    "remove_history": vol.Schema({
        **BASE,
        vol.Optional(ATTR_HISTORY_ID): cv.string,
        vol.Optional(ATTR_ALL, default=False): cv.boolean,
    }),
    "add_file": vol.Schema({
        **BASE,
        vol.Required(ATTR_UPLOAD): cv.string,
        vol.Optional(ATTR_FOLDER, default=FOLDER_QUEUE): FOLDER,
    }),
    "refresh_queue": vol.Schema(BASE),
    "preheat": vol.Schema(BASE),
}


def coordinator_for_device(hass: HomeAssistant, device_id: str) -> FormlabsCoordinator:
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        raise ServiceValidationError(f"Unknown device {device_id}")
    # HA 2026.11+ gives a device one config_entry_id; older releases a set.
    entry_ids = [device.config_entry_id] if hasattr(device, "config_entry_id") else list(device.config_entries)
    for entry_id in entry_ids:
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry and entry.domain == DOMAIN and entry.state is ConfigEntryState.LOADED:
            return entry.runtime_data
    raise ServiceValidationError(f"{device.name} is not a loaded Formlabs printer")


def coordinator_for_entry(hass: HomeAssistant, entry_id: str) -> FormlabsCoordinator:
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(f"Unknown or unloaded Formlabs entry {entry_id}")
    return entry.runtime_data


async def async_add_uploaded_file(
    hass: HomeAssistant, coordinator: FormlabsCoordinator, file_id: str, folder: str
) -> dict[str, Any]:
    """Move a file sent to Home Assistant's /api/file_upload into the job library."""
    from homeassistant.components.file_upload import process_uploaded_file

    library = coordinator.library
    if library is None:
        raise HomeAssistantError("The job library is not available")
    incoming = library.root / ".incoming"

    def take() -> tuple[Path, str]:
        with process_uploaded_file(hass, file_id) as source:
            incoming.mkdir(parents=True, exist_ok=True)
            spool = incoming / f"{uuid.uuid4().hex}.part"
            shutil.move(source, spool)
            return spool, source.name

    try:
        spool, name = await hass.async_add_executor_job(take)
    except ValueError as err:
        raise ServiceValidationError(f"No uploaded file {file_id}") from err
    if re.search(r"%[0-9A-Fa-f]{2}", name):  # some clients percent-encode the multipart file name
        name = unquote(name)
    try:
        return await library.async_add(spool, name, folder)
    except (HomeAssistantError, OSError) as err:
        raise HomeAssistantError(f"Could not add {name}: {err}") from err
    finally:
        await hass.async_add_executor_job(lambda: spool.unlink(missing_ok=True))


def async_register_services(hass: HomeAssistant) -> None:
    async def handle(call: ServiceCall) -> ServiceResponse:
        coordinator = coordinator_for_device(hass, call.data[ATTR_DEVICE_ID])
        data = call.data
        result: dict[str, Any] | None = None
        match call.service:
            case "print_job":
                result = await coordinator.async_print_file(
                    data[ATTR_FOLDER], data[ATTR_FILE], data.get(ATTR_JOB_NAME), data.get(ATTR_KEEP)
                )
            case "reprint":
                result = await coordinator.async_print_history(data[ATTR_HISTORY_ID], data.get(ATTR_JOB_NAME))
            case "print_next":
                result = await coordinator.async_print_next()
            case "delete_file":
                await coordinator.async_delete_file(data[ATTR_FOLDER], data[ATTR_FILE])
            case "move_file":
                await coordinator.async_move_file(data[ATTR_FOLDER], data[ATTR_FILE], data[ATTR_TO])
            case "remove_history":
                if not data[ATTR_ALL] and not data.get(ATTR_HISTORY_ID):
                    raise ServiceValidationError("Give history_id, or all: true to clear the history")
                await coordinator.async_remove_history(None if data[ATTR_ALL] else data[ATTR_HISTORY_ID])
            case "add_file":
                result = await async_add_uploaded_file(hass, coordinator, data[ATTR_UPLOAD], data[ATTR_FOLDER])
            case "refresh_queue":
                await coordinator.async_refresh_queue()
            case "preheat":
                await coordinator.async_preheat()
        return result if call.return_response else None

    for name, schema in SCHEMAS.items():
        response = SupportsResponse.OPTIONAL if name in ("print_job", "reprint", "print_next", "add_file") else SupportsResponse.NONE
        hass.services.async_register(DOMAIN, name, handle, schema=schema, supports_response=response)
