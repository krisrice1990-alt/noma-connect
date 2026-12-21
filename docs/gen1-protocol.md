# First-generation Christmas protocol

This trace is based on NOMA Advanced Christmas Android 4.2.2 bytecode,
with Android 2.4.3 and 2.5.8 as historical references. It describes app behavior;
it does not certify every device firmware.

## Direct transport

A string connects to the controller TCP listener on port 8080 after LAN discovery.
The controller sends `mac?`; the identity reply contains the ASCII MAC at bytes
3–14 and `a` at byte 15 for a direct string. Presence is not power state.

In 4.2.2, `MyApp.i0` requests `getWifiVersion` for a known direct endpoint.
Its `wifiv=` reply is followed by `getT`. The latter reads timer settings:
`timer=` contains schedule enable/hour/minute triples, not current power.
These messages must be framed separately from coalesced state notifications.

`MyApp.G0` builds the D5 power command, opcode `0xBD`, with a binary 0/1
payload, XOR key and checksum. `q0`/`r0` choose the matching local socket
or MQTT. The direct path sends the frame without hub wrapping.

## Actual state reports

The LAN handler `MyApp.i0` and MQTT handler `MyApp.j0` recognize:

| Report | Actual value |
| --- | --- |
| `switch` + byte | Byte 6: binary zero means off; nonzero means on |
| `bright` + byte | Byte 6: dimmer value |
| `mode` + byte | Byte 4: programme value |
| `color` + RGB | Bytes 5-7: red, green, blue. Black is treated as no colour |

`MyApp$g.onMessageArrived` passes the original MQTT bytes to `j0`.
The switch handlers deliver the reported boolean to `MainActivity$f`, which
updates its powered-device list. No ASCII digit conversion is shown by this path.

`MyApp.b` builds `0xA6` but sends it only to hub children via `o0`.
There is no direct-string branch. Gen 1 notifications therefore cannot be
verified by waiting for two replies to this hub query.

NOMA Connect dispatches Gen 1 commands once and displays the commanded
fields as assumed state. It does not wait for a hub-only A6 response or retry
merely because a Gen 1 notification is absent. Transport failures still raise
errors without applying the desired state. Genuine reports override assumed
values, including reports received while a command is being dispatched.
Assumption is tracked per field, so a real brightness report does not falsely
confirm power. Home Assistant clears assumed state after all assumed fields
have real values. The initial on fallback is used only while power is unset;
it never replaces a commanded or reported off value.

Gen 1 commands serialize per direct endpoint, independently of hub verification.
All wire writes retain the shared per-endpoint pacing budget. Hub children keep
their full-status verification and retry behavior.

## Remaining device evidence

Static tracing identifies the real report formats and the incorrect integration
confirmation path. It has not established a separate Gen 1 full-state query,
or proven that the startup exchange causes a particular firmware to emit power.
Initial Gen 1 power is displayed as assumed on until a genuine power report
arrives. The factual device/cache power remains unset during that assumption. A successful
simulated exchange does not demonstrate that the issue reporter's firmware sends
those reports. No physical-device test was performed for this change.

## How the app initializes its power display

The local identity path does not obtain actual initial power:

1. `MyApp.i0` recognizes `mac` + ASCII MAC + `a` and, for a known string,
   sends handler message 2 containing only `addr`.
2. `MainActivity$g.handleMessage` handles message 2 by adding the address
   to both the online list (`ef`) and powered list (`if`) when first seen.
   No power field is read in this branch.
3. It calls `MainActivity.N3`, which invokes `f6`. That renderer sets the
   displayed `switch` boolean from membership in the powered list.
4. A real `switch` notification goes through `i0`/`j0` to
   `MainActivity$f` message 15, which adds/removes the address according
   to the reported byte.

This establishes an identity-based initial on value in the app, rather than a
power-state read. The powered list starts as an empty in-memory ArrayList.
The inspected search-list callback (`MyApp$f`) loads dimmer, programme, effect,
speed and colour into separate lists; it does not supply a power value to this
identity handler. These metadata fields are not a substitute for actual power.

NOMA Connect mirrors the app's initial on display for direct Gen 1 strings
whose power has never been reported. Home Assistant marks this display with
`assumed_state: true`. This is a display fallback: it does not write power to
the device, publish a command, or store the assumption as confirmed power.
A genuine `switch` report replaces the value and clears assumed state, including
when the report confirms on. A previously reported or cached power value is
preserved across discovery refreshes. Hub children do not use this fallback.
Identity, Wi-Fi version and timer replies do not count as power confirmation.
Subsequent successfully dispatched commands also use explicitly assumed state;
transport dispatch is not represented as a device acknowledgement.

## Timer response and clock synchronization

After a LAN `timer=` reply, `MyApp.i0` calls `MyApp.d`, which sends
`synT` followed by the current Unix time. This writes the device clock; it is
not an identified power-state request. NOMA Connect does not reproduce that
write as part of the read-only startup exchange. The APK does not establish
whether firmware emits a `switch` report after clock synchronization.

The direct `switch` receive branches only forward state to the UI. Tracing the
app's socket writers, MQTT publishers and discovery sender has not identified
an additional direct power-read command. A report parser establishes the report
format, but does not establish the firmware event that emits it. No candidate
write should be relabelled as a state-preserving query without evidence.

## Decompilation coverage and parser boundary

A fresh whole-APK JADX run was completed, including resources and all DEX
classes. The APK has one DEX with 6,178 class definitions; the bytecode
disassembly contains all 6,178 classes, including 290 application classes.
No native libraries are bundled in this base APK. The fresh MyApp/MainActivity
Java output has no unrecovered-method placeholders, but still contains JADX
control-flow warnings. The trace therefore checks critical branches in smali.

The parser now accepts the app's full A6 status layout only inside a hub
`Bdata` envelope. A bare direct-device A6 frame is ignored rather than
interpreted through the previously assumed hub layout. Actual `switch` reports provide explicit direct-device power. The app also
updates its power display from genuine brightness/programme notifications
(handlers 5 and 27), which the integration now follows. These corrections do not prove a
state-preserving initial-power request for firmware that sends no such report.

## Safe debug packet metadata

Debug logging includes incoming LAN chunks/reports and MQTT messages even when
no state update is parsed. Each entry contains a log-session ID, transport, receiving endpoint slot,
parsed target slots, an allowlisted packet kind, byte length and a validated
binary opcode when present. It never includes payload values, raw bytes, MAC/IP addresses, device
names, account details or authentication material. Slot numbers reset with the
process and do not identify a physical device outside that log session.

### Attributing a forwarded status report

`endpoint_slot` identifies the LAN/MQTT receiver. `target_slots` identifies the
light(s) found by parsing the report. A hub's Bdata/A6 packet therefore has the
hub as endpoint and the embedded child as target. Parsed-state log lines include
the same `session` and `target_slot`. Partial, invalid and unrecognized packets
have no claimed parsed target; their receiver alone is not proof of which light
changed state.

Each Christmas light exposes `packet_log_session`, `packet_device_slot` and
`packet_endpoint_slot` attributes. Match `packet_device_slot` to a report's
target slot to identify the HA light. Match the session too: numbers may be
reused after a Home Assistant restart. Share only these packet attributes when
reporting attribution. Raw device and hub MACs are not exposed as light state
attributes; use the anonymous slots for this comparison.

The Android 4.2.2 `onResume` implementation only manages its wake lock; it does
not itself issue a power-state read. Cold startup and existing asynchronous
handlers are separate paths. Its delayed A6 read handler still calls the
hub-child-only builder. These findings do not identify the firmware event
behind the isolated forwarded report, or establish what another Android/iOS
app version does. Phone OS and app version are needed when comparing app
observations with this trace.

## Auto cloud notifications

The 4.2.2 MQTT callbacks forward device-to-app messages to `MyApp.j0`.
Its decoded notifications go straight to `MainActivity` handlers: 15/25
switch, 5/28 dimmer, 27/26 programme, 30 hub colour, and 29 full hub status.
The integration subscribes to the same discovered endpoint topics. No separate
app-change push subscription was established by this trace.

Handler 30 selects programme 46 and marks the child on. Programme handlers
mark the corresponding light on; dimmer handlers mark it on for a positive
value and off for zero or a negative value. The last received notification wins. Handler 29
marks a hub child off when the switch is off or the dimmer is nonpositive.
Dimmer bytes use Java signed-byte semantics. Brightness outside 0-100 is
omitted rather than clamped, so it cannot falsely confirm a brightness
command. This is interpretation of
received notifications, not observation of another client's outbound
commands or inference from presence/account snapshots. Fixed programmes
use their defined preset colour.
MQTT callback regression tests cover decoding through HA notification without
any REST poll. They do not establish that every firmware emits these events
for every external app action. Silent devices/fields retain the Auto snapshot
fallback, and Local only still disconnects cloud access after load discovery.

### Restarting after app-made changes

Accepted Gen 1 account-snapshot values are saved after each refresh, including
colour, programme and brightness. On restart, cached Gen 1 values receive the
same bounded snapshot protection as restored command assumptions, even if the
previous account refresh cleared their assumption markings. This prevents stale
discovery defaults from replacing the restored display. Genuine reports still
replace restored values immediately, and subsequent account changes synchronize
after the existing protection window. No control commands are sent to restore
Home Assistant's display.
