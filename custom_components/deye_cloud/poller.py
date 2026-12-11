"""Tiered polling logic for Deye Cloud, independent of Home Assistant.

The Deye Cloud OpenAPI is a shared, quota-limited resource, so a poll fetches
each kind of data only as often as it can actually change:

* device measurements: every poll (this is the data that moves); if a read
  fails, the last good values are served for up to ``STALE_DATA_TIMEOUT``
* station measurements: every poll (station-level aggregate)
* station/device list: hourly (inventory, only needed for discovery)
* inverter measure points: once per inverter (what its product can report);
  a failed read is retried on the next inventory refresh
* inverter config: every ``config_interval`` minutes, plus a short burst
  of re-reads after this integration writes a setting; battery, TOU and
  dynamic-control config only for inverters that have a battery
* station alerts: every ``config_interval`` minutes, one read per station
  covering all of its devices, also while an inverter is offline

Cached values are reused between reads, so entity state never goes stale-empty
just because a tier was skipped.
"""

from __future__ import annotations

import logging
import time
from functools import partial
from typing import Any

from .api import (
    DeyeCloudApiError,
    DeyeCloudClient,
    DeyeCloudRateLimitError,
    _normalize_tou_time,
)
from .const import (
    ALERT_STALE_READS,
    ALERT_WINDOW,
    CONFIG_CATCHUP_POLLS,
    DEFAULT_CONFIG_INTERVAL,
    INVENTORY_INTERVAL,
    MAX_BACKOFF_INTERVAL,
    READBACK_WINDOW,
    STALE_DATA_TIMEOUT,
    TOU_FIELDS,
    TOU_SLOT_COUNT,
    WEEKDAYS,
)
from .discovery import has_battery, is_inverter

_LOGGER = logging.getLogger(__name__)

# The API accepts at most 10 serial numbers per /device/latest call.
DEVICE_BATCH_SIZE = 10

# The dynamic-control read asks the inverter itself, while the /config
# endpoints can return old values. What it reports wins over /config, under the
# names /config uses. It only replaces what /config returned, so a device whose
# /config reads fail (a parallel slave) gets no settings it did not have; grid
# charge current, solar sell and TOU days exist only here.
INVERTER_KEYS = {
    "gridChargeAmpere": "gridChargeAmpere",
    "solarSellAction": "solarSellAction",
    "touAction": "touAction",
    "maxChargeCurrent": "maxChargeCurrent",
    "maxDischargeCurrent": "maxDischargeCurrent",
    "battLow": "battLowCapacity",
    "maxSellPower": "maxSellPower",
}
TOU_ITEMS = "timeUseSettingItems"
TOU_DAYS = "touDays"
INVERTER_ONLY = ("gridChargeAmpere", "solarSellAction", TOU_DAYS)


def _dynamic_tou(items: Any) -> list[dict[str, Any]] | None:
    """The dynamic read's TOU table in the /config/tou shape, or None if incomplete.

    It gives times as HH:MM rather than HHMM and adds enableSell, which
    /config/tou lacks; dropping it keeps TOU writes sending the same fields.
    Voltage is optional: storage models without a voltage setting leave it out.
    """
    if not isinstance(items, list) or len(items) != TOU_SLOT_COUNT:
        return None
    required = [f for f in TOU_FIELDS if f != "voltage"]
    if not all(isinstance(item, dict) and all(f in item for f in required) for item in items):
        return None
    return [
        {
            **{f: item[f] for f in TOU_FIELDS if f in item},
            "time": _normalize_tou_time(item["time"]).replace(":", ""),
        }
        for item in items
    ]


def _inverter_values(device_sn: str, result: dict[str, Any]) -> dict[str, Any]:
    """The dynamic read's settings under /config names and in /config formats."""
    values = {
        ours: result[theirs]
        for theirs, ours in INVERTER_KEYS.items()
        if result.get(theirs) is not None
    }
    days = result.get(TOU_DAYS)
    if isinstance(days, list):
        values[TOU_DAYS] = [day for day in WEEKDAYS if day in days]
    if (tou := _dynamic_tou(result.get(TOU_ITEMS))) is not None:
        values[TOU_ITEMS] = tou
    elif TOU_ITEMS in result:
        _LOGGER.debug("Unexpected TOU table from %s: %s", device_sn, result[TOU_ITEMS])
    return values


def next_backoff(current: float, scan_interval: float, retry_after: float | None) -> float:
    """Return the poll interval to use after a rate-limit response.

    Doubles on each consecutive hit, never goes below what the API asked for in
    Retry-After, and is capped so polling still recovers on its own.
    """
    backoff = current * 2 if current else scan_interval * 2
    if retry_after:
        backoff = max(backoff, retry_after)
    return min(backoff, MAX_BACKOFF_INTERVAL)


class DeyePoller:
    """Fetches Deye Cloud data in tiers, caching what rarely changes."""

    def __init__(
        self,
        client: DeyeCloudClient,
        config_interval: int = DEFAULT_CONFIG_INTERVAL,
    ) -> None:
        self.client = client
        self.config_interval = config_interval * 60
        self.station_ids: list[str] = []
        self.device_sns: list[str] = []

        self._stations: list[dict[str, Any]] = []
        self._stations_read = 0.0
        self._configs: dict[str, dict[str, Any]] = {}
        # Last settings read from each inverter, with their monotonic read time.
        self._inverter: dict[str, tuple[float, dict[str, Any]]] = {}
        self._written_at: dict[str, float] = {}
        self._points: dict[str, list[str]] = {}
        self._points_tried: set[str] = set()
        self._latest: dict[str, tuple[float, dict[str, Any]]] = {}
        self._configs_read = 0.0
        self._config_catchup = 0
        self._readback_due = 0.0
        self.config_read_at: dict[str, float] = {}
        self._alerts: dict[str, list[dict[str, Any]]] = {}
        self._alerts_tried: dict[str, float] = {}
        self._alert_failures: dict[str, int] = {}

    def request_config_catchup(self, device_sn: str, written: dict[str, Any] | None = None) -> None:
        """Re-read inverter config on the next few polls.

        Called after this integration writes a setting: the cloud needs a minute
        or two before a write reads back, so a short burst of config reads lets
        entities converge without polling config on every cycle. One more read
        is due once READBACK_WINDOW has passed, so a value the inverter clamped
        or rejected is seen even when a short scan interval ended the burst early.
        """
        self._config_catchup = CONFIG_CATCHUP_POLLS
        now = time.monotonic()
        self._readback_due = now + READBACK_WINDOW
        # A confirmed write laid over a current inverter read keeps it current,
        # so edits in a row need no fresh read; otherwise that read is outdated.
        values = self._current_inverter_read(device_sn, now)
        if written is not None and values is not None:
            values.update(written)
        else:
            self._written_at[device_sn] = now

    async def async_poll(self) -> dict[str, Any]:
        """Run one poll and return the full data tree."""
        now = time.monotonic()
        data: dict[str, Any] = {"stations": {}, "devices": {}}
        stations = await self._async_inventory(now)

        device_sns: list[str] = []
        for station in stations:
            station_id = str(station.get("id") or station.get("stationId") or "")
            if not station_id:
                continue
            try:
                latest = await self.client.async_get_station_latest(station_id)
            except DeyeCloudRateLimitError:
                raise
            except DeyeCloudApiError as err:
                _LOGGER.debug("Station %s latest failed: %s", station_id, err)
                latest = {}
            data["stations"][station_id] = {"info": station, "data": latest}
            await self._async_alerts(station_id, now)
            for dev in station.get("deviceListItems", []):
                sn = dev.get("deviceSn")
                if sn:
                    device_sns.append(sn)
                    data["devices"][sn] = {
                        "info": dev,
                        "data": {},
                        "units": {},
                        "config": {},
                        "alerts": self._open_alerts(station_id, sn),
                    }

        for i in range(0, len(device_sns), DEVICE_BATCH_SIZE):
            batch = device_sns[i : i + DEVICE_BATCH_SIZE]
            try:
                latest = await self.client.async_get_device_latest(batch)
            except DeyeCloudRateLimitError:
                raise
            except DeyeCloudApiError as err:
                _LOGGER.warning("Device latest failed for %s: %s", batch, err)
                latest = {}
            for sn, payload in latest.items():
                if sn in data["devices"] and payload.get("data"):
                    self._latest[sn] = (now, payload)
            for sn in batch:
                read, payload = self._latest.get(sn, (0.0, {}))
                if payload and now - read < STALE_DATA_TIMEOUT:
                    data["devices"][sn]["data"] = payload.get("data", {})
                    data["devices"][sn]["units"] = payload.get("units", {})

        await self._async_measure_points(data["devices"])
        for sn, entry in data["devices"].items():
            entry["measure_points"] = self._points.get(sn)

        online = [sn for sn, entry in data["devices"].items() if entry["data"]]
        inverters = [sn for sn in online if is_inverter(data["devices"][sn])]
        if inverters and self._config_due(now):
            await self._async_configs(inverters, data["devices"], now)
        for sn, entry in data["devices"].items():
            entry["config"] = self._configs.get(sn, {})

        self.station_ids = list(data["stations"])
        self.device_sns = online
        _LOGGER.debug(
            "Poll complete: %d stations, %d devices with data",
            len(self.station_ids),
            len(self.device_sns),
        )
        return data

    # --- tiers ---------------------------------------------------------------

    async def _async_inventory(self, now: float) -> list[dict[str, Any]]:
        """Return the station/device list, re-reading it at most hourly."""
        if self._stations and now - self._stations_read < INVENTORY_INTERVAL:
            return self._stations
        try:
            self._stations = await self.client.async_get_stations_with_devices()
        except DeyeCloudRateLimitError:
            raise
        except DeyeCloudApiError:
            if not self._stations:
                raise
            _LOGGER.debug("Inventory refresh failed; reusing cached station list")
            return self._stations
        self._stations_read = now
        self._points_tried.clear()
        return self._stations

    async def _async_measure_points(self, devices: dict[str, dict[str, Any]]) -> None:
        """Read the product measure points of inverters not seen yet."""
        for sn, entry in devices.items():
            if sn in self._points or sn in self._points_tried or not is_inverter(entry):
                continue
            self._points_tried.add(sn)
            try:
                self._points[sn] = await self.client.async_get_measure_points(
                    sn, entry["info"]["deviceType"]
                )
            except DeyeCloudRateLimitError:
                raise
            except DeyeCloudApiError as err:
                _LOGGER.debug("Measure points read failed for %s: %s", sn, err)

    async def _async_alerts(self, station_id: str, now: float) -> None:
        """Read the station's open alerts, at most once per settings interval.

        A failed read is not retried before the next interval, so an endpoint
        that keeps failing costs no more than a working one.
        """
        tried = self._alerts_tried.get(station_id)
        if tried is not None and now - tried < self.config_interval:
            return
        self._alerts_tried[station_id] = now
        end = int(time.time())
        try:
            alerts = await self.client.async_get_station_alerts(station_id, end - ALERT_WINDOW, end)
        except DeyeCloudRateLimitError:
            raise
        except DeyeCloudApiError as err:
            _LOGGER.debug("Alert list failed for station %s: %s", station_id, err)
            self._alert_failures[station_id] = self._alert_failures.get(station_id, 0) + 1
            return
        self._alert_failures[station_id] = 0
        self._alerts[station_id] = [alert for alert in alerts if str(alert.get("status")) == "1"]

    def _open_alerts(self, station_id: str, device_sn: str) -> list[dict[str, Any]] | None:
        """The device's open alerts, or None when they have not been read lately."""
        alerts = self._alerts.get(station_id)
        if alerts is None or self._alert_failures.get(station_id, 0) >= ALERT_STALE_READS:
            return None
        return [alert for alert in alerts if alert.get("deviceSn") == device_sn]

    def _config_due(self, now: float) -> bool:
        return (
            self._config_catchup > 0
            or 0 < self._readback_due <= now
            or not self._configs
            or now - self._configs_read >= self.config_interval
        )

    async def _async_configs(
        self, device_sns: list[str], devices: dict[str, dict[str, Any]], now: float
    ) -> None:
        """Read system (and battery/TOU) config for the given inverters."""
        for sn in device_sns:
            config: dict[str, Any] = {}
            fetches = [self.client.async_get_system_config]
            if has_battery(devices[sn]):
                fetches += [
                    self.client.async_get_battery_config,
                    self.client.async_get_tou,
                    partial(self._async_dynamic_config, now=now),
                ]
            for fetch in fetches:
                try:
                    config.update(await fetch(sn))
                except DeyeCloudRateLimitError:
                    raise
                except DeyeCloudApiError as err:
                    _LOGGER.debug("Config read failed for %s: %s", sn, err)
            self._apply_inverter(sn, config, now)
            if config:
                self._configs[sn] = config
                self.config_read_at[sn] = now
        self._configs_read = now
        if self._config_catchup:
            self._config_catchup -= 1
        if 0 < self._readback_due <= now:
            self._readback_due = 0.0

    async def _async_dynamic_config(self, device_sn: str, now: float) -> dict[str, Any]:
        result = await self.client.async_get_dynamic_config(device_sn)
        self._inverter[device_sn] = (now, _inverter_values(device_sn, result))
        return {}

    def _current_inverter_read(self, device_sn: str, now: float) -> dict[str, Any] | None:
        """The last inverter read, unless it is old or from before a write to it."""
        kept = self._inverter.get(device_sn)
        if not kept:
            return None
        read_at, values = kept
        if now - read_at >= 2 * self.config_interval:
            return None
        if read_at < self._written_at.get(device_sn, float("-inf")):
            return None
        return values

    def _apply_inverter(self, device_sn: str, config: dict[str, Any], now: float) -> None:
        if (values := self._current_inverter_read(device_sn, now)) is None:
            return
        for key, value in values.items():
            if key in config or key in INVERTER_ONLY:
                config[key] = value

    def has_inverter_read(self, device_sn: str) -> bool:
        return self._current_inverter_read(device_sn, time.monotonic()) is not None

    async def async_read_inverter(self, device_sn: str) -> dict[str, Any]:
        """Read the inverter's settings now and return its updated config."""
        now = time.monotonic()
        await self._async_dynamic_config(device_sn, now)
        config = self._configs.setdefault(device_sn, {})
        self._apply_inverter(device_sn, config, now)
        return config
