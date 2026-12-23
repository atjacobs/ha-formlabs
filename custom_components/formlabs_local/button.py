"""Buttons."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FormlabsConfigEntry, FormlabsCoordinator
from .entity import FormlabsEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: FormlabsConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entities: list[ButtonEntity] = [PreheatButton(coordinator)]
    if coordinator.bridge:
        entities.append(PrintNextButton(coordinator))
    async_add_entities(entities)


class PreheatButton(FormlabsEntity, ButtonEntity):
    """Start the printer's resin preheat routine."""

    def __init__(self, coordinator: FormlabsCoordinator) -> None:
        super().__init__(coordinator, "preheat")

    @property
    def available(self) -> bool:
        return super().available and not self.coordinator.data.active

    async def async_press(self) -> None:
        await self.coordinator.async_preheat()


class PrintNextButton(FormlabsEntity, ButtonEntity):
    """Send the oldest file in the queue to the printer."""

    def __init__(self, coordinator: FormlabsCoordinator) -> None:
        super().__init__(coordinator, "print_next")

    @property
    def available(self) -> bool:
        return super().available and bool(self.coordinator.queue)

    async def async_press(self) -> None:
        await self.coordinator.async_print_next()
