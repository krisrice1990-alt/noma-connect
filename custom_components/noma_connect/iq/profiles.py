"""App-derived model routing; a catalogue entry is not proof of capabilities."""

from __future__ import annotations
from dataclasses import dataclass
from .model import DeviceState, boolean

LIGHT_MODELS = frozenset(
    {
        "a19-white",
        "a19-edison",
        "b11-chandelier",
        "par20-color",
        "a19-color",
        "gu10-color",
        "5m-color",
        "fm11-color",
        "fm18-color",
        "a19-grow",
        "br30-grow",
        "t5-grow",
    }
)
AC_MODELS = frozenset({"port-ac", "port8k-ac", "port10k-ac", "win-ac"})
HUMIDIFIER_MODELS = frozenset({"ultra-humidifier", "ultra-humidifier-dhp"})
POWER_MODELS = {"plug-1": 1, "plug-2": 2, "pwrstrip-4": 4}


@dataclass(frozen=True)
class Control:
    platform: str
    key: str
    name: str | None
    prop: str
    state: str | None = None
    options: tuple[tuple[str, object], ...] = ()
    device_class: str | None = None
    unit: str | None = None
    diagnostic: bool = False

    @property
    def writable(self):
        return self.platform in {"switch", "select", "number", "button"}


def extra_controls(d: DeviceState) -> list[Control]:
    controls = []

    def add(platform, prop, name, **kwargs):
        spec = Control(platform, prop, name, prop, **kwargs)
        if d.has(prop) and (not spec.writable or d.writable(prop)):
            controls.append(spec)

    add(
        "sensor",
        "wifi_rssi",
        "Wi-Fi signal strength",
        device_class="signal_strength",
        unit="dBm",
        diagnostic=True,
    )

    if d.model == "rgbic":
        add("switch", "pause", "Pause animation")
    if d.model.endswith("-grow"):
        add(
            "select",
            "color_temp",
            "Spectrum",
            options=(("Growing", 51), ("Flowering", 0)),
        )
    if d.model in POWER_MODELS:
        for n in range(1, POWER_MODELS[d.model] + 1):
            add("switch", f"outlet{n}", None if d.model == "plug-1" else f"Outlet {n}")
        add("binary_sensor", "fault", "Fault", device_class="problem", diagnostic=True)
    if d.model == "doorwin":
        add("binary_sensor", "alarm_status", None, device_class="door")
        add(
            "binary_sensor",
            "tamper_switch_alarm",
            "Tamper",
            device_class="tamper",
            diagnostic=True,
        )
    if d.model == "water-leak":
        add("binary_sensor", "alarm_status", None, device_class="moisture")
    if d.model in {"doorwin", "water-leak"}:
        add(
            "sensor",
            "battery",
            "Battery",
            device_class="battery",
            unit="%",
            diagnostic=True,
        )
    if d.model == "dehum":
        add("sensor", "indoor_humidity", "Humidity", device_class="humidity", unit="%")
        for prop, name in [
            ("water_bucket_full", "Tank full"),
            ("filter_clean_alarm", "Filter alert"),
            ("humidity_sensor_fault", "Humidity sensor fault"),
        ]:
            add(
                "binary_sensor",
                prop,
                name,
                device_class="moisture" if prop == "water_bucket_full" else "problem",
                diagnostic=True,
            )
        add(
            "select",
            "fan_speed",
            "Fan speed",
            options=(("Auto", "Smart"), ("Low", "Low"), ("High", "High")),
        )
    if d.model in HUMIDIFIER_MODELS:
        add(
            "select",
            "vapour_setting",
            "Mist output",
            options=(("Low", 1), ("Medium", 3), ("High", 7)),
        )
        add(
            "select",
            "mist_setting",
            "Mist temperature",
            options=(("Cool", 1), ("Warm", 2)),
        )
        add("select", "night_mode", "Unit lights", options=(("Dim", 1), ("Bright", 0)))
        for prop, name in [
            ("water_runout", "Tank empty"),
            ("change_filter", "Replace filter"),
        ]:
            add("binary_sensor", prop, name, device_class="problem", diagnostic=True)
    if d.model == "ceiling-fan":
        add("switch", "fan_breeze", "Breeze")
        add("switch", "fan_sleep_mode", "Sleep mode")
    if d.model == "purifier-prod":
        add("sensor", "iaq_PMtwo_prop", "PM2.5", device_class="pm25", unit="µg/m³")
        add("sensor", "filterUsed_prop", "Filter hours", unit="h", diagnostic=True)
        add("switch", "nightMode_prop", "Night mode")
    if d.model in AC_MODELS:
        for prop, name in [
            ("sleep", "Sleep"),
            ("super", "Turbo"),
            ("dimmer", "Unit lights"),
            ("energy_save", "Energy saving"),
        ]:
            add("switch", prop, name)
        for prop, name in [
            ("filter_change_alarm", "Filter alert"),
            ("internal_drain_pump_fail", "Drain/pump fault"),
            ("int_temp_sensor_fail", "Temperature sensor fault"),
            ("comms_fail", "Communication fault"),
        ]:
            add("binary_sensor", prop, name, device_class="problem", diagnostic=True)
    if d.model == "gdo":
        add("sensor", "error_code", "Error code", diagnostic=True)
    if d.model == "water-controller":
        for n in range(1, 5):
            if boolean(d.value(f"Unit{n}_Pairing_Status")) is not True:
                continue
            prop = f"Unit{n}_Manual_Switch"
            state = f"Unit{n}_Manual_SwitchStatus"
            if d.writable(prop) and d.has(state):
                controls.append(Control("switch", prop, f"Zone {n}", prop, state=state))
            add(
                "sensor",
                f"Unit{n}_Battery_Capacity",
                f"Zone {n} battery",
                device_class="battery",
                unit="%",
                diagnostic=True,
            )
            add("sensor", f"Unit{n}_Accumulate_Usage", f"Zone {n} accumulated usage")
            add("sensor", f"Unit{n}_AlarmStatus", f"Zone {n} alarm", diagnostic=True)
    return controls
