"""Constants for the Deye Cloud integration."""

from __future__ import annotations

DOMAIN = "deye_cloud"

# Entity id prefix (kept short and stable so history survives renames).
ID_PREFIX = "deye"

# Config keys
CONF_APP_ID = "app_id"
CONF_APP_SECRET = "app_secret"
CONF_EMAIL = "email"
CONF_PASSWORD = "password"
CONF_REGION = "region"

# Option keys
CONF_SCAN_INTERVAL = "scan_interval"
CONF_CONFIG_INTERVAL = "config_interval"

# Loggers upload to the Deye Cloud roughly every 3-5 minutes, so polling faster
# than that returns the same values and only burns API quota.
DEFAULT_SCAN_INTERVAL = 180  # seconds
MIN_SCAN_INTERVAL = 30
MAX_SCAN_INTERVAL = 3600

# Inverter configuration (system/battery/TOU) only changes when something writes
# it, so it is read on a slow tier plus a forced re-read after our own writes.
DEFAULT_CONFIG_INTERVAL = 15  # minutes
MIN_CONFIG_INTERVAL = 1
MAX_CONFIG_INTERVAL = 1440

# The station/device inventory is near-static; re-read it only for discovery.
INVENTORY_INTERVAL = 3600  # seconds

# Polls that re-read config after a write, so an optimistic value converges on
# the cloud read-back (which lags a write by a minute or two).
CONFIG_CATCHUP_POLLS = 5

# A config read this long after a write is taken as the inverter's real value,
# so a pending write that was clamped or rejected stops being shown or re-sent.
READBACK_WINDOW = 300  # seconds

# How long last-known device measurements are served when /device/latest fails,
# so a transient cloud error does not blank every device entity for a poll.
STALE_DATA_TIMEOUT = 900  # seconds

# Deye matches the alert list on each alert's start time and accepts at most 180
# days, so an alert open longer than this is not returned.
ALERT_WINDOW = 180 * 86400  # seconds

# Alerts are read on the settings tier; the last list read is served until this
# many reads in a row have failed, then the alert sensor goes unavailable.
ALERT_STALE_READS = 3

# Upper bound for the rate-limit backoff.
MAX_BACKOFF_INTERVAL = 1800  # seconds

REGION_EU = "eu"
REGION_US = "us"
REGION_INDIA = "india"

REGIONS = {
    REGION_EU: {
        "name": "Europe, EMEA, Asia-Pacific",
        "base_url": "https://eu1-developer.deyecloud.com/v1.0",
    },
    REGION_US: {
        "name": "Americas",
        "base_url": "https://us1-developer.deyecloud.com/v1.0",
    },
    REGION_INDIA: {
        "name": "India",
        "base_url": "https://india-developer.deyecloud.com/v1.0",
    },
}

TOU_SLOT_COUNT = 6
TOU_FIELDS = ("time", "power", "soc", "voltage", "enableGridCharge", "enableGeneration")
WEEKDAYS = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]
