import importlib
import pytest
from custom_components.noma_connect.iq.model import (
    DeviceState,
    boolean,
    rgb_to_decimal,
    decimal_to_rgb,
)
from custom_components.noma_connect.iq.profiles import extra_controls
from custom_components.noma_connect.iq.light import (
    interpolate,
    WHITE_ANCHORS,
    light_profile,
)


@pytest.mark.parametrize(
    "rgb,packed",
    [
        ((255, 0, 0), 16711680),
        ((0, 255, 0), 65280),
        ((0, 0, 255), 255),
        ((18, 52, 86), 1193046),
        ((255, 255, 255), 16777215),
    ],
)
def test_app_packed_rgb(rgb, packed):
    assert rgb_to_decimal(rgb) == packed
    assert decimal_to_rgb(packed) == rgb


@pytest.mark.parametrize("value", [None, 2, -1, "unknown", {}, []])
def test_unknown_boolean_stays_unknown(value):
    assert boolean(value) is None


@pytest.mark.parametrize("raw,kelvin", WHITE_ANCHORS)
def test_white_anchors(raw, kelvin):
    assert interpolate(raw, WHITE_ANCHORS) == kelvin


def test_missing_and_readonly_controls_hidden():
    d = DeviceState(
        "s",
        "pwrstrip-4",
        "Powerbar",
        {
            "outlet1": {"read_only": False},
            "outlet2": {"read_only": True},
            "outlet3": {},
        },
    )
    assert [x.prop for x in extra_controls(d)] == ["outlet1"]


def test_unknown_models_not_guessed():
    d = DeviceState("s", "unknown", "Unknown", {"power": {"read_only": False}})
    assert extra_controls(d) == []
    assert light_profile(d) is None


@pytest.mark.parametrize(
    "module",
    [
        "light",
        "cover",
        "fan",
        "climate",
        "humidifier",
        "switch",
        "sensor",
        "binary_sensor",
        "select",
    ],
)
def test_platform_import(module):
    importlib.import_module("custom_components.noma_connect.iq." + module)


def test_grow_light_exposes_spectrum_select():
    d = DeviceState(
        "s",
        "a19-grow",
        "Grow",
        {
            "power": {"read_only": False, "value": 1, "base_type": "integer"},
            "brightness": {"read_only": False, "value": 40, "base_type": "integer"},
            "color_temp": {"read_only": False, "value": 51, "base_type": "integer"},
        },
    )
    spec = next(item for item in extra_controls(d) if item.prop == "color_temp")
    assert spec.platform == "select"
    assert spec.options == (("Growing", 51), ("Flowering", 0))
