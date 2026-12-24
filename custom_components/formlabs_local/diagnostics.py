"""Diagnostics: raw status packets help map new firmware fields."""
from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .coordinator import FormlabsConfigEntry

TO_REDACT = {"printerID", "FactoryMACAddress"}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: FormlabsConfigEntry) -> dict[str, Any]:
    c = entry.runtime_data
    status = c.data
    return {
        "entry": {"data": async_redact_data(dict(entry.data), TO_REDACT),
                  "options": async_redact_data(dict(entry.options), TO_REDACT)},
        "information": async_redact_data(c.info, TO_REDACT),
        "status": None if status is None else {
            "state": status.state, "online": status.online, "progress": status.progress,
            "current_layer": status.current_layer, "total_layers": status.total_layers,
            "job_name": status.job_name, "raw": status.raw,
        },
        "tracker": c.tracker.to_dict(),
        "history": c.history[:10],
        "last_abort_or_error_statuses": c.last_end_statuses,
        "queue": c.queue,
        "library": None if c.library is None else {
            "jobs_dir": c.library.config.jobs_dir,
            "server_jobs_dir": c.library.config.server_jobs_dir,
            "preform_url": c.library.config.preform_url or "(PreFormServer app)",
            "preform_version": c.library.preform_version,
            "can_print": c.can_print,
            "error": c.library_error,
        },
    }
