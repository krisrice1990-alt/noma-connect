"""App timing: serial wire operations without an invented universal gap."""
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock
import pytest
from custom_components.noma_connect.api import NomaClient
from custom_components.noma_connect.local import ChristmasLocal
from custom_components.noma_connect.protocol import NomaDevice, build_frame


@pytest.mark.asyncio
async def test_controls_reads_keepalives_and_fallback_do_not_add_fixed_delay():
    c = NomaClient(None, "", "")
    hub = NomaDevice("111111111111", is_hub=True)
    child = NomaDevice("222222222222", hub_mac=hub.mac)
    direct = NomaDevice("333333333333")
    c.devices = {d.key: d for d in (hub, child, direct)}
    local = ChristmasLocal("127.0.0.1")
    c.local = local
    local.command_path.sleep = AsyncMock(side_effect=AssertionError("artificial wire delay"))
    writer = Mock()
    writer.is_closing.return_value = False
    writer.drain = AsyncMock()
    local.connections[hub.key] = writer
    local.writer_endpoints[writer] = hub.key
    c._mqtt = SimpleNamespace(publish=Mock())
    await c._async_send_paced(child, build_frame(0xBD, b"\x01"))
    await local.async_send(hub.mac, b"ble?")
    await c._async_send_paced(child, build_frame(0xA6))
    writer.is_closing.return_value = True
    await c._async_send_paced(child, build_frame(0xA6))
    await c._async_send_paced(direct, build_frame(0xBD, b"\x01"))
    assert writer.write.call_count == 3
    assert c._mqtt.publish.call_count == 2
    local.command_path.sleep.assert_not_called()
