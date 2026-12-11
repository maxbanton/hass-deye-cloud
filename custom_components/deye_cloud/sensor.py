"""Sensor platform for Deye Cloud (dynamic measure-point discovery)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import DeyeCloudConfigEntry
from .const import ID_PREFIX
from .coordinator import DeyeCloudCoordinator
from .discovery import is_inverter
from .entity import DeyeDeviceEntity, DeyeStationEntity, async_add_discovered
from .naming import (
    DEVICE_SENSOR_NAMES,
    STATION_SENSOR_NAMES,
    device_class_for,
    device_sensor_enabled_default,
    humanize_key,
    map_api_unit,
    slugify_key,
    state_class_for,
    unit_fallback,
)

# Read-only entities served from the coordinator; no API calls of their own.
PARALLEL_UPDATES = 0

ALERT_LEVELS = {0: "notice", 1: "warning", 2: "failure"}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DeyeCloudConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create a sensor for every measure point the cloud reports a value for.

    The station endpoint returns every field for every station and leaves the
    ones a plant does not have (battery, grid meter) null, so null is skipped.
    """
    coordinator = entry.runtime_data

    def discover() -> Iterator[SensorEntity]:
        for sn in coordinator.device_sns:
            device = coordinator.data["devices"][sn]
            for key, value in device["data"].items():
                if value is not None:
                    yield DeyeDeviceSensor(coordinator, sn, key)
            if is_inverter(device):
                yield DeyeAlertSensor(coordinator, sn)
        for station_id in coordinator.station_ids:
            station = coordinator.data["stations"][station_id]
            for key, value in station.get("data", {}).items():
                if value is not None:
                    yield DeyeStationSensor(coordinator, station_id, key)

    async_add_discovered(entry, async_add_entities, discover)


def _coerce(value: Any) -> float | str | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return str(value)


class DeyeDeviceSensor(DeyeDeviceEntity, SensorEntity):
    """A single device measure point."""

    def __init__(self, coordinator: DeyeCloudCoordinator, device_sn: str, key: str) -> None:
        super().__init__(coordinator, device_sn)
        self._key = key
        self._attr_unique_id = f"{device_sn}_{key}"
        self.entity_id = f"sensor.{ID_PREFIX}_{slugify_key(key)}"
        # Keys the API adds later have no translation and keep a generated name.
        if key in DEVICE_SENSOR_NAMES:
            self._attr_translation_key = slugify_key(key)
        else:
            self._attr_name = humanize_key(key)
        self._attr_device_class = device_class_for(key)
        self._attr_state_class = state_class_for(key)
        if not device_sensor_enabled_default(key):
            self._attr_entity_registry_enabled_default = False
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_unit_of_measurement(self) -> str | None:
        api_unit = map_api_unit(self._device.get("units", {}).get(self._key))
        if api_unit is not None:
            return api_unit
        has_override, unit = unit_fallback(self._key)
        return unit if has_override else None

    @property
    def native_value(self) -> float | str | None:
        return _coerce(self._device.get("data", {}).get(self._key))


class DeyeStationSensor(DeyeStationEntity, SensorEntity):
    """A single station measure point (station payload carries no units)."""

    def __init__(self, coordinator: DeyeCloudCoordinator, station_id: str, key: str) -> None:
        super().__init__(coordinator, station_id)
        self._key = key
        self._attr_unique_id = f"{station_id}_{key}"
        self.entity_id = f"sensor.{ID_PREFIX}_station_{slugify_key(key)}"
        if key in STATION_SENSOR_NAMES:
            self._attr_translation_key = f"station_{slugify_key(key)}"
        else:
            self._attr_name = f"{humanize_key(key)} (Station)"
        self._attr_device_class = device_class_for(key)
        self._attr_state_class = state_class_for(key)
        _, self._attr_native_unit_of_measurement = unit_fallback(key)

    @property
    def native_value(self) -> float | str | None:
        return _coerce(self._station.get("data", {}).get(self._key))


def _alert_start(alert: dict[str, Any]) -> int:
    try:
        return int(alert.get("alertStartTime") or 0)
    except (TypeError, ValueError):
        return 0


def _alert_name(alert: dict[str, Any]) -> str:
    return str(alert.get("alertName") or alert.get("protocolName") or alert.get("alertCode"))


class DeyeAlertSensor(DeyeDeviceEntity, SensorEntity):
    """The inverter's newest open alert as Deye Cloud names it, or OK."""

    _attr_translation_key = "alert"

    def __init__(self, coordinator: DeyeCloudCoordinator, device_sn: str) -> None:
        super().__init__(coordinator, device_sn)
        self._attr_unique_id = f"{device_sn}_alert"
        self.entity_id = f"sensor.{ID_PREFIX}_alert"

    @property
    def _alerts(self) -> list[dict[str, Any]]:
        return sorted(self._device.get("alerts") or [], key=_alert_start, reverse=True)

    @property
    def available(self) -> bool:
        # Alerts matter most when the inverter stops reporting, so this stays
        # available without fresh measurements, as long as alerts were read.
        return self.coordinator.last_update_success and self._device.get("alerts") is not None

    @property
    def native_value(self) -> str:
        alerts = self._alerts
        return _alert_name(alerts[0]) if alerts else "OK"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "alerts": [
                {
                    "name": _alert_name(alert),
                    "level": ALERT_LEVELS.get(alert.get("level")),
                    "since": dt_util.utc_from_timestamp(_alert_start(alert)).isoformat()
                    if _alert_start(alert)
                    else None,
                }
                for alert in self._alerts
            ]
        }
