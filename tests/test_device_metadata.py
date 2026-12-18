"""Model-name lookup for Advanced Christmas type codes."""

import sys
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "custom_components")
)

from noma_connect.device_metadata import christmas_model  # noqa: E402


def test_type_4c_is_light_string():
    assert christmas_model("4c") == "NOMA Advanced Christmas Light String"
    assert christmas_model("4C") == "NOMA Advanced Christmas Light String"


def test_known_and_unknown_codes():
    assert christmas_model("44") == "NOMA Advanced Christmas Light String"
    assert christmas_model("zz") == "NOMA Advanced Christmas Smart Product"
    assert christmas_model(None) == "NOMA Advanced Christmas Smart Product"


def test_gen1_type_3_aliases_are_light_strings():
    for code in ("3", "03", 3):
        assert christmas_model(code) == "NOMA Advanced Christmas Light String (Gen 1)"
