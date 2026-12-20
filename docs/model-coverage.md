# Model coverage

App catalogue: NOMA iQ 6.9.1 (167). Controls are created from each device's reported properties and capabilities.

| Model | App name | Implementation status |
|---|---|---|
| `purifier-prod` | Air Purifier | Ayla profile implemented |
| `plug-1` | Wall Plug - Single Outlet | Ayla profile implemented |
| `plug-2` | Wall Plug - Dual Outlet | Ayla profile implemented |
| `pwrstrip-4` | Power Bar | Ayla profile implemented |
| `a19-white` | A19 White Ambiance bulb | Ayla profile implemented |
| `a19-edison` | Edison White Ambiance bulb | Ayla profile implemented; see Edison validation below |
| `b11-chandelier` | Chandelier White Ambiance bulb | Ayla profile implemented |
| `par20-color` | PAR20 Multi-colour bulb | Ayla profile implemented |
| `a19-color` | A19 Multi-colour bulb | Ayla profile implemented |
| `gu10-color` | GU10 Multi-colour bulb | Ayla profile implemented |
| `5m-color` | Light Strip (5m) | Ayla profile implemented |
| `port-ac` | Portable AC | Ayla profile implemented |
| `port8k-ac` | Portable AC 8K | Ayla profile implemented |
| `port10k-ac` | Portable AC 10K | Ayla profile implemented |
| `win-ac` | Window AC | Ayla profile implemented |
| `a19-grow` | A19 Grow Light | Ayla profile implemented; Growing/Flowering spectrum select |
| `br30-grow` | BR30 Grow Light | Ayla profile implemented; Growing/Flowering spectrum select |
| `t5-grow` | 2ft Grow Light | Ayla profile implemented; Growing/Flowering spectrum select |
| `ultra-humidifier` | Ultrasonic Humidifier | Ayla profile implemented |
| `ultra-humidifier-dhp` | Ultrasonic Humidifier | Ayla profile implemented |
| `dehum` | Dehumidifier | Ayla profile implemented |
| `ceiling-fan` | Ceiling Fan | Ayla profile implemented |
| `water-leak` | Flood Sensor | Ayla profile implemented |
| `gdo` | Garage Door Opener | Ayla profile implemented |
| `water-controller` | Water Controller Hub | Ayla profile implemented |
| `doorwin` | Door and Window Sensor | Ayla profile implemented |
| `fm11-color` | Flush Mount Light 11 | Ayla profile implemented |
| `fm18-color` | Flush Mount Light 18 | Ayla profile implemented |
| `co-detector` | Smoke/CO Alarm | Excluded: Tuya-backed model; use a suitable Tuya integration |
| `smart-lock` | Smart Door Lock | Excluded: Tuya-backed model; use a suitable Tuya integration |
| `rgbic` | RGBIC light strip | Dedicated Ayla RGB/white/effect driver implemented |

29 model profiles have an Ayla entity path. The smart lock and Smoke/CO Alarm are deliberately excluded from NOMA Connect. Profile coverage does not mean every app function has been ported. Schedules, provisioning, firmware updates, pairing/deletion and cloud automation are not implemented. Grow-light spectrum uses the app Growing/Flowering `color_temp` values.

## Edison validation

Two Edison bulbs supplied live account, entity, and capability observations.
One bulb completed a LAN on/off, brightness, and device-readback test; its starting
power, brightness, and color-temperature values were restored. This test checked
protocol readbacks rather than visual light output and did not include an
Internet outage. The other model profiles are based on app inspection and offline
tests. Transport tests cover framing, hub routing, fallback, and session cleanup.
