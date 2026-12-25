# ns2ds5 reference

The details behind the [README](../README.md).

## How it works

```
physical pad ──SDL3──► ns2ds5 ──/dev/uhid──► "DualSense" (054c:0ce6) ──hidraw──► Proton ──► game
     ▲                    │
     └──── rumble ◄───────┘
```

SDL reads the pad. The kernel's uhid interface turns our reports into a HID
device that the DualSense driver accepts, so Steam, Proton and games get the
raw device they expect from a real one. That is also why one step needs an
administrator: only root may open `/dev/uhid` until a udev rule allows it.
The relay itself never runs as root.

`install.sh` puts these in place, and `uninstall.sh` removes them:

| | |
|---|---|
| `/etc/udev/rules.d/70-ns2ds5.rules` | access to `/dev/uhid`; starts the service when a pad appears |
| `/etc/modules-load.d/ns2ds5.conf` | loads the `uhid` kernel module at boot |
| `~/.config/systemd/user/ns2ds5.service` | the relay; exits when the pad leaves |
| `~/.local/bin/ns2ds5` | link to the command in this folder |

## Commands

| | |
|---|---|
| *(automatic)* | plugging the pad in starts `ns2ds5.service`, unplugging stops it |
| `ns2ds5 config` | interactive setup: pick the pad, map buttons, test inputs and rumble |
| `ns2ds5 wrap -- %command%` | alternative to the service: relay only while one game runs |
| `ns2ds5 run` | relay in the foreground until Ctrl+C |
| `ns2ds5 check` | what is in the way: permissions, which pads SDL sees, Steam |
| `ns2ds5 selftest` | create the virtual pad and verify the kernel adopts it |
| `ns2ds5 monitor` | show live what a game reads from the running relay |
| `ns2ds5 rumble` | send a test rumble through the running relay |

`--edge` presents a DualSense Edge regardless of the profile, so back buttons
(GL/GR on the Switch 2 Pro) become real paddles. `--device VID:PID` picks a
pad when several are connected; otherwise the preferred pad from the config,
else the first non-Sony gamepad.

**8BitDo Ultimate 2 Wireless.** It starts in X-input mode, which has no gyro
and no back buttons. Use the 2.4 GHz dongle, turn the pad off, then hold **B**
and press **Home** for D-input. Its record button sends nothing to the PC in that mode, so it
cannot be mapped; Create is on L4 instead.

**One owner per USB pad.** Whoever opens a USB pad first owns it. A Steam
that starts while the pad is plugged in and the relay is not running claims
it, and SDL then cannot open it; replug the pad with Steam running.
`ns2ds5 check` tells you when something else holds the pad.

Games with native PlayStation support get the DualSense directly once Steam
Input is off for them. For games without it, Steam Input wraps the DualSense
as usual.

The log of `wrap` goes to `~/.local/state/ns2ds5/ns2ds5.log` -- Steam
discards a launch option's output.

## The setup tool

`ns2ds5 config` is a terminal UI (72x20 or larger). It talks to the running
relay -- starting one if needed -- so the virtual DualSense stays in place
while you configure and a running game sees every change immediately.

| Tab | |
|---|---|
| 1 Devices | every gamepad SDL sees; press a button on one to light up its row; Enter relays that pad (the virtual DualSense stays, no reconnect) |
| 2 Mapping | each pad button and the DualSense control it becomes; Enter picks, **L** finds a button by pressing it on the pad, D restores the default, X turns it off. Shows only the buttons your pad has, extra ones first, with their printed names on pads it knows. |
| 3 Test | side by side: what the pad sends and what a game reads (buttons, sticks, triggers, gyro, accel); H/W/B rumble the heavy/light/both motors, Space (or leaving the tab) stops |
| 4 Settings | DualSense or DualSense Edge, gyro on/off, stick deadzone, trigger threshold, preferred pad |

Changes apply live; **S** saves them to `~/.config/ns2ds5/config.toml`, one
profile per controller model (VID:PID), so each pad keeps its own mapping.
Switching DualSense ↔ Edge re-creates the virtual pad (games see a replug),
so the tool asks first. The file is plain TOML and safe to edit by hand:

```toml
device = "057e:2069"           # preferred pad, or "auto"

[pads."057e:2069"]
target = "edge"                # "dualsense" or "edge"
gyro = true
deadzone = 0.05
trigger_threshold = 0.0

[pads."057e:2069".map]         # pad button = DualSense control
lpaddle1 = "l3"
rpaddle1 = "r3"
```

Pad buttons (SDL's positional names): `south east west north back guide start
lstick rstick lshoulder rshoulder up down left right misc1 rpaddle1 lpaddle1
rpaddle2 lpaddle2 touchpad misc2 misc3 misc4 misc5 misc6 ltrigger rtrigger`.
DualSense controls: `cross circle square triangle up down left right l1 r1 l2
r2 l3 r3 create options ps touchpad mute none`, plus on an Edge `lpaddle
rpaddle fn1 fn2`.

## Mapping

Default: positional, like SDL: the bottom face button is Cross whatever is
printed on it, so on a Switch pad Y (left) is Square and B (bottom) is Cross.
Triggers are L2 and R2. −/select is the touchpad click and record/share is
Create. The 8BitDo Ultimate 2 hides its record button, so there L4 is Create.

| Switch 2 Pro | DualSense |
|---|---|
| B / A / Y / X (bottom/right/left/top) | Cross / Circle / Square / Triangle |
| L / R, ZL / ZR | L1 / R1, L2 / R2 (digital on this pad: 0 or full) |
| + / Home | Options / PS |
| − | touchpad click (where the DualSense touchpad is) |
| Capture | Create (the share-style button) |
| C | mic mute |
| GL / GR | Edge left / right paddle (`--edge` only) |

## Notes

- Gyro and accelerometer come through calibrated, at most about 250 times a
  second, the pace of a real DualSense. Faster pads are averaged in between, and
  button changes are always passed on at once.
- A d-pad press lasts at least 25 ms, because some pads report taps too short
  for a game to see. Longer presses end without delay.
- Timestamps are host time: SDL 3.4.18's Switch 2
  driver has a counter that wraps every ~72 minutes.
- Rumble is forwarded as the two classic motors. DualSense HD haptics travel
  over the controller's USB audio interface, which a virtual HID device cannot
  have, so games using audio haptics get no vibration from those effects.
- Games protected by Denuvo may lock you out for 24 h after repeated launch
  option or Proton changes. Test with `selftest` and `run` first, then set the
  launch option once.

## Development

```sh
python3 -m unittest discover -s tests -t .
```

To understand the relay, start with `bridge.py`; it is the loop that uses the
rest. The other two groups can be read on their own.

| The relay | |
|---|---|
| `bridge.py` | the loop: pad to game, rumble back, when to leave |
| `source.py`, `sdl.py` | the physical pad, read through SDL |
| `state.py` | what a pad is doing, independent of its make |
| `pacer.py` | evens out the pace; keeps short d-pad taps visible |
| `config.py`, `pads.py` | the mapping and its file; what we know about particular pads |
| `dualsense.py` | the DualSense's identity and reports |
| `uhid.py`, `hidraw.py` | the virtual device, and finding it in the system |
| `quiet.py` | keeps the real pad from being seen twice |

| `ns2ds5 config` | |
|---|---|
| `tool.py`, `tui.py` | what it does; how it looks |
| `control.py`, `remote.py` | the socket to the relay; what can be asked there |

| Commands | |
|---|---|
| `cli.py` | the command line |
| `wrap.py` | `ns2ds5 wrap` |
| `diagnose.py` | `check`, `selftest`, `monitor`, `rumble` |
