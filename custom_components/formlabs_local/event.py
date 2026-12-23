"""Print and printer events, for automations and notifications."""
from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FormlabsConfigEntry, FormlabsCoordinator
from .entity import FormlabsEntity
from .state import EVENT_TYPES, Event


async def async_setup_entry(
    hass: HomeAssistant, entry: FormlabsConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([FormlabsEventEntity(entry.runtime_data)])


class FormlabsEventEntity(FormlabsEntity, EventEntity):
    _attr_event_types = EVENT_TYPES

    def __init__(self, coordinator: FormlabsCoordinator) -> None:
        super().__init__(coordinator, "print_event")

    @property
    def available(self) -> bool:
        return True

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.async_add_event_listener(self._on_event))

    @callback
    def _on_event(self, event: Event) -> None:
        data = {k: v for k, v in event.data.items() if k not in ("type", "issue") and v is not None}
        self._trigger_event(event.type, data)
        self.async_write_ha_state()
