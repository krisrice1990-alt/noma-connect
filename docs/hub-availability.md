# Hub availability evidence

The inspected Advanced Christmas Android app (4.2.2) uses a dedicated cloud online-list endpoint, separate from device discovery:

- `MyApp.M()` requests `/thing/linelist` and its callback reads the response's `devices` list as currently online addresses.
- `MainActivity` handler message 7 invokes that check when cloud checks are needed. The handler reschedules after 30,000 ms normally and 5,000 ms while `sf` is set. The inspected assignments show `sf` used during connection/mode switching and recovery; this is not evidence of a general five-second background polling requirement.
- MQTT callbacks deliver device status frames separately. A successful connection to the MQTT broker is not proof the hub is online.

NOMA Connect uses one shared 30-second online-list coordinator per loaded Christmas account in Auto. The hub sensor is named **Cloud**; its former Online entity ID is retained. In Auto, full device discovery retains its five-minute interval; the lightweight online check does not request every light's status or issue control commands. Hubs are matched by normalized addresses. An empty successful list means no devices reported online; an invalid/failed response makes the sensor unavailable rather than falsely reporting every hub offline. The poller stops when its parent coordinator is unloaded.

This follows the app's normal cloud presence-check interval. It does not guarantee a physical disconnect will be reported within exactly 30 seconds: backend reporting delay can add latency. No physical unplug/replug timing test was performed.

## Separate local connectivity

Local-first builds also expose a Local diagnostic sensor on each hub.
It reports the established Home Assistant-to-hub LAN TCP session. This works independently of cloud connectivity after startup discovery. It does not measure Wi-Fi association or
prove that the hub's child lights are reachable. A silent session times out after
12 seconds without a reply, with read-only keepalive queries every three seconds. The **Cloud** sensor reports the vendor online list under its existing entity ID.

The previous implementation deferred cloud presence after cached startup, leaving Cloud unavailable. Auto now starts its independent presence request in the background; Local only intentionally disables that sensor after discovery.

Cloud uses its own authenticated online-list polling, independent of MQTT and local startup. Its initial request runs in the background so a cloud outage does not block local entities. No app logout or cloud-disable operation is sent. Simultaneous vendor-app LAN use remains firmware-dependent.


## Method and child connections

The hub identity's optional byte 16 is interpreted by the Android app as Ethernet
when zero and Wi-Fi when one. MainActivity binds its network selector to network_eth
and network_wifi. NOMA Connect exposes one **Method** enum sensor with the value
Ethernet or Wi-Fi, based on that report and a live local session. A missing flag
or lost session makes it unavailable. The former separate Wi-Fi/Ethernet binary
diagnostics are integration-disabled, retaining their registry identities/history.

Each hub child has a Hub connection diagnostic from the explicit ble online-list
report, independent of light power. Missing/stale reports or loss of the hub
connection make it unavailable.

RSSI is not inferred from connection type or online state. Inspection of the
Android 4.2.2 bytecode, native library and a live cloud discovery response has not
established a hub RSSI interface. The wifi_signal label references are only
initialized, not populated by a measurement in the inspected bytecode. No numeric
hub RSSI sensor is claimed or fabricated.

The hub diagnostics use the concise labels Method, Local and Cloud. Method selects its icon from the current reported link (mdi:ethernet or mdi:wifi), with a network-off icon when unavailable. Existing active sensor unique IDs remain unchanged.
