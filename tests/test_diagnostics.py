"""Diagnostics tests."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from custom_components.deye_cloud.api import DeyeCloudApiError

from .framework import PACKAGE
from .test_discovery import HYBRID
from .test_init import _setup, patched_client

diagnostics_helper = pytest.importorskip(
    f"{PACKAGE}.components.diagnostics",
    reason="diagnostics test helper not available in this test framework release",
)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    return


async def test_diagnostics_probe_every_config_endpoint(hass, hass_client) -> None:
    entry = await _setup(hass, **HYBRID)
    with patched_client(**HYBRID):
        diagnostics = await diagnostics_helper.get_diagnostics_for_config_entry(
            hass, hass_client, entry
        )

    (device,) = diagnostics["devices"]
    assert device["has_battery"] is True
    assert device["measure_points"] == ["SOC", "BatteryPower"]
    assert device["probe"]["config_battery"]["maxChargeCurrent"] == 40
    assert len(device["probe"]["config_tou"]["timeUseSettingItems"]) == 6
    assert device["probe"]["config_dynamic"]["gridChargeAmpere"] == 30


async def test_diagnostics_redact_credentials_and_serials(hass, hass_client) -> None:
    entry = await _setup(hass, **HYBRID)
    with patched_client(**HYBRID):
        diagnostics = await diagnostics_helper.get_diagnostics_for_config_entry(
            hass, hass_client, entry
        )

    text = str(diagnostics)
    for secret in ("app-secret", "hunter2", "user@example.com", "SN1", "Home"):
        assert secret not in text


async def test_diagnostics_report_an_endpoint_that_fails(hass, hass_client) -> None:
    entry = await _setup(hass, **HYBRID)
    failing = {**HYBRID, "async_get_tou": AsyncMock(side_effect=DeyeCloudApiError("offline"))}
    with patched_client(**failing):
        diagnostics = await diagnostics_helper.get_diagnostics_for_config_entry(
            hass, hass_client, entry
        )

    (device,) = diagnostics["devices"]
    assert device["probe"]["config_tou"] == {"error": "offline"}
    assert device["probe"]["config_battery"]["maxChargeCurrent"] == 40


OPTIMIZERS = [f"OPT{n}" for n in range(11)]
MIXED_STATIONS = [
    {
        "id": "1",
        "name": "Home",
        "deviceListItems": [
            {"deviceSn": "SN1", "deviceType": "INVERTER"},
            {"deviceSn": "COL1", "deviceType": "COLLECTOR", "productId": "0_D0002_18"},
            *(
                {"deviceSn": sn, "deviceType": "OPTIMIZER", "productId": "0_5415_34"}
                for sn in OPTIMIZERS
            ),
        ],
    }
]


async def _latest(device_sns, device_type=None):
    if device_type == "COLLECTOR":
        raise DeyeCloudApiError("device not supported")
    if device_type == "OPTIMIZER":
        return {sn: {"data": {"Power": 5}, "units": {"Power": "W"}} for sn in device_sns}
    return {"SN1": {"data": {"SOC": 80}, "units": {}}} if "SN1" in device_sns else {}


async def _points(device_sn, device_type):
    if device_type == "OPTIMIZER":
        return ["Power"]
    if device_type == "COLLECTOR":
        raise DeyeCloudApiError("device not supported")
    return ["SOC"]


SILENT = {
    "async_get_stations_with_devices": AsyncMock(return_value=MIXED_STATIONS),
    "async_get_device_latest": AsyncMock(side_effect=_latest),
    "async_get_measure_points": AsyncMock(side_effect=_points),
}


async def test_diagnostics_probe_devices_without_data_by_type(hass, hass_client) -> None:
    entry = await _setup(hass, **SILENT)
    with patched_client(**SILENT):
        diagnostics = await diagnostics_helper.get_diagnostics_for_config_entry(
            hass, hass_client, entry
        )

    probes = {p["deviceType"]: p for p in diagnostics["probe_silent_devices"]}
    assert set(probes) == {"COLLECTOR", "OPTIMIZER"}

    optimizers = probes["OPTIMIZER"]
    assert optimizers["productId"] == "0_5415_34"
    assert optimizers["devices"] == 11
    assert optimizers["measure_points"] == ["Power"]
    assert len(optimizers["latest"]) == 11
    assert optimizers["latest"][0] == {"data": {"Power": 5}, "units": {"Power": "W"}}

    assert probes["COLLECTOR"]["measure_points"] == {"error": "device not supported"}
    assert probes["COLLECTOR"]["latest"] == [{"error": "device not supported"}]

    typed = [
        call.args
        for call in SILENT["async_get_device_latest"].call_args_list
        if len(call.args) > 1 and call.args[1] == "OPTIMIZER"
    ]
    assert [len(sns) for sns, _ in typed] == [10, 1]
    assert "OPT0" not in str(diagnostics)


async def test_diagnostics_skip_the_probe_when_every_device_reports(hass, hass_client) -> None:
    entry = await _setup(hass, **HYBRID)
    with patched_client(**HYBRID):
        diagnostics = await diagnostics_helper.get_diagnostics_for_config_entry(
            hass, hass_client, entry
        )

    assert diagnostics["probe_silent_devices"] == []
