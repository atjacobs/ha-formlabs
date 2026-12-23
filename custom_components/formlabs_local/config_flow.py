"""Config flow: printer address, then the optional bridge."""
from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .bridge import BridgeClient, BridgeError
from .const import (
    CONF_ARCHIVE_PRINTED,
    CONF_BRIDGE_TOKEN,
    CONF_BRIDGE_URL,
    CONF_CAMERA_INTERVAL,
    CONF_HISTORY_SIZE,
    CONF_SCAN_INTERVAL,
    DEFAULT_ARCHIVE_PRINTED,
    DEFAULT_CAMERA_INTERVAL,
    DEFAULT_HISTORY_SIZE,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .protocol import FormlabsPrinterClient, FormlabsProtocolError


async def _probe(host: str) -> dict[str, Any]:
    client = FormlabsPrinterClient(host, timeout=10)
    try:
        return await client.get_information()
    finally:
        await client.close()


async def _check_bridge(hass: HomeAssistant, url: str, token: str) -> str | None:
    """Return an error key, or None when the bridge answers."""
    try:
        await BridgeClient(async_get_clientsession(hass), url, token).info()
    except BridgeError as err:
        return "bridge_auth" if "token" in str(err) else "bridge_connect"
    return None


def _bridge_schema(defaults: dict[str, Any]) -> vol.Schema:
    return vol.Schema({
        vol.Optional(CONF_BRIDGE_URL, description={"suggested_value": defaults.get(CONF_BRIDGE_URL)}): selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.URL)
        ),
        vol.Optional(CONF_BRIDGE_TOKEN, description={"suggested_value": defaults.get(CONF_BRIDGE_TOKEN)}): selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
        ),
    })


class FormlabsConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._host: str | None = None
        self._name: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return FormlabsOptionsFlow()

    async def _async_identify(self, host: str) -> str | None:
        try:
            info = await _probe(host)
        except FormlabsProtocolError:
            return "cannot_connect"
        printer = info.get("printer") or {}
        serial = printer.get("Serial") or info.get("printerID")
        if not serial:
            return "unknown_printer"
        await self.async_set_unique_id(serial)
        self._abort_if_unique_id_configured(updates={CONF_HOST: host})
        self._host = host
        self._name = printer.get("DeviceAlias") or serial
        return None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            error = await self._async_identify(user_input[CONF_HOST].strip())
            if error is None:
                return await self.async_step_bridge()
            errors["base"] = error
        return self.async_show_form(
            step_id="user", data_schema=vol.Schema({vol.Required(CONF_HOST): str}), errors=errors
        )

    async def async_step_zeroconf(self, discovery_info: ZeroconfServiceInfo) -> ConfigFlowResult:
        if await self._async_identify(str(discovery_info.ip_address)) is not None:
            return self.async_abort(reason="cannot_connect")
        self.context["title_placeholders"] = {"name": self._name}
        return await self.async_step_bridge()

    async def async_step_bridge(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url = (user_input.get(CONF_BRIDGE_URL) or "").strip()
            token = (user_input.get(CONF_BRIDGE_TOKEN) or "").strip()
            if url:
                error = await _check_bridge(self.hass, url, token)
                if error:
                    errors["base"] = error
            if not errors:
                data = {CONF_HOST: self._host}
                if url:
                    data |= {CONF_BRIDGE_URL: url, CONF_BRIDGE_TOKEN: token}
                return self.async_create_entry(title=self._name or self._host, data=data)
        return self.async_show_form(
            step_id="bridge", data_schema=_bridge_schema(user_input or {}), errors=errors,
            description_placeholders={"name": self._name or ""},
        )

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            try:
                info = await _probe(host)
            except FormlabsProtocolError:
                errors["base"] = "cannot_connect"
            else:
                serial = (info.get("printer") or {}).get("Serial")
                await self.async_set_unique_id(serial)
                self._abort_if_unique_id_mismatch(reason="wrong_printer")
                return self.async_update_reload_and_abort(entry, data_updates={CONF_HOST: host})
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema({vol.Required(CONF_HOST, default=entry.data[CONF_HOST]): str}),
            errors=errors,
        )


class FormlabsOptionsFlow(OptionsFlowWithReload):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self.config_entry
        current = {
            CONF_BRIDGE_URL: entry.options.get(CONF_BRIDGE_URL, entry.data.get(CONF_BRIDGE_URL)),
            CONF_BRIDGE_TOKEN: entry.options.get(CONF_BRIDGE_TOKEN, entry.data.get(CONF_BRIDGE_TOKEN)),
            CONF_SCAN_INTERVAL: entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
            CONF_CAMERA_INTERVAL: entry.options.get(CONF_CAMERA_INTERVAL, DEFAULT_CAMERA_INTERVAL),
            CONF_ARCHIVE_PRINTED: entry.options.get(CONF_ARCHIVE_PRINTED, DEFAULT_ARCHIVE_PRINTED),
            CONF_HISTORY_SIZE: entry.options.get(CONF_HISTORY_SIZE, DEFAULT_HISTORY_SIZE),
        }
        errors: dict[str, str] = {}
        if user_input is not None:
            url = (user_input.get(CONF_BRIDGE_URL) or "").strip()
            token = (user_input.get(CONF_BRIDGE_TOKEN) or "").strip()
            if url:
                error = await _check_bridge(self.hass, url, token)
                if error:
                    errors["base"] = error
            if not errors:
                return self.async_create_entry(data={**user_input, CONF_BRIDGE_URL: url, CONF_BRIDGE_TOKEN: token})
            current |= user_input

        def number(minimum: int, maximum: int, unit: str | None = None) -> selector.NumberSelector:
            return selector.NumberSelector(selector.NumberSelectorConfig(
                min=minimum, max=maximum, step=1, mode=selector.NumberSelectorMode.BOX, unit_of_measurement=unit,
            ))

        schema = _bridge_schema(current).extend({
            vol.Required(CONF_ARCHIVE_PRINTED, default=current[CONF_ARCHIVE_PRINTED]): bool,
            vol.Required(CONF_SCAN_INTERVAL, default=current[CONF_SCAN_INTERVAL]): vol.All(number(3, 300, "s"), vol.Coerce(int)),
            vol.Required(CONF_CAMERA_INTERVAL, default=current[CONF_CAMERA_INTERVAL]): vol.All(number(1, 60, "s"), vol.Coerce(int)),
            vol.Required(CONF_HISTORY_SIZE, default=current[CONF_HISTORY_SIZE]): vol.All(number(5, 1000), vol.Coerce(int)),
        })
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
