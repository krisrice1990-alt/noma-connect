# Model coverage

App catalogue: NOMA iQ 6.9.1 (167). Profiles are based on code inspection and offline validation, with the limited Edison live evidence identified below. This is not physical-device certification. Capabilities require matching reported properties.

| Model | App name | Implementation status |
|---|---|---|
| `purifier-prod` | Air Purifier | Ayla profile implemented; no live device test |
| `plug-1` | Wall Plug - Single Outlet | Ayla profile implemented; no live device test |
| `plug-2` | Wall Plug - Dual Outlet | Ayla profile implemented; no live device test |
| `pwrstrip-4` | Power Bar | Ayla profile implemented; no live device test |
| `a19-white` | A19 White Ambiance bulb | Ayla profile implemented; no live device test |
| `a19-edison` | Edison White Ambiance bulb | Ayla profile implemented; one bulb has a live LAN on/off, brightness, and readback test; see evidence limits below |
| `b11-chandelier` | Chandelier White Ambiance bulb | Ayla profile implemented; no live device test |
| `par20-color` | PAR20 Multi-colour bulb | Ayla profile implemented; no live device test |
| `a19-color` | A19 Multi-colour bulb | Ayla profile implemented; no live device test |
| `gu10-color` | GU10 Multi-colour bulb | Ayla profile implemented; no live device test |
| `5m-color` | Light Strip (5m) | Ayla profile implemented; no live device test |
| `port-ac` | Portable AC | Ayla profile implemented; no live device test |
| `port8k-ac` | Portable AC 8K | Ayla profile implemented; no live device test |
| `port10k-ac` | Portable AC 10K | Ayla profile implemented; no live device test |
| `win-ac` | Window AC | Ayla profile implemented; no live device test |
| `a19-grow` | A19 Grow Light | Ayla profile implemented; no live device test; spectrum selection pending |
| `br30-grow` | BR30 Grow Light | Ayla profile implemented; no live device test; spectrum selection pending |
| `t5-grow` | 2ft Grow Light | Ayla profile implemented; no live device test; spectrum selection pending |
| `ultra-humidifier` | Ultrasonic Humidifier | Ayla profile implemented; no live device test |
| `ultra-humidifier-dhp` | Ultrasonic Humidifier | Ayla profile implemented; no live device test |
| `dehum` | Dehumidifier | Ayla profile implemented; no live device test |
| `ceiling-fan` | Ceiling Fan | Ayla profile implemented; no live device test |
| `water-leak` | Flood Sensor | Ayla profile implemented; no live device test |
| `gdo` | Garage Door Opener | Ayla profile implemented; no live device test |
| `water-controller` | Water Controller Hub | Ayla profile implemented; no live device test |
| `doorwin` | Door and Window Sensor | Ayla profile implemented; no live device test |
| `fm11-color` | Flush Mount Light 11 | Ayla profile implemented; no live device test |
| `fm18-color` | Flush Mount Light 18 | Ayla profile implemented; no live device test |
| `co-detector` | Smoke/CO Alarm | Excluded: Tuya-backed model; use a suitable Tuya integration |
| `smart-lock` | Smart Door Lock | Excluded: Tuya-backed model; use a suitable Tuya integration |
| `rgbic` | RGBIC light strip | Dedicated Ayla RGB/white/effect driver implemented; no live test |

29 model profiles have an Ayla entity path. The smart lock and Smoke/CO Alarm are deliberately excluded from NOMA Connect. Profile coverage does not mean every app function has been ported. Schedules, provisioning, firmware updates, pairing/deletion and cloud automation are not implemented. Grow-light spectrum selection remains pending.

## Limited live Edison evidence

Two Edison bulbs supplied live account/entity and reported-capability observations.
One bulb subsequently completed a LAN on/off and brightness command/readback test,
with its starting power, brightness, and color-temperature values restored.
Visual confirmation of emitted light and an Internet-outage test were not performed.
This test does not establish physical compatibility for the other model profiles.
See [local control](local-control.md#scope-and-evidence) for transport evidence.
