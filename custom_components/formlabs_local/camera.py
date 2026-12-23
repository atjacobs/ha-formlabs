"""The printer's build-chamber camera (still photos; streamed as MJPEG by Home Assistant)."""
from __future__ import annotations

import asyncio
import logging
import time

from homeassistant.components.camera import Camera
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_CAMERA_INTERVAL, DEFAULT_CAMERA_INTERVAL
from .coordinator import FormlabsConfigEntry, FormlabsCoordinator
from .entity import FormlabsEntity
from .protocol import FormlabsProtocolError

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: FormlabsConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([FormlabsCamera(entry.runtime_data)])


class FormlabsCamera(FormlabsEntity, Camera):
    """Each frame is one GET_SNAPSHOT (about a second on a Form 4)."""

    def __init__(self, coordinator: FormlabsCoordinator) -> None:
        FormlabsEntity.__init__(self, coordinator, "camera")
        Camera.__init__(self)
        self._interval = float(coordinator.config_entry.options.get(CONF_CAMERA_INTERVAL, DEFAULT_CAMERA_INTERVAL))
        self._attr_frame_interval = self._interval
        self._image: bytes | None = None
        self._taken = 0.0
        self._lock = asyncio.Lock()

    @property
    def available(self) -> bool:
        status = self.coordinator.data
        return super().available and status.camera_status not in ("disabled", "disconnected")

    @property
    def is_recording(self) -> bool:
        return False

    @property
    def is_streaming(self) -> bool:
        return False

    async def async_camera_image(self, width: int | None = None, height: int | None = None) -> bytes | None:
        # Several viewers share one photo per interval instead of each asking the printer.
        async with self._lock:
            if self._image is not None and time.monotonic() - self._taken < max(1.0, self._interval - 0.5):
                return self._image
            try:
                self._image = await self.coordinator.async_snapshot()
                self._taken = time.monotonic()
            except FormlabsProtocolError as err:
                _LOGGER.debug("snapshot from %s failed: %s", self.coordinator.host, err)
            return self._image
