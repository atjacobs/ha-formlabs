"""Constants for the Formlabs (Local) integration."""
from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

DOMAIN = "formlabs_local"
MANUFACTURER = "Formlabs"

CONF_BRIDGE_URL = "bridge_url"
CONF_BRIDGE_TOKEN = "bridge_token"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_CAMERA_INTERVAL = "camera_interval"
CONF_ARCHIVE_PRINTED = "archive_printed"
CONF_HISTORY_SIZE = "history_size"

DEFAULT_SCAN_INTERVAL = 10
DEFAULT_CAMERA_INTERVAL = 3
DEFAULT_ARCHIVE_PRINTED = True
DEFAULT_HISTORY_SIZE = 100
QUEUE_REFRESH = timedelta(seconds=60)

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
