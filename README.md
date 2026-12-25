# ns2ds5

**Use almost any gamepad on Linux as a PlayStation 5 DualSense.**

Many PC games support the DualSense properly: PlayStation button prompts and
gyro aiming. Most other pads reach those games as a plain Xbox controller, and
their gyro is lost. ns2ds5 reads your pad and shows games a virtual DualSense
instead.

- **Gyro and rumble** work, if your pad has them.
- **Extra buttons** (back buttons, small shoulder buttons) can become any
  DualSense button.
- **It starts by itself** when you connect the pad, and stops when you
  disconnect it.

What it cannot do: the DualSense's fine haptics and adaptive triggers. Rumble
uses your pad's two ordinary motors.

## Does my pad work?

Any pad that [SDL3](https://www.libsdl.org/) supports should. Tried so far:

| Pad | Connect it | Good to know |
|---|---|---|
| Nintendo Switch 2 Pro Controller | USB cable | GL and GR can be mapped |
| 8BitDo Ultimate 2 Wireless | 2.4 GHz dongle, turn on with **B + Home** | without B it starts in a mode that has no gyro and no back buttons |

A real DualSense or DualShock does not need this.

## Install

You need Linux with systemd, Python 3.11 or newer and SDL3 3.4 or newer. If one
is missing, the installer says so and changes nothing.

```sh
git clone https://github.com/Antern/ns2ds5.git
cd ns2ds5
sudo ./install.sh
```

Keep the folder: ns2ds5 runs from there.

*Why sudo?* Linux lets only an administrator allow virtual controllers. That is
needed once; ns2ds5 itself runs as you, without special rights.

### Let an AI assistant install it

Copy this into an assistant that can run commands on your PC, such as Claude Code:

```text
Install ns2ds5 on this Linux PC. It presents a gamepad to games as a virtual
DualSense. Source: https://github.com/Antern/ns2ds5

Rules
- Ask me before installing packages.
- Do not run sudo yourself. Show me the command, tell me what it does, and wait
  until I say I have run it.
- Do not edit udev rules, systemd units or Steam files by hand. The installer
  does what is needed.
- If a step fails, stop and show me the exact message. Do not work around it.

Steps
1. Check the requirements:
     python3 --version            (3.11 or newer)
     systemctl --user is-system-running   (any answer except "offline" is fine)
   Check SDL3 with the package manager. It must be 3.4 or newer. The package is
   "SDL3" on Fedora, "sdl3" on Arch, "libsdl3-0" on Debian and Ubuntu.
   If the distribution only has an older SDL3, stop and tell me: ns2ds5 will not
   work, and SDL3 should not be replaced system-wide for it.
2. Ask me where to keep the folder. It must stay there after installing.
   Suggest ~/ns2ds5. Then:
     git clone https://github.com/Antern/ns2ds5.git <folder>
3. Read install.sh and udev/setup-common.sh and tell me in two or three
   sentences what they change.
4. Ask me to run this in a terminal:
     cd <folder> && sudo ./install.sh
5. Check the result, without sudo:
     ~/.local/bin/ns2ds5 selftest     must end with PASS
     ~/.local/bin/ns2ds5 check        shows permissions and connected pads
6. Ask me to connect my gamepad. An 8BitDo Ultimate 2 must be turned on with
   B + Home, on its 2.4 GHz dongle. Then check:
     systemctl --user is-active ns2ds5        should say "active"
     journalctl --user -u ns2ds5 -n 20 --no-pager        should name my pad after "source:"
7. Tell me to run "ns2ds5 config" to set up the buttons. It is an interactive
   screen, so I have to do that myself.
8. Tell me to turn Steam Input off for games with PlayStation support:
   game > Properties > Controller.

If something does not work, read "If something is wrong" in README.md first.
To undo everything: sudo ./uninstall.sh in the same folder.
```

## Set up your buttons

Connect the pad and run:

```sh
ns2ds5 config
```

1. Press `2`, then `L`, then the button on the pad you want to change.
2. Pick what games should get, with the arrow keys and Enter.
3. Press `3` to try it: left is your pad, right is what games see.
4. Press `S` to save and `Q` to quit.

```
    Button on the pad           What games get
   R4 (small, by RB)        →  (nothing)
   L4 (small, by LB)        →  Create
   PR (right, back)         →  Cross                  *
   PL (left, back)          →  R1                     *
   A                        →  Cross
   B                        →  Circle
```

Each kind of pad keeps its own setup. To begin with, buttons match by position:
the bottom one is Cross, whatever is printed on it. − is the touchpad click, and
the record or share button is Create.

## In games

- **Start Steam first, then connect the pad.** Otherwise Steam may take the pad
  before ns2ds5 can.
- **If the game supports PlayStation controllers, turn Steam Input off for it:**
  game → Properties → Controller. Otherwise the game still sees an Xbox pad.

## If something is wrong

`ns2ds5 check` shows what is in the way. The most common causes:

| Problem | Try this |
|---|---|
| Nothing happens when I connect the pad | Unplug it and connect it again with Steam already running. `journalctl --user -u ns2ds5` shows what ns2ds5 did. |
| Xbox buttons shown in the game | Turn Steam Input off for that game. Some games have their own setting for button icons. |
| No gyro | Turn Steam Input off for the game, and check that gyro is on in `ns2ds5 config`, tab 4. |
| No gyro or back buttons on an 8BitDo | Turn it off, then on with **B + Home**, using the dongle. |
| No gyro in PRAGMATA | It does not work in the hub. Try it while aiming in a level. |
| Button presses count twice | Steam may show the game a second, Xbox pad. Hide your pad from Steam; see below. |
| No vibration in one game, but Steam's "Ping" vibrates the pad | The game may only use the DualSense's fine haptics, which ns2ds5 cannot pass on. PRAGMATA sends no ordinary rumble. |
| Buttons are mixed up, and Steam says "PS5 Controller" | Steam saved a wrong layout; see below. |

**Steam's wrong layout:** close Steam and make a copy of
`~/.local/share/Steam/config/config.vdf`. In the original, find
`SDL_GamepadBind` and delete the line that starts with `030000004c050000e60c`.
If that line ends with a `"`, keep the `"` at the end of the line before. Start Steam, and do
not run its controller calibration on the virtual pad.

**Hide your pad from Steam:** Steam can turn the original pad into an extra Xbox
pad, next to the virtual DualSense. This was seen with the 8BitDo Ultimate 2.
Close Steam and make a copy of `~/.local/share/Steam/config/config.vdf`. In the
original, add this line at the very end, just before the last `}`:

```
"controller_blacklist"		"2dc8/6012"
```

`2dc8/6012` is the 8BitDo Ultimate 2 turned on with B + Home; `ns2ds5 check` shows
the numbers of other pads. If the line is already there, add yours after a comma.
Steam then ignores that pad in all games, but still sees the virtual DualSense.
Delete the line to undo it.

**Games with Denuvo** can lock you out for a day if you change launch options or
Proton versions many times. Try things out in another game first.

## Update or remove

```sh
git pull && sudo ./install.sh     # update
sudo ./uninstall.sh               # remove, keep your button setup
sudo ./uninstall.sh --all         # remove everything
```

Then you can delete the folder.

## More

[docs/reference.md](docs/reference.md) has all commands, the configuration file,
how it works, and notes for developers.

These instructions were written with the help of Claude.

MIT licence. Parts come from other open-source projects, listed in
[NOTICE](NOTICE). Not affiliated with Sony, Nintendo, 8BitDo or Valve.
