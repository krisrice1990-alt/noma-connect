"""HA entity behavior; run with Home Assistant installed, no live HA instance."""

import asyncio
import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock, MagicMock

pkg = types.ModuleType("noma_controls_test")
pkg.__path__ = [
    str(
        Path(__file__).resolve().parents[1]
        / "custom_components/noma_connect"
    )
]
sys.modules[pkg.__name__] = pkg
light = importlib.import_module(pkg.__name__ + ".light")
select = importlib.import_module(pkg.__name__ + ".select")
api = importlib.import_module(pkg.__name__ + ".api")
number = importlib.import_module(pkg.__name__ + ".number")
protocol = importlib.import_module(pkg.__name__ + ".protocol")


class ControlsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.device = protocol.NomaDevice(
            mac="000000000001",
            type_code="4B",
            online=True,
            power=True,
            theme=13,
            effect=1,
            rgb=(255, 0, 0),
        )
        self.client = api.NomaClient(MagicMock(), "test@example.invalid", "unused")
        self.client._mqtt = MagicMock()
        self.client._send = lambda d, f: self.client._mqtt.publish(*self.client._route_frame(d, f))
        # This suite tests HA argument/frame translation; readback behavior is
        # covered independently with simulated status replies.
        self.client.async_control = AsyncMock(side_effect=lambda d, op: op(d))
        self.coordinator = MagicMock()
        self.coordinator.client = self.client
        self.coordinator.data = {self.device.key: self.device}
        self.coordinator.last_update_success = True
        self.entity = light.NomaLight(self.coordinator, self.device)
        self.entity.hass = MagicMock()

        async def execute(fn, *args):
            return fn(*args)

        self.entity.hass.async_add_executor_job = AsyncMock(side_effect=execute)
        self.entity.async_write_ha_state = MagicMock()

    async def test_effects_exclude_color_presets(self):
        self.assertEqual(len(light.EFFECT_LIST), 24)
        self.assertIn("Solid color", light.EFFECT_LIST)
        self.assertIn("Christmas LightShow", light.EFFECT_LIST)
        self.assertIn("Red & Green", light.EFFECT_LIST)
        self.assertNotIn("Red", light.EFFECT_LIST)
        self.assertNotIn("Warm White", light.EFFECT_LIST)

    async def test_rgb_picker_calls_exact_color_command(self):
        await self.entity.async_turn_on(rgb_color=(17, 93, 201))
        self.assertEqual(self.entity.rgb_color, (17, 93, 201))
        self.assertEqual(self.entity.effect, "Solid color")
        raw = self.client._mqtt.publish.call_args_list[0].args[1]
        self.assertEqual(protocol.dexor_frame(raw), (0xA0, bytes([17, 93, 201]) * 24))

    async def test_rgb_takes_precedence_over_effect_in_combined_call(self):
        await self.entity.async_turn_on(
            rgb_color=(17, 93, 201), effect="Christmas LightShow"
        )
        self.assertEqual(self.device.theme, 45)

    async def test_switch_show_and_return_to_exact_color(self):
        await self.entity.async_turn_on(rgb_color=(17, 93, 201))
        await self.entity.async_turn_on(effect="Christmas LightShow")
        self.assertEqual(self.entity.effect, "Christmas LightShow")
        self.assertIsNone(self.entity.rgb_color)
        await self.entity.async_turn_on(effect="Solid color")
        self.assertEqual(self.entity.rgb_color, (17, 93, 201))

    async def test_return_to_named_white_uses_native_preset(self):
        self.client.set_theme(self.device, 7)
        await self.entity.async_turn_on(effect="Rainbow Wave")
        await self.entity.async_turn_on(effect="Solid color")
        self.assertEqual(self.device.theme, 7)

    async def test_color_presets_available_during_show_but_animation_locked(self):
        self.device.theme = 1
        animation = select.NomaAnimationMode(self.coordinator, self.device)
        color = select.NomaColorPreset(self.coordinator, self.device)
        self.assertFalse(animation.available)
        self.assertTrue(color.available)
        self.assertEqual(len(color.options), 39)
        self.assertNotIn("Rainbow Wave", color.options)
        self.device.theme = 45
        self.assertTrue(animation.available)
        self.assertIsNone(color.current_option)

    async def test_speed_only_available_when_it_has_an_effect(self):
        speed = number.NomaSpeed(self.coordinator, self.device)
        self.assertFalse(speed.available)
        self.device.effect = 2
        self.assertTrue(speed.available)
        self.device.theme = 1
        self.device.effect = 1
        self.assertTrue(speed.available)

    async def test_failed_rgb_does_not_write_ha_state(self):
        self.client._mqtt.publish.side_effect = api.NomaApiError("offline")
        with self.assertRaises(api.NomaApiError):
            await self.entity.async_turn_on(rgb_color=(17, 93, 201))
        self.entity.async_write_ha_state.assert_not_called()
        self.assertEqual(self.entity.rgb_color, (255, 0, 0))


    async def test_color_preset_matches_all_app_colors_and_multicolor_themes(self):
        color = select.NomaColorPreset(self.coordinator, self.device)
        self.assertIn("Red & Green", color.options)
        for theme in range(6, 45):
            self.device.theme = theme
            self.assertEqual(color.current_option, select.THEME_NAMES[theme])


if __name__ == "__main__":
    unittest.main(verbosity=2)
