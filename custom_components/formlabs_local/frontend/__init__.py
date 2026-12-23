"""Serve the bundled Lovelace cards and register them as a dashboard resource."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

from ..const import CARDS_FILENAME, URL_BASE

_LOGGER = logging.getLogger(__name__)


def _version() -> str:
    manifest = Path(__file__).parent.parent / "manifest.json"
    return json.loads(manifest.read_text())["version"]


async def async_register_cards(hass: HomeAssistant) -> None:
    """Serve frontend/ at URL_BASE and add the card module to Lovelace resources.

    Cards are optional; any failure is logged and setup carries on.
    """
    try:
        await hass.http.async_register_static_paths(
            [StaticPathConfig(URL_BASE, str(Path(__file__).parent), cache_headers=False)]
        )
    except RuntimeError:
        _LOGGER.debug("%s already registered", URL_BASE)
    try:
        version = await hass.async_add_executor_job(_version)
        url = f"{URL_BASE}/{CARDS_FILENAME}"
        lovelace = hass.data.get("lovelace")
        if lovelace is None:
            return
        mode = getattr(lovelace, "resource_mode", getattr(lovelace, "mode", "storage"))
        if mode != "storage":
            _LOGGER.info(
                "Lovelace resources are in YAML mode; add %s?v=%s as a module resource to use the Formlabs cards",
                url, version,
            )
            return
        resources = lovelace.resources
        if not getattr(resources, "loaded", True):
            await resources.async_get_info()  # loads the stored list
        wanted = f"{url}?v={version}"
        found = False
        for item in list(resources.async_items()):
            item_url = str(item.get("url", ""))
            if item_url.split("?")[0] != url:
                continue
            if found:  # duplicate
                await resources.async_delete_item(item["id"])
                continue
            found = True
            if item_url != wanted:
                await resources.async_update_item(item["id"], {"res_type": "module", "url": wanted})
        if not found:
            await resources.async_create_item({"res_type": "module", "url": wanted})
    except Exception:  # noqa: BLE001 - the integration works without its cards
        _LOGGER.exception("Could not register the Formlabs cards")
