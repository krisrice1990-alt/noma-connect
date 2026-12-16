# Local control

NOMA Connect tries LAN control first by default for Advanced Christmas and
Ayla-backed NOMA iQ products. It automatically detects Home Assistant's LAN
callback address. In Auto, it uses cloud fallback when a local session is unavailable.

This is experimental support based on app inspection and offline transport tests.
A live Home Assistant test verified LAN on/off and brightness commands and
device readbacks for one a19-edison bulb, then restored its
starting power, brightness, and color-temperature values. The remaining catalogue
and Advanced Christmas command paths retain offline validation. Visual confirmation
of the emitted light and a vendor Internet outage test were not performed.

## Setup

The initial installation uses **Auto**, which always prefers supported local
control and retains cloud fallback and cloud status. Its app handoff policy is
described under Vendor-app LAN coexistence; simultaneous use remains firmware-dependent. Choose
**Configure → Connection mode → Local only** to restrict operation after discovery.

Both modes attempt cloud discovery once on every integration load, including a
Home Assistant restart or integration reload. This discovers devices already added
to the vendor account, reads capabilities, and obtains required iQ LAN keys.
It does not provision factory-new devices onto Wi-Fi or pair lights with a hub.

After this discovery phase, **Local only** blocks all cloud requests, token renewal,
MQTT startup, background discovery, and cloud fallback until the next load.
A cloud discovery failure uses the account-bound saved inventory and keys when
available, logs a warning, and is exposed in diagnostics. With no usable cache,
setup cannot complete. Missing/invalid LAN keys or unsupported local properties
remain unavailable in this mode instead of silently using cloud control.
The Cloud sensor is disabled by the integration in Local only; its entity
ID is retained. Returning to Auto restores integration-disabled cloud sensors and
preserves any sensor the user disabled themselves. Local stays available.

Network overrides retain automatic callback address selection and an optional
fixed iQ callback port. Saving these options reloads the integration and starts
a new discovery phase.

Advanced Christmas uses TCP 8080, which its app protocol fixes. All Christmas
accounts share this listener and must use the same callback address. The integration
advertises that address over UDP to port 5987 only while disconnected, at most once per minute. Advertising stops while any Christmas LAN session is active. After a disconnect, retries wait at least two minutes. Devices must
be on the same broadcast network. The host must have TCP 8080 available.

iQ devices must be able to connect back to the selected TCP port. Container
installations need these ports reachable at the configured IPv4 address.
Ayla reports whether a device permits LAN mode and supplies its local address.
In Auto, devices without local support continue using the cloud. Another active LAN client, including
the official app, can compete for an Ayla device's single LAN session.

## Operation

The existing entities and IDs use the selected transport.

For Advanced Christmas, established LAN connections receive the existing binary
commands, with the same hub child-address wrapper used by MQTT. Incoming LAN
reports update entity state. Connected devices receive read-only status requests
every 30 seconds, and hubs receive read-only child online-list requests.
Each hub has two diagnostic connectivity sensors. **Cloud** retains the former
Online sensor entity ID and describes the cloud online list. **Local** independently
reports the established LAN TCP session, independent of cloud connectivity.
Local is off when the listener is running without a hub session, and
unavailable when local monitoring is disabled, the listener is stopped, or the hub
has been removed. Idle sessions receive read-only keepalive queries every three seconds and close after unanswered retries. These signals
describe their respective connections and do not establish child-light availability.

### Christmas command pacing and verification

Every established Christmas endpoint uses one outbound queue with a minimum
500 ms interval, shared by light controls, status reads, identity/presence
keepalives, and MQTT fallback. All children of one hub share its interval.
Different hubs have independent pacing budgets. Discovery advertisements retain
the separate bounded startup/recovery policy described in Setup.

The Android app spaces child-status requests by 500 ms. NOMA Connect applies
that conservative interval to all endpoint writes; it is not a documented
firmware maximum command rate.

A control transaction stages its frames without changing the reported device
state, then sends them serially. It requests two consecutive matching status
readbacks before reporting success. A hub child's power-only notification is
not sufficient: confirmation requires a complete status response. Gen 1's
separate property reports are collected after each read request. Missing or
contradictory replies cause at most three attempts, then an error; a socket send
alone does not establish success. Protocol replies have no transaction ID, so
these checks reduce stale-report risk without proving that any arbitrary late
report belongs to a particular request. Unload cancels queued commands and
retries. An uncertain LAN write is not repeated through the cloud.

For combined control, use a native Home Assistant light group and target that
group from schedules, dashboards, and bridges. The integration handles pacing
for every caller. Avoid automations that copy every reported member state to
its peers: delayed telemetry can otherwise become a new command and reverse
the intended group action. Scheduled actions need no pacing delays and do not
need to block manual controls between scheduled events.

This Christmas queue does not alter iQ's independent Ayla protocol.

For iQ, the authenticated cloud API supplies per-device LAN keys. Home Assistant
stores them in its private integration storage. The callback listener validates
the device's actual TCP peer and delegates the encrypted session to aioayla-lan.
Reported capabilities and read-only property flags continue to govern writes.
In Auto, the app catalogue's cloud-only properties use the cloud path. In Local only, attempts to write those properties fail without a cloud request.

Commands prefer a connected compatible LAN session. If a session is unavailable
before a command starts, Auto can use the cloud path. Local only returns an error. For properties without write acknowledgements, a fresh matching LAN readback
confirms the command. An unacknowledged write also requests fresh LAN readback.
If that cannot confirm the value, the operation raises an error. It is never
automatically repeated through the cloud. A successful socket send alone does not establish a
physical state change.

## Cloud dependency and outages

Successful discovery privately caches account-bound identities and capabilities;
iQ LAN keys are stored separately in Home Assistant's private integration storage.
Every integration load attempts fresh discovery before normal operation. Existing
cache data is rejected when account identity changes.

In Auto, local connections remain preferred while cloud control and independent
hub cloud-presence polling remain available. Discovery failures do not discard
usable saved devices or require controlling their physical state.

In Local only, cloud access ends after the load's discovery attempt, whether that
attempt succeeds or falls back to cached data. New devices are found on the next
load; there is no ongoing discovery retry or cloud fallback after setup completes.
A missing/invalid LAN key leaves the affected device unavailable until a subsequent
load can discover its configuration. Listener shutdown and task cancellation occur
on integration unload.

The earlier cached-startup restart observation established local sessions for one
Christmas hub and two Edison bulbs. It predates the once-per-load discovery policy
and does not verify the current mode lifecycle on physical hardware.

## Scope and evidence

Advanced Christmas implements the app's standalone Gen 1 and Smart 2.0 hub command
paths. Offline loopback tests cover fragmented reports, coalesced reports, hub child
routing, command fallback, and session cleanup. Firmware differences remain possible.

iQ LAN support depends on the particular device's reported LAN capability and
firmware. The two Edison bulbs reported LAN support in a read-only cloud check.
The subsequent Ramsey 2 live LAN command/readback test covers one Edison bulb.
Compatibility with every Ayla-backed catalogue model remains unverified.

The excluded Tuya-backed lock and Smoke/CO models remain outside this integration.
Grow-light spectrum selection and the other documented pending features retain
their existing scope.

The iQ transport uses [aioayla-lan](https://github.com/Dr-Blank/aioayla-lan),
version 0.2.5, under Apache-2.0. That library describes itself as pre-alpha and
reports its own hardware testing against FGLair air conditioners.

## Wi-Fi signal measurements

iQ devices reporting wifi_rssi expose a diagnostic Wi-Fi signal strength sensor in
dBm. It uses the device's reported value and follows the same local-first property
updates as its other entities. Both Edison bulbs reported this property in live
read-only checks.

The Christmas hub exposes **Method** (Ethernet or Wi-Fi) from its optional
identity-report flag and a live local session. **Local** describes the Home
Assistant-to-hub TCP connection, not Wi-Fi association. Neither Method nor Local
measures signal strength. No hub RSSI query has been established; see
[hub availability](hub-availability.md#method-and-child-connections).

Cloud uses its own authenticated online-list polling, independent of MQTT and local startup. Its initial request runs in the background so a cloud outage does not block local entities. No vendor-app logout or instruction to disable the hub's own cloud connection is sent. Simultaneous vendor-app LAN use remains firmware-dependent.

### Vendor-app LAN coexistence

Home Assistant listens for the Android app's four-byte callback-address discovery
and its seven-byte framed variant on UDP 5987. A valid advertisement from another
private LAN address closes Home Assistant's Christmas TCP sessions and defers its
own discovery for two minutes after the most recent app advertisement. No light
control commands are sent. Auto retains cloud fallback while the app owns LAN;
Local only has no cloud fallback during that handoff. Coexistence on real hub
firmware still requires a vendor-app check; offline tests prove only the handoff
policy. The listener requires UDP 5987 as well as TCP 8080.
