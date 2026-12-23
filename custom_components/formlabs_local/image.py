"""Thumbnail of the current job (or the last one), as PreForm rendered it."""
from __future__ import annotations

from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import SIGNAL_JOBS_UPDATED
from .coordinator import FormlabsConfigEntry, FormlabsCoordinator
from .entity import FormlabsEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: FormlabsConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([FormlabsJobImage(hass, entry.runtime_data)])


class FormlabsJobImage(FormlabsEntity, ImageEntity):
    _attr_content_type = "image/png"

    def __init__(self, hass: HomeAssistant, coordinator: FormlabsCoordinator) -> None:
        FormlabsEntity.__init__(self, coordinator, "job_thumbnail")
        ImageEntity.__init__(self, hass)
        self._shown: str | None = None

    def _job_id(self) -> str | None:
        job = self.coordinator.tracker.job
        if job:
            return job.id if job.has_thumbnail else None
        last = self.coordinator.history[0] if self.coordinator.history else None
        return last["id"] if last and last.get("has_thumbnail") else None

    @property
    def available(self) -> bool:
        return self._job_id() is not None

    @property
    def extra_state_attributes(self) -> dict:
        job = self.coordinator.tracker.job
        if job:
            return {"job_name": job.name, "current": True}
        last = self.coordinator.history[0] if self.coordinator.history else None
        return {"job_name": last.get("name"), "current": False} if last else {}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(
            self.hass, SIGNAL_JOBS_UPDATED.format(self.coordinator.config_entry.entry_id), self._check
        ))
        self._check()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._check()
        super()._handle_coordinator_update()

    @callback
    def _check(self) -> None:
        job_id = self._job_id()
        if job_id != self._shown:
            self._shown = job_id
            self._attr_image_last_updated = dt_util.utcnow()
            self.async_write_ha_state()

    async def async_image(self) -> bytes | None:
        job_id = self._job_id()
        return await self.coordinator.async_job_thumbnail(job_id) if job_id else None
