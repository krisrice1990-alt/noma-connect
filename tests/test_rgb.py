"""Compare RGB commands against fixtures executed from decompiled app Java."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock

sys.path.insert(
    0,
    str(
        Path(__file__).resolve().parents[1]
        / "custom_components/noma_connect"
    ),
)
from api import NomaClient, NomaApiError
from protocol import NomaDevice, build_rgb_frames, dexor_frame, verify_frame


class RgbTests(unittest.TestCase):
    def test_app_java_vectors(self):
        vectors = json.loads(
            (Path(__file__).parent / "fixtures/app_rgb_vectors.json").read_text()
        )
        for v in vectors:
            with self.subTest(kind=v["type"], rgb=v["rgb"], key=v["key"]):
                frames = build_rgb_frames(v["type"], tuple(v["rgb"]), key=v["key"])
                self.assertEqual([f.hex() for f in frames], v["frames"])
                self.assertTrue(all(verify_frame(f) for f in frames))

    def test_type_routes_match_app(self):
        for kind in ["5B", "50", "51", "58", "56", "8d"]:
            self.assertEqual(
                dexor_frame(build_rgb_frames(kind, (1, 2, 3), key=0)[0]),
                (0xA8, bytes([1, 2, 3]) * 48),
            )
        for kind in ["4B", "55", "57", "8f", "94"]:
            self.assertEqual(
                dexor_frame(build_rgb_frames(kind, (1, 2, 3), key=0)[0]),
                (0xA0, bytes([1, 2, 3]) * 24),
            )

    def test_invalid_colors_rejected_before_sending(self):
        for rgb in [(1, 2), (-1, 0, 0), (0, 256, 0), (1, 2, 3.5), (True, 2, 3)]:
            with self.subTest(rgb=rgb), self.assertRaises(ValueError):
                build_rgb_frames("4B", rgb)

    def client(self):
        c = NomaClient(MagicMock(), "test@example.invalid", "unused")
        c._mqtt = MagicMock()
        c._send = lambda d, f: c._mqtt.publish(*c._route_frame(d, f))
        return c

    def test_exact_color_and_animation_preserved(self):
        c = self.client()
        d = NomaDevice(mac="000000000001", type_code="4B", theme=13, effect=2, speed=7)
        c.set_rgb(d, (17, 93, 201))
        frames = [dexor_frame(call.args[1]) for call in c._mqtt.publish.call_args_list]
        self.assertEqual(
            frames,
            [(0xA0, bytes([17, 93, 201]) * 24), (0xCD, bytes([0])), (0xCE, bytes([7]))],
        )
        self.assertEqual((d.rgb, d.theme, d.effect), ((17, 93, 201), 45, 2))

    def test_show_to_rgb_defaults_steady(self):
        c = self.client()
        d = NomaDevice(mac="000000000001", type_code="4B", theme=1, effect=3)
        c.set_rgb(d, (17, 93, 201))
        self.assertEqual(d.effect, 1)
        self.assertEqual(c._mqtt.publish.call_count, 2)

    def test_rgb_failure_does_not_commit_state(self):
        for index in [0, 1, 2]:
            with self.subTest(failed_frame=index):
                c = self.client()
                d = NomaDevice(
                    mac="000000000001",
                    type_code="4B",
                    theme=13,
                    effect=2,
                    speed=7,
                    rgb=(255, 0, 0),
                )
                c._mqtt.publish.side_effect = [None] * index + [NomaApiError("offline")]
                with self.assertRaises(NomaApiError):
                    c.set_rgb(d, (17, 93, 201))
                self.assertEqual((d.rgb, d.theme, d.effect), ((255, 0, 0), 13, 2))

    def test_custom_animation_and_speed_never_send_preset_combo(self):
        c = self.client()
        d = NomaDevice(
            mac="000000000001", theme=45, effect=1, speed=4, rgb=(17, 93, 201)
        )
        c.set_effect_mode(d, 3)
        c.set_speed(d, 8)
        frames = [dexor_frame(call.args[1]) for call in c._mqtt.publish.call_args_list]
        self.assertEqual(
            frames, [(0xCD, bytes([1])), (0xCE, bytes([4])), (0xCE, bytes([8]))]
        )
        self.assertEqual((d.rgb, d.theme, d.effect, d.speed), ((17, 93, 201), 45, 3, 8))

    def test_preset_updates_color_and_preserves_return_target(self):
        c = self.client()
        d = NomaDevice(mac="000000000001", rgb=(17, 93, 201))
        c.set_theme(d, 13)
        c.set_theme(d, 1)
        self.assertEqual(d.last_color_theme, 13)
        self.assertEqual(d.last_rgb, (255, 0, 0))


if __name__ == "__main__":
    unittest.main(verbosity=2)
