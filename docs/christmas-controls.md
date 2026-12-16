# Christmas controls and light groups

## Individual controls

| Control | Use |
| --- | --- |
| Light entity | Power, brightness, exact RGB color, and effects. |
| Color preset | All 39 app presets (programmes 6–44): colors, whites, holiday combinations, and multicolor themes such as Red & Green. |
| Effects | Shows and multicolor themes, plus Solid color. |
| Animation | Steady, Glimmer, or Chasing where supported by the selected programme. |
| Speed | Animation speed where the selected effect supports it. |

The RGB picker uses the app's exact-color command format. Selecting Solid color
returns to the stored color or named color preset. The app's regular colors and
whites appear under Color preset rather than Effects.

## Group control

Create a native Home Assistant light group containing the Christmas light entities
you want to operate together. Target that group from dashboards and automations.
For voice control through a bridge such as MatterHub, expose the group through
that bridge.

NOMA Connect handles command pacing for all callers. Automations do not need
extra command-spacing delays. Avoid feedback automations that copy every member's
reported state to its peers: a delayed report can otherwise become a new command.
Scheduled actions can target the group while leaving manual control available
between their scheduled events.

## Command handling

Christmas controls, status reads, and keepalives share one paced outbound path per
hub. Control commands request matching status readbacks before reporting success.
See [command pacing and verification](local-control.md#christmas-command-pacing-and-verification)
for timing, retry, and transport details.

See [hub diagnostics](hub-availability.md) for Method, Local, Cloud, and the
individual Hub connection sensors.
