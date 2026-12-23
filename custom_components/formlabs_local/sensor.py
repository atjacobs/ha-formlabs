"""Sensors: printer state, current job, material."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTime, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import material_name
from .coordinator import FormlabsConfigEntry, FormlabsCoordinator
from .entity import FormlabsEntity
from .state import STATES, issue_text


def _cartridge(c: FormlabsCoordinator):
    status = c.data
    return status.cartridges[0] if status and status.cartridges else None


def _end_time(c: FormlabsCoordinator) -> datetime | None:
    status = c.data
    if not status or not status.active or status.remaining_ms is None:
        return None
    # Round to the minute so the state doesn't change on every poll.
    end = dt_util.utcnow() + timedelta(milliseconds=status.remaining_ms)
    return end.replace(second=0, microsecond=0)


def _start_time(c: FormlabsCoordinator) -> datetime | None:
    job = c.tracker.job
    return dt_util.parse_datetime(job.started) if job else None


@dataclass(frozen=True, kw_only=True)
class FormlabsSensorDescription(SensorEntityDescription):
    value: Callable[[FormlabsCoordinator], Any]
    attrs: Callable[[FormlabsCoordinator], dict[str, Any]] | None = None
    always_available: bool = False
    needs_bridge: bool = False


def _status_attrs(c: FormlabsCoordinator) -> dict[str, Any]:
    s = c.data
    if not s:
        return {}
    return {
        "printer_state": s.printer_state,
        "user_facing_state": s.user_facing_state,
        "phase": s.phase,
        "substate": s.substate,
        "routine": s.routine,
        "ready_to_print": s.ready_to_print,
        "activity": s.activity,
        "build_platform": s.build_platform,
        "issues": [issue_text(i) for i in s.issues],
        "printer_error": s.printer_error,
        **{f"flag_{k}": v for k, v in s.flags.items()},
    }


def _job_attrs(c: FormlabsCoordinator) -> dict[str, Any]:
    job = c.tracker.job
    if not job:
        return {}
    return {
        "job_id": job.id,
        "guid": job.guid,
        "source": job.source,
        "file": f"{job.file['folder']}/{job.file['name']}" if job.file else None,
        "material": material_name(job.material_code),
        "estimated_total_s": job.estimated_total_s,
    }


def _last_attrs(c: FormlabsCoordinator) -> dict[str, Any]:
    if not c.history:
        return {}
    job = c.history[0]
    return {k: job.get(k) for k in ("result", "started", "ended", "error", "progress")} | {
        "material": material_name(job.get("material_code"))
    }


SENSORS: tuple[FormlabsSensorDescription, ...] = (
    FormlabsSensorDescription(
        key="status", device_class=SensorDeviceClass.ENUM, options=STATES,
        value=lambda c: c.data.state if c.data else "offline", attrs=_status_attrs, always_available=True,
    ),
    FormlabsSensorDescription(
        key="progress", native_unit_of_measurement=PERCENTAGE, state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value=lambda c: c.data.progress if c.data and (c.data.active or c.data.state == "finished") else None,
    ),
    FormlabsSensorDescription(
        key="time_remaining", device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES, suggested_display_precision=0,
        value=lambda c: round(c.data.remaining_ms / 60000) if c.data and c.data.active and c.data.remaining_ms is not None else None,
    ),
    FormlabsSensorDescription(
        key="total_print_time", device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES, suggested_display_precision=0,
        value=lambda c: round(c.data.total_ms / 60000) if c.data and c.data.active and c.data.total_ms else None,
    ),
    FormlabsSensorDescription(key="end_time", device_class=SensorDeviceClass.TIMESTAMP, value=_end_time),
    FormlabsSensorDescription(key="start_time", device_class=SensorDeviceClass.TIMESTAMP, value=_start_time),
    FormlabsSensorDescription(
        key="job_name", value=lambda c: c.tracker.job.name if c.tracker.job else None, attrs=_job_attrs,
    ),
    FormlabsSensorDescription(
        key="current_layer", state_class=SensorStateClass.MEASUREMENT,
        value=lambda c: c.data.current_layer if c.data and c.data.active else None,
    ),
    FormlabsSensorDescription(
        key="total_layers",
        value=lambda c: (c.data.total_layers or (c.tracker.job.total_layers if c.tracker.job else None))
        if c.data and c.data.active else None,
    ),
    FormlabsSensorDescription(
        key="tank_material", value=lambda c: material_name(c.data.tank_material) if c.data else None,
        attrs=lambda c: {"code": c.data.tank_material, "tank_id": c.data.tank_id} if c.data else {},
    ),
    FormlabsSensorDescription(
        key="cartridge_material",
        value=lambda c: material_name(_cartridge(c).material_code) if _cartridge(c) else None,
        attrs=lambda c: {"code": _cartridge(c).material_code, "cartridge_id": _cartridge(c).cartridge_id,
                         "locked_out": _cartridge(c).locked_out} if _cartridge(c) else {},
    ),
    FormlabsSensorDescription(
        key="cartridge_remaining", device_class=SensorDeviceClass.VOLUME_STORAGE,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS, state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value=lambda c: _cartridge(c).remaining_ml if _cartridge(c) else None,
        attrs=lambda c: {
            "original_ml": _cartridge(c).original_ml,
            "percent": round(100 * _cartridge(c).remaining_ml / _cartridge(c).original_ml)
            if _cartridge(c).original_ml and _cartridge(c).remaining_ml is not None else None,
            "cartridges": [vars(x) for x in c.data.cartridges],
        } if _cartridge(c) else {},
    ),
    FormlabsSensorDescription(
        key="queue", state_class=SensorStateClass.MEASUREMENT, needs_bridge=True, always_available=True,
        value=lambda c: len(c.queue) if c.bridge_error is None else None,
        attrs=lambda c: {"next": c.queue[0]["name"] if c.queue else None,
                         "files": [f["name"] for f in c.queue[:25]], "bridge_error": c.bridge_error},
    ),
    FormlabsSensorDescription(
        key="last_print", always_available=True,
        value=lambda c: c.history[0].get("name") if c.history else None, attrs=_last_attrs,
    ),
    FormlabsSensorDescription(
        key="camera_status", entity_category=EntityCategory.DIAGNOSTIC, entity_registry_enabled_default=False,
        value=lambda c: c.data.camera_status if c.data else None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: FormlabsConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        FormlabsSensor(coordinator, description)
        for description in SENSORS
        if not description.needs_bridge or coordinator.bridge
    )


class FormlabsSensor(FormlabsEntity, SensorEntity):
    entity_description: FormlabsSensorDescription

    def __init__(self, coordinator: FormlabsCoordinator, description: FormlabsSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description
        # Lists in the attributes are for cards, not for the recorder.
        if description.key in ("queue", "cartridge_remaining", "status"):
            self._unrecorded_attributes = frozenset({"files", "cartridges", "issues"})

    @property
    def available(self) -> bool:
        if self.entity_description.always_available:
            return self.coordinator.last_update_success or self.coordinator.data is not None
        return super().available

    @property
    def native_value(self) -> Any:
        return self.entity_description.value(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs is None:
            return None
        return self.entity_description.attrs(self.coordinator)
