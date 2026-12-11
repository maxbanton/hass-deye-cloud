# Deye Cloud for Home Assistant

[![HACS](https://img.shields.io/badge/HACS-Default-41BDF5.svg)](https://hacs.xyz)
[![Release](https://img.shields.io/github/v/release/maxbanton/hass-deye-cloud)](https://github.com/maxbanton/hass-deye-cloud/releases)
[![Tests](https://github.com/maxbanton/hass-deye-cloud/actions/workflows/tests.yml/badge.svg)](https://github.com/maxbanton/hass-deye-cloud/actions/workflows/tests.yml)
[![Validate](https://github.com/maxbanton/hass-deye-cloud/actions/workflows/validate.yml/badge.svg)](https://github.com/maxbanton/hass-deye-cloud/actions/workflows/validate.yml)
[![License](https://img.shields.io/github/license/maxbanton/hass-deye-cloud)](LICENSE)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2024.12%2B-41BDF5.svg)](https://www.home-assistant.io)

Home Assistant integration for Deye solar inverters and hybrid energy storage
systems, using the official [Deye Cloud OpenAPI](https://developer.deyecloud.com/).

## Why this exists

The usual way to get a Deye inverter into Home Assistant is a local connection:
the [Solarman](https://github.com/StephanJoubert/home_assistant_solarman)
integrations talk Modbus to the WiFi data logger over TCP port `8899`.

On newer loggers that no longer works. Since a firmware update Deye began rolling
out across its loggers in mid-2024, port `8899` has been filtered. The simple
Modbus mode is gone and the logger only accepts the full Solarman V5 handshake (some
batches also add TLS on the cloud port). On the current WiBLE generation the
local port is closed entirely, the local integrations fail to connect, and there
is no firmware rollback.

The remaining local options need extra hardware: an ESP32 with an RS485 adapter
wired to the inverter's Modbus port, or SolarAssistant on a Pi. Those are the
better choice if you want fully local, low-latency data.

This integration is for the other case: you just want the numbers in Home
Assistant without adding hardware. It uses Deye's official Cloud API, so any
inverter that already reports to the Deye Cloud app works with nothing more than
developer API credentials.

## This integration is cloud-dependent

The trade-offs:

- It needs the internet and Deye's cloud. If your connection or Deye Cloud is
  down, entities go unavailable and controls will not apply.
- Data is not real time. Loggers upload to the Deye Cloud roughly every 3 to 5
  minutes, so that is the real granularity no matter how often this integration
  polls. It is not suitable for fast automations.
- It depends on Deye's API availability and quotas, and needs a developer
  application (App ID and Secret) from the Deye Cloud developer portal.
- Controls are best effort. Commands are asynchronous and confirmed against the
  cloud order status, but still depend on the cloud round trip.

If you need real-time data or operation that survives an internet or cloud
outage, use a local option (RS485 with ESP32, or SolarAssistant) instead.

## Who it's for

- Good fit: you want your inverter's numbers in Home Assistant with no extra
  hardware and no wiring, for dashboards, energy tracking and occasional control.
- Not the right tool: you need sub-minute data, second-by-second automations or
  operation that keeps working during an internet or cloud outage. Use a local
  option for that.

## Features

- Cloud polling of station and device measure points, discovered dynamically
  from the API, so new fields from a firmware update show up automatically.
- Units come straight from the API payload, with correct device and state
  classes, so energy sensors feed the Energy dashboard and long-term statistics.
- Controls on the device page. Time Of Use is exposed slot by slot: for each of
  the six slots a **SOC** target and a **Time Start**, with **Power**, **Voltage**,
  **Grid Charge** and **Generator** available per slot too (disabled by default,
  enable any you need). Alongside them are the **Battery DC Charge Current** and
  **Grid Charge Current** numbers, an **Energy Pattern** select (Load First /
  Battery First) and the **Time Of Use** master switch. Battery DC Discharge
  Current, Low Battery SOC, Solar Sell and Max Sell Power are provided but
  disabled by default. A `set_tou_schedule` action writes the whole table in
  one call, and `set_grid_peak_shaving` controls grid peak shaving. Commands are
  asynchronous and confirmed against the order status.
- Entities follow what each inverter actually has. The integration reads the
  measure points Deye defines for the inverter's product and only the settings
  the inverter reports, so a string (on-grid) inverter gets no battery or Time Of
  Use controls, and station fields a plant does not have (battery, grid meter)
  are left out. Anything that shows up later is added without a restart.
- Inputs are validated only against universal limits (SOC 0-100, slot times kept
  in ascending order). Per-model limits are left to the inverter, which is the
  authority: values it will not accept are rejected with a visible error rather
  than silently dropped.
- An **Alert** sensor per inverter shows the newest open alert as Deye Cloud
  names it (for example `W3 Grid_Phase_Wrong`), or `OK` when there is none. All
  open alerts, with their level and start time, are in its `alerts` attribute.
  It keeps updating while the inverter is offline.
- Non-essential sensors are disabled by default (enable any from the entity
  settings); the essentials (SOC, powers, temperatures, key energies) stay on.

## Time Of Use control

The inverter's Time Of Use table has six slots. Each slot has a start time, a
battery **SOC** target, a **Power** limit and **Grid Charge** / **Generator**
flags (a per-slot **Voltage** target is used instead of SOC when the inverter is
in voltage mode, for lead-acid or no-BMS batteries). When Time Of Use is on, the
inverter holds the battery to each slot's SOC for that part of the day: it
charges up to it and discharges down to it.

This integration exposes the table directly as entities, so you set each value
the way you set anything else in Home Assistant:

- **Time Of Use** (switch) turns the schedule on or off. It must be on for the
  slots to apply. Deye Cloud clears the days of the week when Time Of Use is
  turned off, so turning it on again runs it every day. To run it on some
  days only, use the **`deye_cloud.set_tou_days`** action.
- **TOU Slot N SOC** (number, N = 1-6) is the battery level to hold in that slot.
- **TOU Slot N Time Start** (time, N = 1-6) is when the slot begins. Each slot's
  end is the next slot's start, and times are kept in ascending order.
- **TOU Slot N Power / Voltage / Grid Charge / Generator** are provided too but
  disabled by default; enable the ones you want to control per slot.

Editing one entity rewrites only that field of that slot and leaves the other
five untouched.

Drive the SOC targets from automations, for example more reserve in winter and
more solar headroom in summer:

```yaml
# Summer: lower the held level in every slot so the battery leaves room for solar
service: number.set_value
target:
  entity_id:
    - number.deye_tou1_soc
    - number.deye_tou2_soc
    - number.deye_tou3_soc
    - number.deye_tou4_soc
    - number.deye_tou5_soc
    - number.deye_tou6_soc
data:
  value: 30
```

To write several slots at once (times, powers, flags included), use the
**`deye_cloud.set_tou_schedule`** action. It takes six slots in order, as the
inverter stores them. A field you leave out, or an empty slot `{}`, keeps its
current value, including edits that have not read back from the cloud yet. Pick
the inverter with `device_id` (or `device_sn`) when you have more than one:

```yaml
action: deye_cloud.set_tou_schedule
data:
  slots:
    - time: "01:00"
      batt: 100
      grid_charge: true
    - time: "05:00"
      batt: 60
    - {}
    - {}
    - {}
    - {}
```

Or configure Time Of Use on the **inverter's own screen** and turn the
**Time Of Use** switch off here, so the integration never changes your schedule.

### Time Of Use card

The integration includes a dashboard card that lays out the table like the
inverter's Work Mode screen and saves your changes in one write. There is nothing
extra to install: Home Assistant loads the card together with the integration.

![Time Of Use card](https://raw.githubusercontent.com/maxbanton/hass-deye-cloud/main/docs/tou-card.png)

Add it from the dashboard editor (**Add card**, then search for **Deye Cloud Time
Of Use**), or in YAML:

```yaml
type: custom:deye-cloud-tou-card
```

`device` picks the inverter when you have more than one, and `title` replaces the
heading. Both can be set in the card editor.

The integration adds the card to your dashboard resources (**Settings >
Dashboards > ⋮ > Resources**), keeps it on the installed version and removes it
when the last Deye Cloud entry is deleted. If your resources are managed in YAML,
it loads the card with the Home Assistant frontend instead: after installing or
updating, reload the page, or close the Home Assistant app completely and open it
again.

- Changes are collected until you press **Save**, then written with
  `deye_cloud.set_tou_schedule`, sending only the fields you changed.
  **Discard** drops them.
- Each slot ends where the next one starts, so changing a slot's end time moves
  the next slot's start, as on the inverter. Times have to be in 5-minute steps
  and stay in order.
- Saved values show right away; the cloud confirms them within a few minutes.
- The slot that applies right now is highlighted. Times follow the time format
  in your Home Assistant profile.
- The preview in the card editor is read-only.

The [Deye Local](https://github.com/maxbanton/hass-deye-local) integration has
its own card, **Deye Local Time Of Use**, and both can be used side by side for
different inverters.

## Grid charge current

**Grid Charge Current** (number) caps the part of the battery charge current that
comes from the grid, as on the inverter's Battery Setting screen. **Battery DC
Charge Current** is a separate limit on the total charge current from every
source, PV included.

The Deye Cloud has no plain endpoint for it, so it is read with a request the
cloud passes on to the inverter. It is only made for inverters with a
battery, on the same interval as the other inverter settings.

## Grid peak shaving

With grid peak shaving on, the inverter keeps the power it draws from the grid
under a limit and covers the rest from the battery and PV. Set it with the
**`deye_cloud.set_grid_peak_shaving`** action, for example a low limit by day and
a higher one at night so the battery can still recharge:

```yaml
action: deye_cloud.set_grid_peak_shaving
data:
  enabled: true
  power: 3000
```

`power` is in watts; leave it out to keep the limit the inverter has. The Deye
Cloud API has no field that reports peak shaving. Its registers can only be read
as raw Modbus, at addresses that differ between models, so there is no entity for it.
The inverter confirms each command, and a refused one raises an error.

## Installation (HACS)

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=maxbanton&repository=hass-deye-cloud&category=integration)

Or search in HACS:

1. In HACS, search for **Deye Cloud**.
2. Install it and restart Home Assistant.
3. Go to **Settings > Devices & services > Add integration** and pick **Deye Cloud**.

## Configuration

Create an application at
[developer.deyecloud.com](https://developer.deyecloud.com/) with *Station and
Device Monitoring* and *Commission Control* permissions, then provide:

| Field | Description |
|-------|-------------|
| Region | `Europe, EMEA, Asia-Pacific`, `Americas` or `India` |
| App ID and App Secret | From your Deye developer application |
| Email and Password | Your Deye Cloud account login |

### Polling and API usage

Deye meters the Cloud OpenAPI per app: 100,000 calls a month are free, and the
developer portal's [Usage](https://developer.deyecloud.com/usage) page shows how
many your app has made. This integration is deliberately frugal with calls. It
polls in tiers: measurements every cycle, the station and device inventory
hourly, and inverter settings (system, battery, grid charge, Time Of Use) and
alerts only every few minutes, plus a short burst of settings re-reads right after
this integration writes a setting.

Two intervals are adjustable under
**Settings > Devices & services > Deye Cloud > Configure**:

| Option | Default | What it controls |
|--------|---------|------------------|
| Measurement poll interval | 180 s | How often live station and device data is read |
| Inverter settings poll interval | 15 min | How often system, battery, grid charge and Time Of Use settings and alerts are re-read |

Loggers upload to the Deye Cloud every 1 to 5 minutes, depending on the logger,
and a reading shows up in the API about a minute after that, so polling faster
than every 2 minutes gains little and costs quota. A single inverter with a
battery polled every 2 minutes makes about 1,600 calls a day, around half the
free quota; the 3-minute default makes fewer.

If the API answers with a rate limit or reports the quota used up, polling backs
off automatically (doubling up to 30 minutes) and returns to normal once the
limit clears.

## Reporting a problem

Open an [issue](https://github.com/maxbanton/hass-deye-cloud/issues/new/choose)
and attach the diagnostics file: **Settings > Devices & services > Deye Cloud**,
three-dot menu on the entry, **Download diagnostics**. It holds what the cloud
returns for your inverter (model, measure points, settings) with your
credentials, serial numbers and location removed, which is usually what it takes
to support a model the author does not own.

## Removing the integration

1. Go to **Settings > Devices & services**, open **Deye Cloud**, and use the
   three-dot menu on the entry to **Delete** it. That removes its devices,
   entities and history.
2. In HACS, open **Deye Cloud** and choose **Remove** to delete the files.
3. Restart Home Assistant.

Deleting the integration does not change anything on the inverter. Settings
written while it was installed (Time Of Use, battery set-points) stay as they
are, so review them on the inverter if you want the previous values back. The
developer application stays on your Deye account until you delete it in the
[developer portal](https://developer.deyecloud.com/).

## Requirements

- A Deye Cloud developer application (App ID and App Secret).
- Home Assistant 2024.12 or newer.

## Disclaimer

This integration is provided as is, without warranty of any kind. It can change
inverter and battery settings, so use it at your own risk. The author is not
responsible for any misuse, damage, data loss or any other consequences
resulting from its use.

## License

MIT, see [LICENSE](LICENSE).
