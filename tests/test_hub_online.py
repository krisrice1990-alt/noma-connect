from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock
import pytest
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.helpers.entity import EntityCategory
from custom_components.noma_connect.binary_sensor import (
    NomaHubOnline,
    NomaHubLocalOnline,
    _async_setup_christmas,
)
from custom_components.noma_connect.protocol import NomaDevice
from custom_components.noma_connect.const import DOMAIN


def setup():
    hub = NomaDevice(mac="000000000001", name="Hub", is_hub=True, online=True)
    c = SimpleNamespace(
        entry=SimpleNamespace(options={}),
        data={hub.key: hub},
        client=SimpleNamespace(mqtt_connected=True),
        last_update_success=True,
        config_entry=None,
    )
    c.client.rest = SimpleNamespace()
    presence = SimpleNamespace(
        data={hub.key},
        last_update_success=True,
        config_entry=None,
        async_refresh=AsyncMock(),
    )
    c.hub_presence = presence
    return c, hub, NomaHubOnline(c, hub, presence)


def test_hub_has_diagnostic_connectivity_entity_on_same_device():
    c, hub, e = setup()
    assert e.unique_id == hub.key + "_online"
    assert e.device_class == BinarySensorDeviceClass.CONNECTIVITY
    assert e.entity_category == EntityCategory.DIAGNOSTIC
    assert e.device_info["identifiers"] == {(DOMAIN, hub.key)}
    assert e.entity_registry_enabled_default


def test_cloud_mqtt_connection_is_not_proof_hub_online():
    c, hub, e = setup()
    assert e.available and e.is_on
    hub.online = False
    c.hub_presence.data = set()
    assert e.available and e.is_on is False
    assert e.extra_state_attributes["cloud_connected"] is True


def test_unknown_after_transport_loss_failed_refresh_or_device_removal():
    c, hub, e = setup()
    c.client.mqtt_connected = False
    assert e.available  # REST presence is independent of MQTT
    c.client.mqtt_connected = True
    c.hub_presence.last_update_success = False
    assert not e.available
    c.hub_presence.last_update_success = True
    c.data = {}
    assert not e.available and e.is_on is None


def test_reads_replaced_cloud_snapshot_instead_of_stale_device():
    c, hub, e = setup()
    c.data = {hub.key: NomaDevice(mac=hub.mac, is_hub=True, online=False)}
    c.hub_presence.data = set()
    assert e.is_on is False
    c.data = {hub.key: NomaDevice(mac=hub.mac, is_hub=True, online=True)}
    c.hub_presence.data = {hub.key}
    assert e.available and e.is_on is True


@pytest.mark.asyncio
async def test_hubs_only_and_late_discovery_without_duplicates(monkeypatch):
    c, hub, e = setup()
    factory = Mock(return_value=c.hub_presence)
    monkeypatch.setattr(
        "custom_components.noma_connect.binary_sensor.NomaHubPresenceCoordinator",
        factory,
    )
    listeners = []
    c.data["light"] = NomaDevice(mac="000000000002", online=True)
    c.async_add_listener = lambda callback: listeners.append(callback) or Mock()

    def background(hass, coro, name):
        import asyncio

        return asyncio.create_task(coro)

    entry = SimpleNamespace(
        entry_id="entry",
        async_on_unload=Mock(),
        async_create_background_task=background,
    )
    hass = SimpleNamespace(data={DOMAIN: {"entry": c}})
    from homeassistant.helpers import entity_registry as er

    registry = SimpleNamespace(
        entities=SimpleNamespace(get_entries_for_config_entry_id=lambda _: [])
    )
    monkeypatch.setattr(er, "async_get", lambda hass: registry)
    monkeypatch.setattr(er, "async_entries_for_config_entry", lambda *args: [])
    add = Mock()
    await _async_setup_christmas(hass, entry, add)
    assert len(add.call_args.args[0]) == 4
    listeners[0]()
    assert add.call_count == 1
    c.data["another"] = NomaDevice(mac="000000000003", is_hub=True, online=False)
    listeners[0]()
    assert add.call_count == 2 and len(add.call_args.args[0]) == 4
    assert entry.async_on_unload.call_count == 2
    import asyncio

    await asyncio.sleep(0)
    factory.assert_called_once()
    c.hub_presence.async_refresh.assert_awaited_once()


@pytest.mark.asyncio
async def test_online_list_coordinator_matches_app_normal_interval(tmp_path):
    from homeassistant.core import HomeAssistant
    from custom_components.noma_connect.coordinator import (
        NomaHubPresenceCoordinator,
    )

    hass = HomeAssistant(str(tmp_path))
    rest = SimpleNamespace(
        async_get_linelist=AsyncMock(return_value=["00:00:00:00:00:01"])
    )
    c = NomaHubPresenceCoordinator(hass, None, rest)
    assert c.update_interval.total_seconds() == 30
    assert await c._async_update_data() == {"000000000001"}
    rest.async_get_linelist.assert_awaited_once()
    await c.async_shutdown()
    await hass.async_stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body", [None, {}, {"devices": None}, {"devices": [{}]}, {"devices": [""]}]
)
async def test_malformed_online_list_is_not_misreported_as_all_offline(body):
    from custom_components.noma_connect.api import (
        NomaRestClient,
        NomaApiError,
    )

    rest = NomaRestClient(None, "test@example.invalid", "unused")
    rest._async_get = AsyncMock(return_value=body)
    with pytest.raises(NomaApiError):
        await rest.async_get_linelist()


@pytest.mark.asyncio
async def test_empty_successful_list_really_means_no_devices_online():
    from custom_components.noma_connect.api import NomaRestClient

    rest = NomaRestClient(None, "test@example.invalid", "unused")
    rest._async_get = AsyncMock(return_value={"devices": []})
    assert await rest.async_get_linelist() == []


@pytest.mark.asyncio
async def test_malformed_online_address_is_unknown_not_offline():
    from custom_components.noma_connect.api import (
        NomaRestClient,
        NomaApiError,
    )

    rest = NomaRestClient(None, "test@example.invalid", "unused")
    rest._async_get = AsyncMock(return_value={"devices": [{"mac": "invalid"}]})
    with pytest.raises(NomaApiError):
        await rest.async_get_linelist()


@pytest.mark.asyncio
async def test_parent_unload_shuts_down_presence_poller(tmp_path):
    from homeassistant.core import HomeAssistant
    from custom_components.noma_connect.coordinator import NomaCoordinator

    hass = HomeAssistant(str(tmp_path))
    client = SimpleNamespace(set_state_callback=Mock())
    c = NomaCoordinator(hass, client, None)
    c.hub_presence = SimpleNamespace(async_shutdown=AsyncMock())
    await c.async_shutdown()
    c.hub_presence.async_shutdown.assert_awaited_once()
    await hass.async_stop()


def test_local_sensor_is_independent_of_cloud_and_stable_on_same_hub():
    c, hub, cloud = setup()
    c.client.mqtt_connected = False
    c.hub_presence.last_update_success = False
    c.last_update_success = False
    local = SimpleNamespace(
        server=SimpleNamespace(is_serving=Mock(return_value=True)),
        connected=Mock(return_value=True),
    )
    c.client.local = local
    sensor = NomaHubLocalOnline(c, hub)
    assert sensor.unique_id == hub.key + "_local_online"
    assert sensor.device_info["identifiers"] == {(DOMAIN, hub.key)}
    assert sensor.device_class == BinarySensorDeviceClass.CONNECTIVITY
    assert sensor.entity_category == EntityCategory.DIAGNOSTIC
    assert sensor.available and sensor.is_on
    assert not cloud.available
    local.connected.return_value = False
    assert sensor.available and sensor.is_on is False
    local.server.is_serving.return_value = False
    assert not sensor.available and sensor.is_on is None
    local.server.is_serving.return_value = True
    c.data = {}
    assert not sensor.available and sensor.is_on is None


def test_cloud_sensor_does_not_follow_local_connection():
    c, hub, cloud = setup()
    c.client.local = SimpleNamespace(
        server=SimpleNamespace(is_serving=lambda: True),
        connected=lambda key: True,
    )
    c.hub_presence.data = set()
    assert cloud.available and cloud.is_on is False
    assert NomaHubLocalOnline(c, hub).is_on is True
    c.client.local = None
    assert not NomaHubLocalOnline(c, hub).available


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,disabled,expected",
    [
        ("local_only", None, "integration"),
        ("auto", "integration", None),
        ("local_only", "user", "unchanged"),
        ("auto", "user", "unchanged"),
    ],
)
async def test_connection_mode_keeps_cloud_sensor_id_and_user_disable(
    monkeypatch, mode, disabled, expected
):
    from homeassistant.helpers import entity_registry as er

    c, hub, _ = setup()
    c.entry.options = {"connection_mode": mode}
    monkeypatch.setattr(
        "custom_components.noma_connect.binary_sensor.NomaHubPresenceCoordinator",
        Mock(return_value=c.hub_presence),
    )
    registered = SimpleNamespace(
        entity_id="binary_sensor.existing_hub_online",
        domain="binary_sensor",
        unique_id=hub.key + "_online",
        disabled_by=er.RegistryEntryDisabler(disabled) if disabled else None,
    )
    registry = SimpleNamespace(async_update_entity=Mock())
    monkeypatch.setattr(er, "async_get", lambda _: registry)
    monkeypatch.setattr(er, "async_entries_for_config_entry", lambda *_: [registered])
    c.async_add_listener = Mock()
    tasks = []

    def background(hass, coro, name):
        import asyncio

        task = asyncio.create_task(coro)
        tasks.append(task)
        return task

    entry = SimpleNamespace(
        entry_id="entry",
        options=c.entry.options,
        async_on_unload=Mock(),
        async_create_background_task=background,
    )
    hass = SimpleNamespace(data={DOMAIN: {"entry": c}})
    await _async_setup_christmas(hass, entry, Mock())
    if expected == "unchanged":
        registry.async_update_entity.assert_not_called()
    else:
        registry.async_update_entity.assert_called_once_with(
            registered.entity_id,
            disabled_by=er.RegistryEntryDisabler(expected) if expected else None,
        )
    import asyncio

    await asyncio.sleep(0)
    if mode == "local_only":
        c.hub_presence.async_refresh.assert_not_called()
        assert not tasks
    else:
        c.hub_presence.async_refresh.assert_awaited_once()


def test_child_hub_connection_uses_explicit_report_not_light_power():
    import time
    from custom_components.noma_connect.binary_sensor import NomaChildHubConnection

    c, hub, _ = setup()
    child = NomaDevice("000000000002", hub_mac=hub.mac, power=False)
    c.data[child.key] = child
    local = SimpleNamespace(
        connected=lambda _: True,
        child_presence={hub.key: (time.monotonic(), {child.key: True})},
    )
    c.client.local = local
    sensor = NomaChildHubConnection(c, child)
    assert sensor.available and sensor.is_on
    child.power = True
    local.child_presence[hub.key] = (time.monotonic(), {child.key: False})
    assert sensor.available and sensor.is_on is False
    local.child_presence[hub.key] = (time.monotonic() - 91, {child.key: True})
    assert not sensor.available and sensor.is_on is None
    local.child_presence[hub.key] = (time.monotonic(), {})
    assert sensor.available and sensor.is_on is False
    local.connected = lambda _: False
    assert not sensor.available


def test_wifi_connection_requires_reported_wifi_mode_and_live_session():
    from custom_components.noma_connect.binary_sensor import (
        NomaHubWifiConnected,
        NomaHubEthernetConnected,
    )

    c, hub, _ = setup()
    local = SimpleNamespace(
        server=SimpleNamespace(is_serving=lambda: True),
        connected=lambda _: True,
        network_mode={hub.key: "ethernet"},
    )
    c.client.local = local
    sensor = NomaHubWifiConnected(c, hub)
    ethernet = NomaHubEthernetConnected(c, hub)
    assert ethernet.available and ethernet.is_on
    assert ethernet.unique_id == hub.key + "_ethernet_connection"
    assert sensor.available and sensor.is_on is False
    assert sensor.extra_state_attributes["network_type"] == "ethernet"
    local.network_mode[hub.key] = "wifi"
    assert sensor.available and sensor.is_on
    assert ethernet.available and ethernet.is_on is False
    local.network_mode.clear()
    assert not sensor.available and sensor.is_on is None


def test_hub_network_sensor_visibility_tracks_mode_without_recreating_entities(
    monkeypatch,
):
    from homeassistant.helpers import entity_registry as er
    from custom_components.noma_connect.binary_sensor import sync_hub_network_visibility

    c, hub, _ = setup()
    c.client.local = SimpleNamespace(network_mode={hub.key: "ethernet"})
    wifi = SimpleNamespace(hidden_by=None)
    ethernet = SimpleNamespace(hidden_by=None)
    entries = {"wifi": wifi, "ethernet": ethernet}
    updates = []

    def update(entity_id, *, hidden_by):
        updates.append((entity_id, hidden_by))
        entries[entity_id].hidden_by = hidden_by

    registry = SimpleNamespace(
        async_get_entity_id=lambda domain, platform, uid: (
            "ethernet" if uid.endswith("_ethernet_connection") else "wifi"
        ),
        async_get=entries.get,
        async_update_entity=update,
    )
    monkeypatch.setattr(er, "async_get", lambda _: registry)
    sync_hub_network_visibility(None, c)
    assert wifi.hidden_by is er.RegistryEntryHider.INTEGRATION
    assert ethernet.hidden_by is None
    c.client.local.network_mode[hub.key] = "wifi"
    sync_hub_network_visibility(None, c)
    assert wifi.hidden_by is None
    assert ethernet.hidden_by is er.RegistryEntryHider.INTEGRATION
    before = list(updates)
    c.client.local.network_mode.clear()
    sync_hub_network_visibility(None, c)
    assert updates == before
    wifi.hidden_by = er.RegistryEntryHider.USER
    c.client.local.network_mode[hub.key] = "wifi"
    sync_hub_network_visibility(None, c)
    assert wifi.hidden_by is er.RegistryEntryHider.USER
