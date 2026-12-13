# Hub availability evidence

The inspected Advanced Christmas Android app (4.2.2) uses a dedicated cloud online-list endpoint, separate from device discovery:

- `MyApp.M()` requests `/thing/linelist` and its callback reads the response's `devices` list as currently online addresses.
- `MainActivity` handler message 7 invokes that check when cloud checks are needed. The handler reschedules after 30,000 ms normally and 5,000 ms while `sf` is set. The inspected assignments show `sf` used during connection/mode switching and recovery; this is not evidence of a general five-second background polling requirement.
- MQTT callbacks deliver device status frames separately. A successful connection to the MQTT broker is not proof the hub is online.

NOMA Connect therefore uses one shared 30-second online-list coordinator per loaded Christmas account. In Auto, full device discovery retains its five-minute interval; the lightweight online check does not request every light's status or issue control commands. Hubs are matched by normalized addresses. An empty successful list means no devices reported online; an invalid/failed response makes the sensor unavailable rather than falsely reporting every hub offline. The poller stops when its parent coordinator is unloaded.

This follows the app's normal cloud presence-check interval. It does not guarantee a physical disconnect will be reported within exactly 30 seconds: backend reporting delay can add latency. No physical unplug/replug timing test was performed.

## Separate local connectivity

Local-first builds also expose a Local Online diagnostic sensor on each hub.
It reports the established Home Assistant-to-hub LAN TCP session. This works independently of cloud connectivity after startup discovery. It does not measure Wi-Fi association or
prove that the hub's child lights are reachable. A silent session times out after
12 seconds without a reply, with read-only keepalive queries every three seconds. The existing Online sensor continues to report the cloud online list
under its existing entity ID.

The previous implementation deferred cloud presence after cached startup, leaving cloud Online unavailable. Auto now starts its independent presence request in the background; Local only intentionally disables that sensor after discovery.

Cloud Online uses its own authenticated online-list polling, independent of MQTT and local startup. Its initial request runs in the background so a cloud outage does not block local entities. No app logout or cloud-disable operation is sent. Simultaneous vendor-app LAN use remains firmware-dependent.


## Hub network mode and child connections

The hub identity's optional byte 16 is interpreted by the Android app as Ethernet
when zero and Wi-Fi when one. MainActivity binds the corresponding selector to
network_eth and network_wifi. NOMA Connect uses that report plus a live local
session for the hub's Wi-Fi connection diagnostic. Ethernet reports show Wi-Fi
disconnected with network_type ethernet. A missing flag or lost session makes the
measurement unavailable. This is not RSSI or a Wi-Fi strength estimate.

Each hub child has a Hub connection diagnostic from the explicit ble online-list
report. It is independent of light power and shows disconnected when the hub
reports the child offline, including unplugged strings. Loss of the hub connection
or a stale/missing report makes it unavailable. These sensors issue no additional
control commands.

Ethernet connection uses the same reported mode and live session, showing Connected for Ethernet and Disconnected for Wi-Fi. Wi-Fi and Ethernet are separate diagnostic entities; users can hide the unused connection type without affecting monitoring.

Network diagnostic visibility follows the reported active mode automatically: Ethernet shows Ethernet and integration-hides Wi-Fi; Wi-Fi does the reverse. A missing/lost link preserves the previous visibility and reports unavailable rather than inventing a mode switch. User-hidden entries remain hidden. Switching visibility does not recreate or rename either sensor and issues no device commands.
