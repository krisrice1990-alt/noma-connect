"""The hub exposes one descriptive connection type, never synthetic RSSI."""

from types import SimpleNamespace
from custom_components.noma_connect.protocol import NomaDevice
from custom_components.noma_connect.sensor import NomaHubConnection


def test_connection_follows_reported_mode_and_loses_availability_on_disconnect():
    hub = NomaDevice("001122334455", is_hub=True)
    local = SimpleNamespace(
        connected=lambda _: True, network_mode={hub.key: "ethernet"}
    )
    coordinator = SimpleNamespace(
        data={hub.key: hub},
        client=SimpleNamespace(local=local),
        config_entry=None,
    )
    sensor = NomaHubConnection(coordinator, hub)
    assert sensor.available and sensor.native_value == "Ethernet"
    assert sensor.name == "Method" and sensor.icon == "mdi:ethernet"
    local.network_mode[hub.key] = "wifi"
    assert sensor.available and sensor.native_value == "Wi-Fi"
    assert sensor.icon == "mdi:wifi"
    local.connected = lambda _: False
    assert not sensor.available and sensor.native_value is None
    assert sensor.icon == "mdi:network-off-outline"
    local.connected = lambda _: True
    local.network_mode.clear()
    assert not sensor.available and sensor.native_value is None
