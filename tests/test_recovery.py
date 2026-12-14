"""Offline regression tests: no NOMA credentials, network, or device commands."""

import asyncio
from pathlib import Path
import ssl
import sys
import threading
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(
    0,
    str(Path(__file__).resolve().parents[1] / "custom_components" / "noma_connect"),
)
import api

REAL_SLEEP = asyncio.sleep


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = api.NomaClient(MagicMock(), "test@example.invalid", "unused")
        self.ticks = asyncio.Queue()
        self.sleep_calls = 0
        self.sleeping = False
        self.sleep_patch = patch.object(api.asyncio, "sleep", self.tick_sleep)
        self.sleep_patch.start()
        self.creds = api.AwsGuestCredentials("test", "test", "test", time.time() + 3600)
        self.fetch = AsyncMock(return_value=self.creds)
        self.fetch_patch = patch.object(api, "async_get_guest_credentials", self.fetch)
        self.fetch_patch.start()
        self.outcomes = []
        self.instances = []
        self.factory_patch = patch(
            "paho.mqtt.client.Client", side_effect=self.make_paho
        )
        self.factory_patch.start()

    async def asyncTearDown(self):
        await self.client.async_stop()
        self.factory_patch.stop()
        self.fetch_patch.stop()
        self.sleep_patch.stop()

    async def tick_sleep(self, delay):
        self.assertEqual(delay, 60)
        self.sleep_calls += 1
        self.sleeping = True
        try:
            await self.ticks.get()
        finally:
            self.sleeping = False

    def make_paho(self, **kwargs):
        client = MagicMock()
        self.instances.append(client)

        def connect(*args, **kwargs):
            if self.outcomes:
                outcome = self.outcomes.pop(0)
                if outcome:
                    raise outcome
            client.on_connect(client, None, {}, 0)

        client.connect.side_effect = connect
        return client

    async def wait_until(self, predicate):
        async with asyncio.timeout(2):
            while not predicate():
                await REAL_SLEEP(0.005)

    async def tick(self):
        if self.client._cred_task is None:
            await REAL_SLEEP(0)
            return
        await self.wait_until(lambda: self.sleeping)
        previous = self.sleep_calls
        self.ticks.put_nowait(None)
        # Executor setup and connection callbacks may take longer than 20 ms.
        # Wait for the watchdog to finish this attempt and await its next tick.
        await self.wait_until(
            lambda: self.sleep_calls > previous or self.client._cred_task.done()
        )

    async def test_startup_credential_failure_recovers(self):
        self.fetch.side_effect = [api.NomaApiError("offline"), self.creds]
        await self.client.async_start_mqtt()
        self.assertFalse(self.client.mqtt_connected)
        self.assertFalse(self.client._cred_task.done())
        await self.tick()
        await self.wait_until(lambda: self.client.mqtt_connected)
        self.assertEqual(self.fetch.await_count, 2)

    async def test_startup_network_and_tls_failures_keep_retrying(self):
        self.outcomes = [OSError("offline"), ssl.SSLError("TLS failed"), None]
        await self.client.async_start_mqtt()
        self.assertFalse(self.client.mqtt_connected)
        await self.tick()
        self.assertFalse(self.client.mqtt_connected)
        await self.tick()
        await self.wait_until(lambda: self.client.mqtt_connected)
        self.assertEqual(len(self.instances), 3)
        for failed in self.instances[:2]:
            failed.loop_start.assert_not_called()
            failed.disconnect.assert_called_once()

    async def test_three_renewals_and_failure_with_fresh_credentials(self):
        await self.client.async_start_mqtt()
        for cycle in range(3):
            # Newly obtained credentials are valid, but the connection fails.
            # Recovery must not wait for those new credentials to expire.
            self.creds.expiration = 1
            fresh = api.AwsGuestCredentials("test", "test", "test", time.time() + 3600)
            self.fetch.return_value = fresh
            self.outcomes = [OSError("offline"), None]
            await self.tick()
            self.assertFalse(self.client.mqtt_connected)
            self.assertFalse(self.client._cred_task.done())
            await self.tick()
            await self.wait_until(lambda: self.client.mqtt_connected)
            self.assertIs(self.client._mqtt.credentials, fresh)
            self.creds = fresh
        self.assertEqual(len(self.instances), 7)

    async def test_renewal_fetch_error_keeps_existing_connection(self):
        await self.client.async_start_mqtt()
        self.creds.expiration = 1
        self.fetch.side_effect = [api.NomaApiError("offline"), self.creds]
        await self.tick()
        self.assertTrue(self.client.mqtt_connected)
        self.assertFalse(self.client._cred_task.done())
        await self.tick()
        await self.wait_until(lambda: len(self.instances) == 2)

    async def test_start_is_idempotent_and_unload_stops_retries(self):
        await self.client.async_start_mqtt()
        task = self.client._cred_task
        await self.client.async_start_mqtt()
        self.assertIs(task, self.client._cred_task)
        await self.client.async_stop()
        self.assertTrue(task.cancelled())
        self.assertIsNone(self.client._mqtt)
        await self.tick()
        self.assertEqual(len(self.instances), 1)

    async def test_disconnect_recovers_without_waiting_for_expiry(self):
        await self.client.async_start_mqtt()
        self.instances[0].on_disconnect(self.instances[0], None, 1)
        self.assertFalse(self.client.mqtt_connected)
        await self.tick()
        await self.wait_until(lambda: self.client.mqtt_connected)
        self.assertEqual(len(self.instances), 2)

    async def test_unload_waits_for_inflight_executor_before_disconnect(self):
        await self.client.async_start_mqtt()
        self.creds.expiration = 1
        entered, release = threading.Event(), threading.Event()
        original = self.make_paho

        def blocking_factory(**kwargs):
            client = original(**kwargs)
            connect = client.connect.side_effect

            def blocked(*args, **kw):
                entered.set()
                release.wait(2)
                connect(*args, **kw)

            client.connect.side_effect = blocked
            return client

        with patch("paho.mqtt.client.Client", side_effect=blocking_factory):
            self.ticks.put_nowait(None)
            await self.wait_until(entered.is_set)
            stopping = asyncio.create_task(self.client.async_stop())
            await REAL_SLEEP(0.02)
            self.assertFalse(stopping.done())
            release.set()
            await asyncio.wait_for(stopping, 2)
        self.assertIsNone(self.client._mqtt)
        self.instances[-1].disconnect.assert_called_once()

    async def test_retired_client_callbacks_cannot_change_current_state(self):
        await self.client.async_start_mqtt()
        retired = self.instances[0]
        self.creds.expiration = 1
        await self.tick()
        await self.wait_until(lambda: len(self.instances) == 2)
        retired.on_disconnect(retired, None, 1)
        self.assertTrue(self.client.mqtt_connected)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.client = api.NomaClient(MagicMock(), "test@example.invalid", "unused")
        self.device = api.NomaDevice(
            mac="000000000001",
            power=False,
            brightness=30,
            theme=1,
            speed=3,
            effect=2,
            motion=False,
        )
        self.mqtt = api.NomaMqttClient(MagicMock(), MagicMock(), MagicMock())
        self.paho = MagicMock()
        self.paho.publish.return_value.rc = 0
        self.mqtt._client = self.paho
        self.mqtt._connected = True
        self.client._mqtt = self.mqtt

        # Codec and MQTT error tests; verified transactions have dedicated tests.
        def codec_send(device, frame):
            if self.client._mqtt is None:
                raise api.NomaApiError("MQTT not started")
            self.client._mqtt.publish(*self.client._route_frame(device, frame))

        self.client._send = codec_send

    def test_publish_rejects_missing_disconnected_error_code_and_exception(self):
        for failure in ("missing", "disconnected", "rc", "exception"):
            with self.subTest(failure=failure):
                self.mqtt._client = None if failure == "missing" else self.paho
                self.mqtt._connected = failure != "disconnected"
                self.paho.publish.return_value.rc = 4 if failure == "rc" else 0
                self.paho.publish.side_effect = (
                    OSError("offline") if failure == "exception" else None
                )
                with self.assertRaises(api.NomaApiError):
                    self.client.set_power(self.device, True)
                self.assertFalse(self.device.power)

    def test_all_controls_preserve_state_when_publish_fails(self):
        for method, arg, attr in (
            ("set_power", True, "power"),
            ("set_brightness", 70, "brightness"),
            ("set_theme", 5, "theme"),
            ("set_speed", 8, "speed"),
            ("set_effect_mode", 3, "effect"),
            ("set_motion", True, "motion"),
        ):
            with self.subTest(method=method):
                previous = getattr(self.device, attr)
                self.paho.publish.return_value.rc = 4
                with self.assertRaises(api.NomaApiError):
                    getattr(self.client, method)(self.device, arg)
                self.assertEqual(getattr(self.device, attr), previous)

    def test_second_frame_failure_does_not_commit_speed_or_effect(self):
        for method, attr, value in (
            ("set_speed", "speed", 8),
            ("set_effect_mode", "effect", 3),
        ):
            with self.subTest(method=method):
                old = getattr(self.device, attr)
                self.paho.publish.side_effect = [MagicMock(rc=0), MagicMock(rc=4)]
                with self.assertRaises(api.NomaApiError):
                    getattr(self.client, method)(self.device, value)
                self.assertEqual(getattr(self.device, attr), old)

    def test_success_commits_state_and_offline_poll_is_safe(self):
        self.client.set_power(self.device, True)
        self.assertTrue(self.device.power)
        self.client._mqtt = None
        self.client.devices[self.device.key] = self.device
        self.client.request_all_status()
        with self.assertRaises(api.NomaApiError):
            self.client.set_power(self.device, False)
        self.assertTrue(self.device.power)


if __name__ == "__main__":
    unittest.main(verbosity=2)
