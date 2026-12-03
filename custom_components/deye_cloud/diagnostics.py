"""Diagnostics, including a fresh read of what the cloud reports per inverter.

The probe re-reads measure points and every config endpoint, also the ones the
poller skips for an inverter without a battery, so a report shows exactly what
the cloud returns for a model nobody here owns. Other devices the latest read
returns nothing for (optimizers, meters, ...) are asked again with their own
device type, once per product. Credentials, serials and the plant's location are
redacted because users share this file publicly; probe results are not keyed by
serial for the same reason.
"""
from __future__ import annotations

from collections.abc import Awaitable
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import DeyeCloudConfigEntry
from .api import DeyeCloudApiError, DeyeCloudClient
from .const import CONF_APP_ID, CONF_APP_SECRET, CONF_EMAIL, CONF_PASSWORD
from .discovery import has_battery, is_inverter
from .poller import DEVICE_BATCH_SIZE

TO_REDACT = {
    CONF_APP_ID,
    CONF_APP_SECRET,
    CONF_EMAIL,
    CONF_PASSWORD,
    "deviceSn",
    "deviceId",
    "stationId",
    "id",
    "name",
    "ownerName",
    "contactPhone",
    "locationAddress",
    "locationLat",
    "locationLng",
}


async def _probe(request: Awaitable[Any]) -> Any:
    try:
        return await request
    except DeyeCloudApiError as err:
        return {"error": str(err)}


async def _probe_silent_devices(
    client: DeyeCloudClient, devices: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[str]] = {}
    for sn, device in devices.items():
        if is_inverter(device) or device.get("data"):
            continue
        info = device.get("info", {})
        key = (info.get("deviceType") or "", info.get("productId") or "")
        groups.setdefault(key, []).append(sn)

    reports = []
    for (device_type, product_id), sns in groups.items():
        latest: list[Any] = []
        for i in range(0, len(sns), DEVICE_BATCH_SIZE):
            result = await _probe(
                client.async_get_device_latest(
                    sns[i : i + DEVICE_BATCH_SIZE], device_type or None
                )
            )
            if isinstance(result, dict) and "error" not in result:
                latest.extend(result.values())
            else:
                latest.append(result)
        reports.append(
            {
                "deviceType": device_type,
                "productId": product_id,
                "devices": len(sns),
                "measure_points": await _probe(
                    client.async_get_measure_points(sns[0], device_type)
                ),
                "latest": latest,
            }
        )
    return reports


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: DeyeCloudConfigEntry
) -> dict[str, Any]:
    coordinator = entry.runtime_data
    client = coordinator.client
    data = coordinator.data or {}

    devices = []
    for sn, device in data.get("devices", {}).items():
        report: dict[str, Any] = {
            "info": device.get("info", {}),
            "measure_points": device.get("measure_points"),
            "has_battery": has_battery(device),
            "data": device.get("data", {}),
            "units": device.get("units", {}),
            "config": device.get("config", {}),
        }
        if is_inverter(device):
            device_type = device["info"]["deviceType"]
            report["probe"] = {
                "measure_points": await _probe(
                    client.async_get_measure_points(sn, device_type)
                ),
                "config_system": await _probe(client.async_get_system_config(sn)),
                "config_battery": await _probe(client.async_get_battery_config(sn)),
                "config_tou": await _probe(client.async_get_tou(sn)),
                "config_dynamic": await _probe(client.async_get_dynamic_config(sn)),
            }
        devices.append(report)

    return async_redact_data(
        {
            "entry": {"data": dict(entry.data), "options": dict(entry.options)},
            "stations": list(data.get("stations", {}).values()),
            "devices": devices,
            "probe_silent_devices": await _probe_silent_devices(
                client, data.get("devices", {})
            ),
        },
        TO_REDACT,
    )
