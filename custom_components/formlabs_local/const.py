"""Constants for the Formlabs (Local) integration."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

DOMAIN = "formlabs_local"
MANUFACTURER = "Formlabs"

# Where jobs live, as Home Assistant sees the folder and as PreFormServer does.
CONF_JOBS_DIR = "jobs_dir"
CONF_SERVER_JOBS_DIR = "server_jobs_dir"
CONF_PREFORM_URL = "preform_url"  # empty: use the PreFormServer app
# Removed in 0.5 (replaced by PreFormServer directly); dropped by the entry migration.
LEGACY_BRIDGE_KEYS = ("bridge_url", "bridge_token")
CONF_SCAN_INTERVAL = "scan_interval"
CONF_CAMERA_INTERVAL = "camera_interval"
CONF_ARCHIVE_PRINTED = "archive_printed"
CONF_HISTORY_SIZE = "history_size"

DEFAULT_SCAN_INTERVAL = 10
DEFAULT_CAMERA_INTERVAL = 3
DEFAULT_ARCHIVE_PRINTED = True
DEFAULT_HISTORY_SIZE = 0  # 0 = keep every print

EVENT_NAME = f"{DOMAIN}_event"
SIGNAL_JOBS_UPDATED = f"{DOMAIN}_jobs_updated_{{}}"

URL_BASE = f"/{DOMAIN}_static"
CARDS_FILENAME = "formlabs-cards.js"

FOLDER_QUEUE = "queue"
FOLDER_ARCHIVE = "archive"

MATERIALS: dict[str, str] = json.loads((Path(__file__).parent / "materials.json").read_text())


def material_name(code: str | None) -> str | None:
    if not code:
        return None
    return MATERIALS.get(code, code)


def default_jobs_dir(hass: HomeAssistant) -> str:
    """/share/formlabs on Home Assistant OS (the PreFormServer app maps /share), else <config>/formlabs."""
    return "/share/formlabs" if os.path.isdir("/share") else hass.config.path("formlabs")
