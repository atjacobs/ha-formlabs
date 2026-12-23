"""Binary sensors."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FormlabsConfigEntry, FormlabsCoordinator
from .entity import FormlabsEntity
from .state import issue_text


@dataclass(frozen=True, kw_only=True)
class FormlabsBinaryDescription(BinarySensorEntityDescription):
    value: Callable[[FormlabsCoordinator], bool | None]
    attrs: Callable[[FormlabsCoordinator], dict[str, Any]] | None = None
    always_available: bool = False


BINARY_SENSORS: tuple[FormlabsBinaryDescription, ...] = (
    FormlabsBinaryDescription(
        key="printing", device_class=BinarySensorDeviceClass.RUNNING,
        value=lambda c: c.data.active,
    ),
    FormlabsBinaryDescription(
        key="problem", device_class=BinarySensorDeviceClass.PROBLEM,
        value=lambda c: c.data.problem,
        attrs=lambda c: {"issues": [issue_text(i) for i in c.data.issues], "printer_error": c.data.printer_error},
    ),
    FormlabsBinaryDescription(
        key="heating", device_class=BinarySensorDeviceClass.HEAT,
        value=lambda c: c.data.heating,
        attrs=lambda c: {"routine": c.data.routine, "activity": c.data.activity},
    ),
    FormlabsBinaryDescription(
        key="ready_to_print", value=lambda c: c.data.ready_to_print == "ready",
        attrs=lambda c: {"ready_to_print": c.data.ready_to_print, "build_platform": c.data.build_platform},
    ),
    FormlabsBinaryDescription(
        key="online", device_class=BinarySensorDeviceClass.CONNECTIVITY, entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda c: c.data.online, always_available=True,
    ),
    FormlabsBinaryDescription(
        key="remote_print", entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda c: c.data.remote_print_enabled,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: FormlabsConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities(FormlabsBinarySensor(entry.runtime_data, d) for d in BINARY_SENSORS)


class FormlabsBinarySensor(FormlabsEntity, BinarySensorEntity):
    entity_description: FormlabsBinaryDescription

    def __init__(self, coordinator: FormlabsCoordinator, description: FormlabsBinaryDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        if self.entity_description.always_available:
            return self.coordinator.data is not None
        return super().available

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.value(self.coordinator) if self.coordinator.data else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs is None or not self.coordinator.data:
            return None
        return self.entity_description.attrs(self.coordinator)
