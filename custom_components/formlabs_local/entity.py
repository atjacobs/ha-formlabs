"""Base entity."""
from __future__ import annotations

from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import FormlabsCoordinator


class FormlabsEntity(CoordinatorEntity[FormlabsCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: FormlabsCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.serial}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = coordinator.device_info

    @property
    def available(self) -> bool:
        return super().available and bool(self.coordinator.data and self.coordinator.data.online)
