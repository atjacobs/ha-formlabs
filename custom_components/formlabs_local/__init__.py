"""Formlabs (Local): Formlabs resin printers on the local network."""
from __future__ import annotations

import logging

from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .api import async_register_api
from .const import DOMAIN, LEGACY_BRIDGE_KEYS
from .coordinator import FormlabsConfigEntry, FormlabsCoordinator
from .frontend import async_register_cards
from .protocol import FormlabsPrinterClient, FormlabsProtocolError
from .services import async_register_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CAMERA,
    Platform.EVENT,
    Platform.IMAGE,
    Platform.SENSOR,
]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async_register_services(hass)
    async_register_api(hass)
    await async_register_cards(hass)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: FormlabsConfigEntry) -> bool:
    """Version 2 drops formlabs-bridge: PreFormServer and the jobs folder are used directly."""
    if entry.version > 2:
        return False
    if entry.version == 1:
        data = {k: v for k, v in entry.data.items() if k not in LEGACY_BRIDGE_KEYS}
        options = {k: v for k, v in entry.options.items() if k not in LEGACY_BRIDGE_KEYS}
        if any(k in entry.data or k in entry.options for k in LEGACY_BRIDGE_KEYS):
            _LOGGER.info(
                "%s: formlabs-bridge is no longer used. Install the PreFormServer app (or set PreFormServer's "
                "URL in the options) and keep jobs in the jobs folder", entry.title,
            )
        hass.config_entries.async_update_entry(entry, data=data, options=options, version=2)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: FormlabsConfigEntry) -> bool:
    client = FormlabsPrinterClient(entry.data[CONF_HOST])
    try:
        info = await client.get_information()
    except FormlabsProtocolError as err:
        raise ConfigEntryNotReady(f"Printer {entry.data[CONF_HOST]} not reachable: {err}") from err
    finally:
        await client.close()

    coordinator = FormlabsCoordinator(hass, entry, info)
    await coordinator.async_setup()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: FormlabsConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_shutdown()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: FormlabsConfigEntry) -> None:
    """Delete stored history and thumbnails."""
    import shutil

    from homeassistant.helpers.storage import Store

    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}").async_remove()
    path = hass.config.path(".storage", DOMAIN, entry.entry_id)
    await hass.async_add_executor_job(shutil.rmtree, path, True)
