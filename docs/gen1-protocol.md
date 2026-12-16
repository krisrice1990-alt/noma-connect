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
reports remain errors; command dispatch and presence never supply assumed power.
Hub children retain their full-status readback checks.

## Remaining device evidence

Static tracing identifies the real report formats and the incorrect integration
confirmation path. It has not established a separate Gen 1 full-state query,
or proven that the startup exchange causes a particular firmware to emit power.
Initial power remains unknown until a genuine power report arrives. A successful
simulated exchange does not demonstrate that the issue reporter's firmware sends
those reports. No physical-device test was performed for this change.
