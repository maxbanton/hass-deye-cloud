"""Tests for the tiered polling and rate-limit backoff."""

from __future__ import annotations

import logging

import pytest

from custom_components.deye_cloud.api import (
    DeyeCloudApiError,
    DeyeCloudRateLimitError,
    _retry_after,
)
from custom_components.deye_cloud.const import (
    ALERT_STALE_READS,
    ALERT_WINDOW,
    INVENTORY_INTERVAL,
    READBACK_WINDOW,
    STALE_DATA_TIMEOUT,
)
from custom_components.deye_cloud.poller import DeyePoller, _inverter_values, next_backoff


class FakeClient:
    """Counts calls so a test can assert what a poll actually costs."""

    def __init__(self) -> None:
        self.calls: dict[str, int] = {}
        self.fail_inventory = False
        self.rate_limit_latest = False
        self.fail_latest = False
        self.fail_points = False
        self.points = ["SOC", "Power"]
        self.rate_limited: set[str] = set()
        self.failing: set[str] = set()
        self.inverter_tou: list[dict] = [{"time": "01:00"}]
        self.extra_dynamic: dict = {}
        self.alerts: list[dict] = []
        self.alert_windows: list[tuple[str, int, int]] = []

    def _count(self, name: str) -> None:
        self.calls[name] = self.calls.get(name, 0) + 1
        if name in self.rate_limited:
            raise DeyeCloudRateLimitError("quota exceeded")
        if name in self.failing:
            raise DeyeCloudApiError("Connection error: 500")

    async def async_get_stations_with_devices(self):
        self._count("inventory")
        if self.fail_inventory:
            raise DeyeCloudApiError("boom")
        return [
            {
                "id": "1",
                "name": "Home",
                "deviceListItems": [{"deviceSn": "SN1", "deviceType": "INVERTER"}],
            }
        ]

    async def async_get_station_latest(self, station_id):
        self._count("station_latest")
        return {"generationPower": 1200}

    async def async_get_device_latest(self, device_sns):
        self._count("device_latest")
        if self.rate_limit_latest:
            raise DeyeCloudRateLimitError("slow down", 90)
        if self.fail_latest:
            raise DeyeCloudApiError("Connection error: 500")
        return {sn: {"data": {"Power": 1}, "units": {"Power": "W"}} for sn in device_sns}

    async def async_get_station_alerts(self, station_id, start, end):
        self._count("alerts")
        self.alert_windows.append((station_id, start, end))
        return self.alerts

    async def async_get_measure_points(self, device_sn, device_type):
        self._count("measure_points")
        if self.fail_points:
            raise DeyeCloudApiError("boom")
        return self.points

    async def async_get_system_config(self, device_sn):
        self._count("config")
        return {"energyPattern": "LOAD_FIRST"}

    async def async_get_battery_config(self, device_sn):
        self._count("config")
        return {"maxChargeCurrent": 40}

    async def async_get_tou(self, device_sn):
        self._count("config")
        return {"touAction": "on", "timeUseSettingItems": []}

    async def async_get_dynamic_config(self, device_sn):
        self._count("dynamic")
        result = {
            "gridChargeAmpere": 30,
            "solarSellAction": "off",
            "touAction": "off",
            **self.extra_dynamic,
        }
        if self.inverter_tou is not None:
            result["timeUseSettingItems"] = self.inverter_tou
        return result


@pytest.fixture
def poller():
    return DeyePoller(FakeClient(), config_interval=15)


async def test_first_poll_reads_every_tier(poller):
    data = await poller.async_poll()
    calls = poller.client.calls
    assert calls == {
        "inventory": 1,
        "station_latest": 1,
        "device_latest": 1,
        "measure_points": 1,
        "config": 3,
        "dynamic": 1,
        "alerts": 1,
    }
    assert data["devices"]["SN1"]["config"]["maxChargeCurrent"] == 40
    assert data["devices"]["SN1"]["measure_points"] == ["SOC", "Power"]
    assert poller.device_sns == ["SN1"]


async def test_second_poll_skips_inventory_and_config(poller):
    await poller.async_poll()
    await poller.async_poll()
    calls = poller.client.calls
    assert calls["inventory"] == 1  # hourly tier
    assert calls["config"] == 3  # slow tier
    assert calls["station_latest"] == 2  # fast tier
    assert calls["device_latest"] == 2  # fast tier


async def test_measure_points_are_read_once(poller):
    await poller.async_poll()
    poller._stations_read -= INVENTORY_INTERVAL
    await poller.async_poll()
    assert poller.client.calls["measure_points"] == 1


async def test_failed_measure_points_retry_on_the_next_inventory_refresh(poller):
    poller.client.fail_points = True
    data = await poller.async_poll()
    assert data["devices"]["SN1"]["measure_points"] is None
    await poller.async_poll()
    assert poller.client.calls["measure_points"] == 1
    poller.client.fail_points = False
    poller._stations_read -= INVENTORY_INTERVAL
    data = await poller.async_poll()
    assert poller.client.calls["measure_points"] == 2
    assert data["devices"]["SN1"]["measure_points"] == ["SOC", "Power"]


async def test_inverter_without_battery_skips_battery_and_tou_config(poller):
    poller.client.points = ["Power", "DailyActiveProduction"]
    data = await poller.async_poll()
    assert poller.client.calls["config"] == 1
    assert "dynamic" not in poller.client.calls
    assert "maxChargeCurrent" not in data["devices"]["SN1"]["config"]


async def test_inverter_read_wins_over_the_config_endpoints(poller):
    data = await poller.async_poll()
    config = data["devices"]["SN1"]["config"]
    assert config["gridChargeAmpere"] == 30
    assert config["solarSellAction"] == "off"
    assert config["touAction"] == "off"
    assert config["maxChargeCurrent"] == 40
    assert config["timeUseSettingItems"] == []


def test_inverter_read_uses_config_names_and_formats():
    values = _inverter_values(
        "SN1",
        {
            "battLow": 15,
            "workMode": "ZERO_EXPORT_TO_LOAD",
            "maxSellPower": 5990,
            "maxChargeCurrent": None,
            "touDays": ["SUNDAY", "MONDAY", "FRIDAY", "HOLIDAY"],
            "maxGridPower": 9000,
        },
    )
    assert values == {
        "battLowCapacity": 15,
        "maxSellPower": 5990,
        "touDays": ["MONDAY", "FRIDAY", "SUNDAY"],
    }


async def test_failed_dynamic_read_keeps_the_config_endpoints(poller):
    poller.client.failing.add("dynamic")
    data = await poller.async_poll()
    config = data["devices"]["SN1"]["config"]
    assert config["maxChargeCurrent"] == 40
    assert "gridChargeAmpere" not in config


def _inverter_slot(hhmm: str, soc: int) -> dict:
    return {
        "time": hhmm,
        "power": 6000,
        "soc": soc,
        "voltage": 49,
        "enableGridCharge": True,
        "enableGeneration": False,
        "enableSell": False,
    }


INVERTER_TOU = [_inverter_slot(f"{h}:00", 50 + h) for h in (0, 4, 8, 13, 17, 22)]


async def test_tou_table_comes_from_the_inverter_read(poller):
    poller.client.inverter_tou = INVERTER_TOU
    data = await poller.async_poll()
    slots = data["devices"]["SN1"]["config"]["timeUseSettingItems"]
    assert [slot["time"] for slot in slots] == ["0000", "0400", "0800", "1300", "1700", "2200"]
    assert slots[3] == {
        "time": "1300",
        "power": 6000,
        "soc": 63,
        "voltage": 49,
        "enableGridCharge": True,
        "enableGeneration": False,
    }
    assert data["devices"]["SN1"]["config"]["touAction"] == "off"


def _age_inverter(poller, seconds: float) -> None:
    poller._configs_read -= seconds
    poller._inverter = {
        sn: (read_at - seconds, table) for sn, (read_at, table) in poller._inverter.items()
    }


async def test_failed_inverter_read_keeps_its_last_tou_table(poller):
    poller.client.inverter_tou = INVERTER_TOU
    await poller.async_poll()
    poller.client.failing.add("dynamic")
    _age_inverter(poller, 15 * 60)
    data = await poller.async_poll()
    assert poller.client.calls["dynamic"] == 2
    assert data["devices"]["SN1"]["config"]["timeUseSettingItems"][0]["time"] == "0000"


async def test_kept_inverter_read_expires(poller):
    poller.client.inverter_tou = INVERTER_TOU
    await poller.async_poll()
    poller.client.failing.add("dynamic")
    _age_inverter(poller, 30 * 60)
    data = await poller.async_poll()
    assert data["devices"]["SN1"]["config"]["timeUseSettingItems"] == []


async def test_inverter_read_from_before_a_write_is_not_used(poller):
    poller.client.inverter_tou = INVERTER_TOU
    await poller.async_poll()
    poller.client.failing.add("dynamic")
    poller.request_config_catchup("SN1")
    data = await poller.async_poll()
    config = data["devices"]["SN1"]["config"]
    assert config["timeUseSettingItems"] == []
    assert config["touAction"] == "on"
    assert "gridChargeAmpere" not in config
    poller.client.failing.discard("dynamic")
    data = await poller.async_poll()
    assert data["devices"]["SN1"]["config"]["timeUseSettingItems"][0]["time"] == "0000"


async def test_inverter_read_is_current_until_a_write_or_expiry(poller):
    assert not poller.has_inverter_read("SN1")
    await poller.async_poll()
    assert poller.has_inverter_read("SN1")
    poller.request_config_catchup("SN1")
    assert not poller.has_inverter_read("SN1")
    config = await poller.async_read_inverter("SN1")
    assert config["touAction"] == "off"
    assert poller.has_inverter_read("SN1")
    _age_inverter(poller, 30 * 60)
    assert not poller.has_inverter_read("SN1")


async def test_confirmed_write_keeps_the_inverter_read_current(poller):
    await poller.async_poll()
    poller.request_config_catchup("SN1", {"touAction": "on"})
    assert poller.has_inverter_read("SN1")
    poller.client.failing.add("dynamic")
    data = await poller.async_poll()
    assert data["devices"]["SN1"]["config"]["touAction"] == "on"


async def test_confirmed_write_without_a_current_read_still_needs_one(poller):
    poller.request_config_catchup("SN1", {"touAction": "on"})
    assert not poller.has_inverter_read("SN1")


async def test_a_write_to_another_inverter_keeps_this_read(poller):
    await poller.async_poll()
    poller.request_config_catchup("SN2")
    assert poller.has_inverter_read("SN1")


async def test_inverter_read_adds_no_setting_config_did_not_return(poller):
    poller.client.failing.add("config")
    poller.client.inverter_tou = INVERTER_TOU
    poller.client.extra_dynamic = {"maxChargeCurrent": 35, "touDays": ["MONDAY"]}
    data = await poller.async_poll()
    assert data["devices"]["SN1"]["config"] == {
        "gridChargeAmpere": 30,
        "solarSellAction": "off",
        "touDays": ["MONDAY"],
    }


async def test_reading_the_inverter_before_any_config_poll(poller):
    config = await poller.async_read_inverter("SN1")
    assert config == {"gridChargeAmpere": 30, "solarSellAction": "off"}


async def test_inverter_tou_table_without_voltage_is_used(poller):
    poller.client.inverter_tou = [
        {k: v for k, v in slot.items() if k != "voltage"} for slot in INVERTER_TOU
    ]
    data = await poller.async_poll()
    slots = data["devices"]["SN1"]["config"]["timeUseSettingItems"]
    assert len(slots) == 6
    assert "voltage" not in slots[0]


@pytest.mark.parametrize(
    "items",
    [
        None,
        INVERTER_TOU[:5],
        [*INVERTER_TOU[:5], {"time": "22:00", "soc": 80}],
        [*INVERTER_TOU[:5], "22:00"],
    ],
)
async def test_incomplete_inverter_tou_table_keeps_config_tou(poller, items, caplog):
    poller.client.inverter_tou = items
    with caplog.at_level(logging.DEBUG):
        data = await poller.async_poll()
    assert data["devices"]["SN1"]["config"]["timeUseSettingItems"] == []
    assert ("Unexpected TOU table" in caplog.text) == (items is not None)


async def test_cached_config_still_served_when_tier_is_skipped(poller):
    await poller.async_poll()
    data = await poller.async_poll()
    assert data["devices"]["SN1"]["config"]["energyPattern"] == "LOAD_FIRST"


async def test_config_tier_fires_when_interval_elapsed(poller):
    await poller.async_poll()
    poller._configs_read -= 15 * 60
    await poller.async_poll()
    assert poller.client.calls["config"] == 6


async def test_inventory_tier_fires_when_interval_elapsed(poller):
    await poller.async_poll()
    poller._stations_read -= INVENTORY_INTERVAL
    await poller.async_poll()
    assert poller.client.calls["inventory"] == 2


async def test_write_triggers_config_catchup(poller):
    await poller.async_poll()
    poller._config_catchup = 3
    for _ in range(3):
        await poller.async_poll()
    assert poller.client.calls["config"] == 12  # 3 extra reads of 3 calls
    await poller.async_poll()
    assert poller.client.calls["config"] == 12  # burst over, back to slow tier


async def test_config_is_read_again_after_the_readback_window(poller):
    await poller.async_poll()
    poller.request_config_catchup("SN1")
    for _ in range(6):
        await poller.async_poll()
    assert poller.client.calls["config"] == 18  # 5 catch-up reads, then quiet
    poller._readback_due -= READBACK_WINDOW
    await poller.async_poll()
    await poller.async_poll()
    assert poller.client.calls["config"] == 21  # one read after the window


async def test_cached_inventory_survives_a_failed_refresh(poller):
    await poller.async_poll()
    poller._stations_read -= INVENTORY_INTERVAL
    poller.client.fail_inventory = True
    data = await poller.async_poll()
    assert data["devices"]["SN1"]["data"] == {"Power": 1}


async def test_last_device_data_survives_a_failed_read(poller):
    await poller.async_poll()
    poller.client.fail_latest = True
    data = await poller.async_poll()
    assert data["devices"]["SN1"]["data"] == {"Power": 1}
    assert data["devices"]["SN1"]["units"] == {"Power": "W"}
    assert poller.device_sns == ["SN1"]


async def test_device_data_expires_after_the_stale_timeout(poller):
    await poller.async_poll()
    sn_read, payload = poller._latest["SN1"]
    poller._latest["SN1"] = (sn_read - STALE_DATA_TIMEOUT, payload)
    poller.client.fail_latest = True
    data = await poller.async_poll()
    assert data["devices"]["SN1"]["data"] == {}
    assert poller.device_sns == []


async def test_first_read_failure_leaves_devices_without_data(poller):
    poller.client.fail_latest = True
    data = await poller.async_poll()
    assert data["devices"]["SN1"]["data"] == {}
    assert poller.device_sns == []


async def test_station_without_an_id_is_skipped(poller):
    stations = [
        {"name": "Unnamed", "deviceListItems": [{"deviceSn": "SN9"}]},
        {"stationId": "2", "deviceListItems": [{"deviceType": "INVERTER"}]},
    ]

    async def inventory():
        return stations

    poller.client.async_get_stations_with_devices = inventory
    data = await poller.async_poll()
    assert list(data["stations"]) == ["2"]
    assert data["devices"] == {}


async def test_failed_station_read_leaves_its_values_empty(poller):
    poller.client.failing.add("station_latest")
    data = await poller.async_poll()
    assert data["stations"]["1"]["data"] == {}
    assert data["devices"]["SN1"]["data"] == {"Power": 1}


async def test_failed_config_read_keeps_the_other_endpoints(poller):
    poller.client.failing |= {"config", "dynamic"}
    data = await poller.async_poll()
    assert data["devices"]["SN1"]["config"] == {}
    assert poller.config_read_at == {}


@pytest.mark.parametrize(
    "tier",
    [
        "inventory",
        "station_latest",
        "device_latest",
        "measure_points",
        "config",
        "dynamic",
        "alerts",
    ],
)
async def test_rate_limit_on_any_tier_stops_the_poll(poller, tier):
    poller.client.rate_limited.add(tier)
    with pytest.raises(DeyeCloudRateLimitError):
        await poller.async_poll()


async def test_rate_limit_on_inventory_refresh_is_not_hidden_by_the_cache(poller):
    await poller.async_poll()
    poller._stations_read -= INVENTORY_INTERVAL
    poller.client.rate_limited.add("inventory")
    with pytest.raises(DeyeCloudRateLimitError):
        await poller.async_poll()


# --- alerts ------------------------------------------------------------------


def _alert(sn="SN1", status=1, name="W3 Grid_Phase_Wrong"):
    return {"deviceSn": sn, "alertName": name, "level": 1, "status": status}


def _age_alerts(poller, seconds):
    for station_id in poller._alerts_tried:
        poller._alerts_tried[station_id] -= seconds


async def test_open_alerts_go_to_their_device(poller):
    poller.client.alerts = [
        _alert(),
        _alert(status=0, name="F13Grid_Mode_changed"),
        _alert(sn="BAT1", name="Battery fault"),
    ]
    data = await poller.async_poll()
    assert data["devices"]["SN1"]["alerts"] == [_alert()]


async def test_alerts_cover_the_longest_window_deye_allows(poller):
    await poller.async_poll()
    ((station_id, start, end),) = poller.client.alert_windows
    assert station_id == "1"
    assert end - start == ALERT_WINDOW


async def test_alerts_are_read_once_per_settings_interval(poller):
    await poller.async_poll()
    await poller.async_poll()
    assert poller.client.calls["alerts"] == 1
    _age_alerts(poller, poller.config_interval)
    await poller.async_poll()
    assert poller.client.calls["alerts"] == 2


async def test_alerts_are_not_rushed_by_a_write(poller):
    await poller.async_poll()
    poller.request_config_catchup("SN1")
    await poller.async_poll()
    assert poller.client.calls["alerts"] == 1


async def test_alerts_are_read_while_the_inverter_is_offline(poller):
    poller.client.fail_latest = True
    poller.client.alerts = [_alert()]
    data = await poller.async_poll()
    assert data["devices"]["SN1"]["data"] == {}
    assert data["devices"]["SN1"]["alerts"] == [_alert()]


async def test_failed_alert_read_waits_for_the_next_interval(poller):
    poller.client.failing.add("alerts")
    data = await poller.async_poll()
    assert data["devices"]["SN1"]["alerts"] is None
    await poller.async_poll()
    assert poller.client.calls["alerts"] == 1


async def test_cached_alerts_expire_after_repeated_failures(poller):
    poller.client.alerts = [_alert()]
    await poller.async_poll()
    poller.client.failing.add("alerts")
    for _ in range(ALERT_STALE_READS - 1):
        _age_alerts(poller, poller.config_interval)
        data = await poller.async_poll()
        assert data["devices"]["SN1"]["alerts"] == [_alert()]
    _age_alerts(poller, poller.config_interval)
    data = await poller.async_poll()
    assert data["devices"]["SN1"]["alerts"] is None
    poller.client.failing.clear()
    _age_alerts(poller, poller.config_interval)
    data = await poller.async_poll()
    assert data["devices"]["SN1"]["alerts"] == [_alert()]


async def test_one_failed_alert_read_keeps_alerts_however_long_it_took(poller):
    poller.client.alerts = [_alert()]
    await poller.async_poll()
    poller.client.failing.add("alerts")
    _age_alerts(poller, 100 * poller.config_interval)
    data = await poller.async_poll()
    assert data["devices"]["SN1"]["alerts"] == [_alert()]


def test_backoff_doubles_from_the_scan_interval():
    first = next_backoff(0, 180, None)
    assert first == 360
    assert next_backoff(first, 180, None) == 720


def test_retry_after_raises_the_backoff_floor():
    assert next_backoff(0, 180, 900) == 900


def test_backoff_is_capped():
    backoff = 0.0
    for _ in range(12):
        backoff = next_backoff(backoff, 180, None)
    assert backoff == 1800


# --- Retry-After -------------------------------------------------------------


@pytest.mark.parametrize(
    "headers,expected",
    [
        ({"Retry-After": "120"}, 120.0),
        ({"Retry-After": "soon"}, None),
        ({}, None),
        (None, None),
    ],
)
def test_retry_after_parsing(headers, expected):
    assert _retry_after(headers) == expected
