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

`MyApp$g.onMessageArrived` passes the original MQTT bytes to `j0`.
The switch handlers deliver the reported boolean to `MainActivity$f`, which
updates its powered-device list. No ASCII digit conversion is shown by this path.

`MyApp.b` builds `0xA6` but sends it only to hub children via `o0`.
There is no direct-string branch. Gen 1 notifications therefore cannot be
verified by waiting for two replies to this hub query.

NOMA Connect listens for direct reports from the control-write edge and only
confirms when all required reported fields match. Brightness-only commands do
not require an unchanged power value to be repeated. Missing or mismatching
reports remain errors; command dispatch and presence never confirm actual power.
Hub children retain their full-status readback checks.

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
The initial display does not turn an unconfirmed control command into success.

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
interpreted through the previously assumed hub layout. Actual `switch` reports
remain the source of direct-device power. These corrections do not prove a
state-preserving initial-power request for firmware that sends no such report.
