"""The inverter alert sensor."""

from unittest.mock import AsyncMock

import pytest
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

from .test_init import _setup

# The open alert from the station alert list in hass-deye-cloud issue #12.
PHASE = {
    "deviceSn": "SN1",
    "deviceId": "234567",
    "deviceType": "INVERTER",
    "alertName": "W3 Grid_Phase_Wrong",
    "protocolName": "ERR1",
    "alertCode": "2",
    "level": 1,
    "impact": 0,
    "alertStartTime": 1796939993,
    "alertEndTime": None,
    "status": 1,
    "alertId": "123456789",
}
OLDER = {
    **PHASE,
    "alertName": "F13Grid_Mode_changed",
    "level": 2,
    "alertStartTime": 1796900000,
    "alertId": "1",
}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    return


async def test_no_open_alert_reads_ok(hass: HomeAssistant) -> None:
    await _setup(hass)

    state = hass.states.get("sensor.deye_alert")
    assert state.state == "OK"
    assert state.attributes["alerts"] == []
    assert state.attributes["friendly_name"] == "Deye INVERTER Alert"


async def test_newest_open_alert_is_the_state(hass: HomeAssistant) -> None:
    await _setup(hass, async_get_station_alerts=AsyncMock(return_value=[OLDER, PHASE]))

    state = hass.states.get("sensor.deye_alert")
    assert state.state == "W3 Grid_Phase_Wrong"
    assert state.attributes["alerts"] == [
        {"name": "W3 Grid_Phase_Wrong", "level": "warning", "since": "2026-12-10T21:59:53+00:00"},
        {"name": "F13Grid_Mode_changed", "level": "failure", "since": "2026-12-10T10:53:20+00:00"},
    ]


async def test_alert_without_a_name_or_start_time(hass: HomeAssistant) -> None:
    bare = {"deviceSn": "SN1", "alertCode": "7", "level": 9, "alertStartTime": "-", "status": 1}
    await _setup(hass, async_get_station_alerts=AsyncMock(return_value=[bare]))

    state = hass.states.get("sensor.deye_alert")
    assert state.state == "7"
    assert state.attributes["alerts"] == [{"name": "7", "level": None, "since": None}]


async def test_alert_stays_available_while_the_inverter_is_silent(hass: HomeAssistant) -> None:
    entry = await _setup(hass, async_get_station_alerts=AsyncMock(return_value=[PHASE]))
    coordinator = entry.runtime_data
    data = coordinator.data
    data["devices"]["SN1"]["data"] = {}
    coordinator.async_set_updated_data(data)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.deye_alert").state == "W3 Grid_Phase_Wrong"
    assert hass.states.get("sensor.deye_soc").state == STATE_UNAVAILABLE


async def test_alert_is_unavailable_when_alerts_could_not_be_read(hass: HomeAssistant) -> None:
    entry = await _setup(hass)
    coordinator = entry.runtime_data
    data = coordinator.data
    data["devices"]["SN1"]["alerts"] = None
    coordinator.async_set_updated_data(data)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.deye_alert").state == STATE_UNAVAILABLE
