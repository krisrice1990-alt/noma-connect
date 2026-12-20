<div align="center">

<img src="custom_components/noma_connect/brand/logo.png" alt="NOMA Connect" width="800">

[![Marketplace Default](https://img.shields.io/badge/MARKETPLACE-DEFAULT-41BDF5?style=for-the-badge&logo=home-assistant&logoColor=white&labelColor=555555)](https://www.home-assistant.io/integrations/marketplace/)
[![Minimum Home Assistant 2026.12.2](https://img.shields.io/badge/HOME%20ASSISTANT-2026.12.2%2B-41BDF5?style=for-the-badge&logo=home-assistant&logoColor=white&labelColor=555555)](https://www.home-assistant.io/)
[![Latest release](https://img.shields.io/github/v/release/krisrice1990-alt/noma-connect?style=for-the-badge&logo=github&logoColor=white&label=RELEASE&labelColor=555555&color=22C55E)](https://github.com/krisrice1990-alt/noma-connect/releases)
[![Downloads](https://img.shields.io/github/downloads/krisrice1990-alt/noma-connect/total?style=for-the-badge&logo=github&logoColor=white&label=DOWNLOADS&labelColor=555555&color=8A2BE2)](https://github.com/krisrice1990-alt/noma-connect/releases)

</div>

## What It Does

NOMA Connect lets you control NOMA Advanced Christmas and NOMA iQ devices from
Home Assistant. Devices stay paired with their official apps. Local control is
used first, with cloud fallback available in the default **Auto** mode.

## Features

- Christmas Gen 1 Wi-Fi strings and Smart 2.0 hub products.
- Light power, brightness, RGB colors, presets, effects, animation, and speed.
- iQ lighting, plugs, power bars, climate devices, fans, air purifiers, garage
  doors, watering controllers, and contact/leak sensors.
- Christmas hub connection diagnostics and iQ Wi-Fi signal strength where supported.
- Both product families in one integration, using shared or separate app logins.

See [supported models and functions](docs/model-coverage.md) for device coverage.

## Requirements

- Home Assistant 2026.12.2 or newer.
- Devices already added to the NOMA Advanced Christmas or NOMA iQ app.
- The corresponding app account and Internet access for setup and discovery.
- Home Assistant and the devices connected to a network that allows local communication.
  See [network requirements](docs/local-control.md#network-requirements) for details.

## Installation

### Marketplace

[![Open NOMA Connect in your Home Assistant Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=krisrice1990-alt&repository=noma-connect&category=integration)

NOMA Connect is included in the default Marketplace catalog.

1. Open **Settings → Marketplace** and search for **NOMA Connect**.
2. Open **NOMA Connect** and select **Install**.
3. Restart Home Assistant if prompted.
4. Open **Settings → Devices & services → Add integration → NOMA Connect**.

For a ZIP installation, follow the [manual installation guide](INSTALL.md#new-installation).

## Setup

1. Select **Advanced Christmas only**, **NOMA iQ only**, or **Both services**.
2. Enter the selected app account's email and password.
3. If using both services, choose whether they share the same login. Otherwise,
   enter each app's credentials separately.
4. Use the newly added entities from your dashboard or automations.

Use **Configure** on the integration to change account settings or connection mode.
See [account setup details](docs/account-authentication.md) for shared logins and reauthentication.

### Connection mode

| Mode | Behavior |
| --- | --- |
| **Auto** (default) | Uses local control first and cloud fallback when needed. |
| **Local only** | Uses LAN for commands after load. The read-only account snapshot still refreshes so official-app changes can sync. MQTT and cloud command fallback stay off. |

Select **Configure → Connection mode** to change it.
See [local control](docs/local-control.md) for discovery, cached devices, and network settings.

### Using the lights

Use the light entity for power, brightness, color, and effects. Christmas products
also provide **Color preset**, **Animation**, and **Speed** controls.
See the [Christmas controls guide](docs/christmas-controls.md) for presets and group control.

Changes made in the official app sync back for brightness, color, preset,
animation, and speed. Hub products report their state directly. Direct Wi-Fi
(Gen 1) strings do not report those fields back, so the account snapshot
refreshes them on the regular poll, including while LAN control is healthy
and in Local only. A change made in Home Assistant is protected from a stale
snapshot for a short window first. If the snapshot already matches the live
value, that protection ends immediately. Gen 1 power has no snapshot field
and the app has no status query for direct strings, so power for those
strings follows Home Assistant commands until the string itself reports a
`switch` change. Direct `color` reports update Gen 1 colour when the string
sends them. Some hub strings report no usable color; solid presets show the
preset color, and a custom color is shown when the account snapshot carries
one. Hub commands show the requested state immediately and still wait for a
matching report before the Home Assistant service call succeeds. Local only
keeps commands on LAN and does not start MQTT.

## Updating

Update through the Marketplace and restart Home Assistant when prompted. Keep the
existing integration entry; account, device, and entity IDs are preserved.
See [manual updates and prereleases](INSTALL.md#updating-an-existing-noma-connect-installation)
for other update options.

## Troubleshooting

| Problem | What to check |
| --- | --- |
| Sign-in fails | Confirm the login works in the selected app. Use separate credentials if the two apps have different passwords. |
| A device is unavailable | Check its power and network connection. See [local connection troubleshooting](docs/local-control.md#connection-troubleshooting). |
| An iQ control is missing | Check the device's [supported model and functions](docs/model-coverage.md). Entities follow reported capabilities. |
| Unsure what a hub sensor means | See [Method, Local, Cloud, and child connections](docs/hub-availability.md). |

## More Information

- [Installation and updating](INSTALL.md)
- [Account setup and authentication](docs/account-authentication.md)
- [Christmas controls and light groups](docs/christmas-controls.md)
- [Local control and network settings](docs/local-control.md)
- [Supported models and functions](docs/model-coverage.md)
- [Device manufacturer and model labels](docs/device-metadata.md)

## Support

- Donate: [PayPal](https://paypal.me/ricearoni420)

[Report an issue](https://github.com/krisrice1990-alt/noma-connect/issues) with your
Home Assistant version, device model, and steps to reproduce the problem.
Leave passwords, tokens, and account credentials out of reports.

<details>
<summary>Credits and source projects</summary>


NOMA Connect builds on [the original NOMA Advanced Christmas integration](https://github.com/krisrice1990-alt/noma-connect/tree/d2c9097) and the NOMA iQ work shared by the community. Thanks to the original authors and contributors for making their implementations available.

| Project / contributor | Contribution or reference used |
| --- | --- |
| [mnfjorge/hacs-nomaiq](https://github.com/mnfjorge/hacs-nomaiq) | Base for the iQ integration, including its original garage-door and light support. |
| [tszulc/hacs-nomaiq](https://github.com/tszulc/hacs-nomaiq) | Device snapshots, coordinator structure, and humidity-device patterns consulted and adapted for the iQ backend. |
| [bains9/hacs-nomaiq](https://github.com/bains9/hacs-nomaiq) | Reference for ceiling-fan controls, fan-light white-temperature indices, and paired watering-zone switches. |
| [infovirtuel/hacs-nomaiq](https://github.com/infovirtuel/hacs-nomaiq) | Color-light implementation reference. NOMA Connect's RGB encoding was checked independently against the app. |
| [lyntoo/ha-noma-iq](https://github.com/lyntoo/ha-noma-iq) | Reference for air-conditioner models, operating modes, and fan-speed mappings. |
| [williamcadev/hacs-nomaiq](https://github.com/williamcadev/hacs-nomaiq) and [upstream PR #5](https://github.com/mnfjorge/hacs-nomaiq/pull/5) | Reference for door/window contact state and battery properties. |
| [goofee76/hacs-nomaiq](https://github.com/goofee76/hacs-nomaiq) | Dehumidifier implementation consulted to corroborate property mappings. |
| [gravyflex/noma-iq-homeassistant](https://github.com/gravyflex/noma-iq-homeassistant) | Dehumidifier controls, modes, and alarm-property reference. |
| [M-underscore-at/hacs-nomaiq](https://github.com/M-underscore-at/hacs-nomaiq) | Additional humidifier, dehumidifier, and property-driven switch implementation reviewed during the model audit. |
| [rewardone/ayla-iot-unofficial](https://github.com/rewardone/ayla-iot-unofficial) | Ayla cloud client library used by NOMA Connect's iQ backend. |

The original iQ base is GPL-3.0; this repository includes the
[GPL-3.0 license](LICENSE). See [detailed attribution and inspected commits](docs/attribution.md)
for provenance, and [brand artwork sources](docs/branding/SOURCE.md)
for the logo. Vendor apps were studied for interoperability; their proprietary
source code and APKs are not distributed in this repository.

</details>

NOMA trademarks belong to their owners. This project is not affiliated with NOMA,
Canadian Tire, or Gemmy. See [GPL-3.0](LICENSE) for licensing.
