# Local control

NOMA Connect tries LAN control first by default for Advanced Christmas and
Ayla-backed NOMA iQ products. It automatically detects Home Assistant's LAN
callback address. In Auto, it uses cloud fallback when a local session is unavailable.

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

## Network requirements

Advanced Christmas uses TCP 8080, which its app protocol fixes. All Christmas
accounts share this listener and must use the same callback address. The integration
advertises that address over UDP to port 5987 at most once per minute per lost
endpoint: first directly to the endpoint's last known address, escalating to a
broadcast advertisement if the endpoint does not reconnect. A healthy session
does not suppress recovery of a lost one, and the broadcast carries the same
Home Assistant callback address healthy endpoints are already connected to.
Detected vendor-app advertisements pause all recovery advertising for two
minutes after the most recent advertisement. Devices must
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
The 300 second coordinator poll also refreshes the account snapshot while
LAN sessions stay healthy in Auto, so official-app
brightness, colour, preset, animation, and speed can reach Home Assistant.
Cloud `switch`, brightness, and programme notifications update state immediately.
For brightness/programme notifications, the power display follows the APK's
handlers: positive dimmer or a selected programme means on, zero dimmer means off.
The last received notification wins, so a later switch report or a later dimmer
report can each replace the previous power display. Full hub status is off when
the switch is off or the dimmer is zero. These interpretations require an actual
incoming report; the account snapshot and identity replies still do not provide
Gen 1 power.
Each hub has two diagnostic connectivity sensors. **Cloud** retains the former
Online sensor entity ID and describes the cloud online list. **Local** independently
reports the established LAN TCP session, independent of cloud connectivity.
Local is off when the listener is running without a hub session, and
unavailable when local monitoring is disabled, the listener is stopped, or the hub
has been removed. Idle sessions receive read-only keepalive queries every three seconds and close after unanswered retries. These signals
describe their respective connections and do not establish child-light availability.

### Christmas command pacing and verification

Christmas endpoints share a serial outbound path per hub or direct device, with
no artificial inter-command delay. The inspected Android hub sendB paths
(`MyApp.r0/p0`) dispatch directly to the LAN writer or MQTT publisher. The writer
writes and flushes without a fixed timer. Hub children share that ordered wire;
independent endpoints do not share a command lock.

Background child-status sweeps retain separate 500 ms staggering, based on the
app's child discovery/read scheduling. That wait happens outside the wire lock,
so it does not hold up controls. Keepalive, discovery and recovery schedules
remain separate; they do not impose a universal delay on command writes.

A command sends its state-changing frames once and accepts one complete matching
report after the final write was dispatched. If none arrives, only status reads
are retried, up to three attempts. A partial power notification is insufficient
for hub confirmation. Gen 1 keeps its explicitly assumed command-state behavior.
Replies have no established request ID, so post-dispatch matching does not prove
that every delayed report corresponds to that write. Unload cancels queued work;
uncertain writes are not replayed via another transport.

Some hub strings report colour 0 in status frames whatever colour they are
showing. As in the cloud snapshot, colour 0 means no colour was reported, so
it neither overwrites a known colour nor fails verification: a colour command
is confirmed by the other readback fields and the requested colour is shown
as assumed state until a genuine non-black colour report replaces it. A
reported non-black colour must still match exactly, and power, brightness,
programme, effect and speed verification is unchanged. Programme 46 (reported
custom RGB) confirms a commanded DIY palette (programme 45).

Gen 1 strings do not report their colour/effect state, so commanded values
are assumed. The assumed colour, programme, effect and speed are persisted
in private, account-bound Home Assistant storage (device keys hashed, no
credentials) when commanded, restored as assumed state on startup, and
replaced by any genuine report.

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

## Supported transports

Advanced Christmas supports standalone Gen 1 Wi-Fi lights and Smart 2.0 hub
products. iQ uses the Ayla LAN capabilities and properties reported by each device.
See [model coverage](model-coverage.md) for the supported profiles, pending
functions, and validation evidence.

The iQ transport uses [aioayla-lan](https://github.com/Dr-Blank/aioayla-lan)
0.2.5 under Apache-2.0.

## Wi-Fi signal measurements

iQ devices reporting wifi_rssi expose a diagnostic Wi-Fi signal strength sensor in
dBm. It uses the device's reported value and follows the same local-first property
updates as its other entities.

The Christmas hub exposes **Method** (Ethernet or Wi-Fi) from its optional
identity-report flag and a live local session. **Local** describes the Home
Assistant-to-hub TCP connection, not Wi-Fi association. Neither Method nor Local
measures signal strength. No hub RSSI query has been established; see
[hub availability](hub-availability.md#method-and-child-connections).

Cloud uses its own authenticated online-list polling, independent of MQTT and local startup. Its initial request runs in the background so a cloud outage does not block local entities. The hub retains its own cloud connection.

### Vendor-app LAN coexistence

Home Assistant listens for the Android app's four-byte callback-address discovery
and its seven-byte framed variant on UDP 5987. A valid advertisement from another
private LAN address closes Home Assistant's Christmas TCP sessions and defers its
own discovery for two minutes after the most recent app advertisement. No light
control commands are sent. Auto retains cloud fallback while the app owns LAN;
Local only has no cloud fallback during that handoff. The listener requires UDP 5987 as well as TCP 8080. Simultaneous app and
integration sessions depend on the device firmware. Debug logs record the
yield itself (session count only, no addresses) so a session ending because
Home Assistant handed LAN control to the app is distinguishable from an
endpoint going silent.

## Connection troubleshooting

- Confirm Home Assistant and the devices can communicate over the LAN. Christmas
  discovery uses local broadcasts, and devices must be able to reach Home
  Assistant's callback listener on the ports listed above.
- Leave the callback address on automatic unless an override is needed. If using
  an override, choose a LAN IPv4 address the devices can reach.
- In Auto, check both Local and Cloud diagnostics for Christmas hubs. Method
  describes the hub's reported Ethernet/Wi-Fi link; Hub connection describes an
  individual child's link to that hub.
- In Local only, Cloud is disabled after discovery. A device without a usable local
  connection or LAN key stays unavailable. Reloading the integration makes a new
  discovery attempt and can refresh saved device data and keys.
- If the vendor app takes the Christmas LAN session, Home Assistant yields it.
  Auto keeps cloud fallback available; Local only waits for local access.
- Unplugged devices do not need to be deleted or paired again solely because they
  show unavailable.

### Listener startup warnings

If the Christmas listener cannot start, its warning identifies the startup stage
and a safe cause. `EADDRINUSE` means TCP 8080 is already occupied; with host-networked
Home Assistant containers, check other containers and host services using that port.
The Christmas callback port is fixed by the device protocol. An unavailable callback
address means the selected address is not assigned to the Home Assistant host;
review the network override or return it to automatic selection.

Warnings distinguish permission errors, invalid callback addresses and incompatible
shared listener settings without printing addresses or raw exception text. Auto can
use cloud fallback while retrying. Local only keeps cloud control disabled.

### Recovering a lost Christmas LAN session

A silent endpoint is closed after the bounded identity/presence keepalive retries.
Recovery first advertises the callback address directly to the endpoint's last
known IP, at most once per minute while it is disconnected. If two direct
attempts do not reconnect it, recovery escalates to a broadcast advertisement
(the form the vendor app sends, and the only form a reload used), throttled to
one broadcast per minute across all endpoints, then restarts the direct cycle.
Other connected endpoints do not suppress this retry; a broadcast carries the
same Home Assistant callback address they are already connected to. Detected
vendor-app advertisements still pause all recovery for two minutes.

Socket drains have a three-second deadline. A timed-out write closes that socket
and reports the uncertainty; it is not automatically replayed through the cloud.
Hub command success requires one complete matching state report received after
the final command write is dispatched. A new
connection restores the existing report path without an integration reload.
Debug logs identify session endings, app yields, recovery attempts (direct or
broadcast), discovery send failures and rejected connections using anonymous
slots and categorical reasons, never addresses or device identifiers.

This recovery path has offline socket-test coverage. It does not establish why a
particular hub stopped responding, and whether broadcast escalation reclaims
an endpoint that has been in a vendor-app session still needs confirmation on
physical hardware. A changed endpoint IP is not learned from a retry to the
old IP, but a broadcast advertisement can reach the endpoint at its new
address.

### MQTT hub status framing

Cloud hub reports may include bytes after the embedded Bdata binary frame. The
parser uses the embedded length, as the Android app's `MyApp.i0/j0` handlers do,
and validates the complete extracted frame's checksum and trailer. It does not
strip zero bytes from binary fields or accept a truncated or corrupt frame.
This makes a complete report usable for cloud command verification even when
the MQTT payload includes a transport suffix. Hub success still requires two
fresh matching reports; mismatched reports do not confirm a command.

Packet debug logs retain the original payload byte count and add `frame_bytes`
and `trailing_bytes` counts for validated binary frames. No suffix values or raw
payload bytes are logged. The issue #28 excerpt alone does not establish the
extra byte's value; offline tests cover synthetic suffixes, including a 27-byte
payload containing a complete 26-byte Bdata report.

### Independent command transactions

Each Christmas light has its own command transaction lock and pending verification.
A light waiting for a report does not block commands to a different light, including
other children of its hub. Repeated commands to the same light remain ordered.
All children of a hub still share its outbound wire pacer: controls, status reads,
and keepalives share the same ordered wire without an artificial delay.
Independent hubs and direct Wi-Fi endpoints use separate wire locks. Background status sweeps run independently
across hubs and use each light's transaction lock.

This does not add unsolicited cloud reports or change the five-minute full status
refresh interval. External NOMA-app changes without incoming reports may therefore
remain stale until a supported status read obtains a new report. Gen 1 still has
no established genuine power-read request.

### External changes and report limitations

Hub status reads run every 30 seconds even if the local listener is disabled or
cannot bind TCP 8080. They use the same per-light transaction locks and per-hub
ordered hub wire as controls, with background read staggering kept separate. Auto can obtain the reads over MQTT; Local only
still forbids cloud fallback. Polling is not a push guarantee: a vendor-app local
session can interrupt HA's local connection, and reports may be delayed or absent.
The five-minute device inventory refresh remains separate.

Direct Gen 1 strings have no established state-preserving power query. External
app changes that produce no report cannot be reflected reliably. Likewise,
missing/black RGB in a hub report does not establish the physical colour. A
last-commanded colour remains explicitly assumed, not genuine RGB readback.
These cases are still open protocol limitations, not fixed by faster polling.

During the local handshake, a bounded number of complete recognised BLE-presence
or valid Bdata frames may precede the MAC identity. They are discarded before
identity and account ownership are validated. Unknown input remains rejected;
no address, raw identity, or payload data is added to logs. This handles stream
misalignment, but does not identify the source of every rejected connection.

### Command tracing and log volume

At debug level, each Christmas command has a random transaction ID, process-local
session, target slot, and endpoint slot. Events distinguish queueing, lock
acquisition, wire queue and pacing delays, transport selection, dispatch, read
requests/results, retries, and completion/cancellation. Matching readback events
retain the originating transaction even when received on another callback context.
Only allowlisted field names are included; commanded/reported values are omitted.

`queue_ms` measures the wait at the corresponding transaction or wire lock.
`pacing_ms` is the required wire-spacing wait; `wire_ms` measures the local
write/drain or MQTT publish call, not physical delivery time. `dispatched` records
the write/publish boundary and does not prove the device acted. A later drain
failure remains uncertain and is not replayed through cloud. An `assumed` outcome
is distinct from a successful hub transaction with genuine matching readbacks.
The wire path is serialized without a universal minimum-delay gate.
The same anonymous transaction envelope traces iQ lock waits and LAN/cloud
selection; its `acknowledged` completion does not claim physical verification.
Background status reads do not inherit an unrelated command transaction.

Routine MAC/BLE packet entries and unchanged online-only updates emit at most once
per minute per anonymous stream, with the number suppressed included on the next
entry. Full status reports, online changes, and command events are retained.
Repeated local rejection reasons are sampled per listener. Sampling affects logs
only; it never drops reports, updates, or commands.

Background task failures are retrieved and reported categorically so an unhandled
exception cannot print a transport's private URL or payload. REST and vendor-SDK
boundaries suppress private exception chains; routine teardown and local transport
failures now have safe reason logs. No raw packets, MQTT topics, addresses, account
identifiers, keys, signed URLs, or exception messages are added to these logs.

### Bounded hub verification without write replay

Hub controls dispatch their state-changing frames once. Missing or contradictory
readbacks cause only status-read retries, up to three read attempts; they never
replay the palette, animation, or power writes. Success requires one complete matching report received after the final command write is
dispatched. A timeout or exhausted contradictory reports remains an error, not
an optimistic success. Periodic status sweeps skip hubs with active transactions,
whose controls already request state, instead of adding redundant reads behind
those transactions. The next poll can refresh an idle hub.

Every write and status retry retains the shared ordered hub wire. Commands to the
same light remain ordered; commands are not discarded or coalesced. This removes
avoidable write-replay and background-poll backlog, but does not eliminate vendor
cloud latency or prove freshness through a protocol request ID (none established).

### Single-report hub confirmation

The inspected Android 4.2.2 app's `MyApp.i0/j0` decoders forward individual A6
reports as handler message 29; `MainActivity` consumes each report to update the
light. No two-matching-report gate was identified in that path. The integration's
double-read rule was introduced in PR #22 alongside endpoint pacing and the
removal of a household feedback automation; the historical record did not isolate
that extra read as a remedy for the shutdown failure.

Hub commands now finish on the first complete report matching the expected fields
after the final command write is sent. If that report arrives during the write,
no explicit status query is required. Reports received before that boundary, partial
notifications, invalid frames, and reports for another light cannot confirm it.
Contradictory or missing replies retry only the status read, at most three times.
Writes are never replayed due to absent confirmation. No request/response sequence
ID has been established, so receipt after dispatch is not proof against every
possible delayed report. The double-read workaround did not establish that proof
either. The existing handling for unreported RGB remains explicitly assumed.

### Gen 1 direct transport timing

The Android 4.2.2 direct branch of `MyApp.r0` dispatches to `MyApp.l.g` for LAN
or directly to the MQTT publish call. `l.g` starts its writer task, whose `run`
method writes and flushes without an inter-command sleep. These dispatch paths
were checked in smali as well as reconstructed Java. Timer/UI scheduling elsewhere
is not evidence for a universal 500 ms direct-device command interval.

Identified Gen 1 endpoints therefore use no added fixed command gap. Their per-light
transaction lock and per-endpoint wire lock still preserve order; transport drain
and normal I/O scheduling still take time. Identity/presence keepalive scheduling
is unchanged. Hub endpoints likewise dispatch without an artificial command gap, including
when they share a listener with Gen 1 devices. Background hub reads are scheduled
separately at 500 ms spacing.
This is an application dispatch-path finding, not a measured firmware throughput
limit or a guarantee for every device model.

### Diagnosing framing rejections and shared-wire contention

Identity-rejection logs include a listener-local connection number, anonymous
peer slot, whether the peer matches a previously known endpoint address, first
and failing allowlisted packet categories, byte counts, and skipped-report counts.
An accepted identity binds that connection/peer slot to an anonymous endpoint slot.
Peer slots are sequential process-local labels, not hashes or partial addresses.
HTTP-like/TLS-like categories are heuristics, not proof of the connection source.
No incoming bytes, MAC/IP addresses, ports, device names, or raw prefixes are logged.

Command queue events can identify the blocking transaction for the same light.
Wire queue events include queue depth and whether the current holder is a command,
status read, keepalive, identity query, or metadata query. When another command
holds it, its anonymous transaction ID is included. These diagnostics distinguish
per-light verification wait from shared hub wire contention without changing
queue order, pacing, or report handling. Rejection sampling remains in place.

### Applying the app's asynchronous report path

The app's direct/hub sender routes frames to the LAN writer or MQTT publisher;
individual received status reports are forwarded to the UI handler. An explicit
A6 read is a separate action, not a required second acknowledgement. A complete
matching report received after the final outgoing frame now satisfies the pending
HA command without an extra query. If none arrives, bounded status reads obtain
confirmation. Missing/partial/contradictory reports still cannot claim success.
Trace results label the source `post_write` or `status_read`; neither implies a
protocol transaction ID, which has not been established.

The app receive parser also recognises wifiv/timer, direct power/brightness/mode/
colour reports, and forwarded Bswitch/Bbright/Btheme/Bcolor reports. The bounded
pre-identity reader can discard those complete recognised records before requiring
the MAC identity and account ownership check. It never publishes unauthenticated
state or scans arbitrary unknown input for an identity. This covers valid early
report framing, not every possible origin of the reported rejections.

### Hub dispatch timing evidence

In Android 4.2.2, `MyApp.r0` groups hub children and builds sendB frames, then
calls `MyApp.l.g` or MQTT publish directly. `MyApp.p0` takes the same transport
path for explicit child operations, including the separate A6 reader `MyApp.b`.
The LAN writer starts a write/flush task without an inter-command sleep.
These routing/writer methods were checked in smali as well as reconstructed Java.
The 500 ms scheduling found in `MainActivity` message125 is a child discovery/read
schedule (`mf.size() * 500`), not a universal command gate or a firmware speed
specification. Consequently there is no Advanced hub interval option.

### Rapid commands to the same hub light

The per-light lock covers staging and writing frames, not the subsequent wait for
status. A newer command can therefore dispatch without waiting for an older
command's readback timeout. All requested writes remain ordered; none are silently
coalesced or dropped. Staging uses the previous dispatched intent when needed,
without publishing it as measured state.

After the newer operation is staged, it supersedes the older confirmation wait.
The older call completes with `outcome=superseded` in debug traces: that means its
write was dispatched and replaced by a newer request, not that the physical state
was confirmed. The latest command still requires a complete matching report, with
bounded read-only retries. Retired waits cannot retry or apply cached reports over
the latest transaction. The anonymous `superseded_by` transaction link makes this
visible without exposing device identifiers or commanded values.

Background polling skips hubs with pending confirmations as well as active writes.
Wire writes still use the shared ordered endpoint path. This matches the inspected
app's separation between dispatching writes and consuming asynchronous reports;
it does not establish a hardware timing guarantee or add an artificial rate gate.

### Returning from the NOMA app in Auto

A validated vendor-app discovery advertisement yields HA's Christmas LAN
sessions to the app. Auto reasserts its cloud subscriptions, reconnects a
disconnected MQTT transport, and requests read-only hub state. A broker
connection or successful publish alone does not establish device delivery;
hub commands still require their matching state reports. Local only never
starts this cloud handoff.

Local recovery stays paused while the app continues advertising. After 120
seconds without a valid app advertisement, yielded endpoints receive one
broadcast recovery advertisement, subject to the shared 60-second throttle.
Subsequent recovery retains the existing throttled retry policy. Each returned
hub requests fresh child state independently; no integration reload is needed.
Debug logs distinguish continued app activity, cloud handoff failures, and
post-app broadcast recovery without including network addresses or payloads.
