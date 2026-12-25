# SPDX-License-Identifier: MIT
"""SDL gamepad source: picks a physical pad and turns its reports into PadState.

Any controller SDL supports works; the Switch 2 Pro is just the first one this
was built for. Sony pads are skipped by default -- they need no bridge, and our
own virtual DualSense is one of them.
"""
import ctypes as C
import math

from . import sdl
from .quiet import Quiet
from .state import BUTTONS, PadState

# Never bridge these: real Sony pads, and Steam's own virtual gamepad.
SKIP_VENDORS = {0x054C}
SKIP_IDS = {(0x28DE, 0x11FF)}

RAD2DEG = 180.0 / math.pi
STANDARD_GRAVITY = 9.80665


def init():
    """Start SDL for a windowless process. Called once, before anything else."""
    # Without a window SDL only delivers controller input with this set.
    sdl.lib.SDL_SetHint(b"SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", b"1")
    # Our virtual DualSense appears as a hidraw device; keep SDL's PS5 driver
    # off it so we never open (or send LED reports to) our own output.
    sdl.lib.SDL_SetHint(b"SDL_JOYSTICK_HIDAPI_PS5", b"0")
    if not sdl.lib.SDL_Init(sdl.INIT_GAMEPAD | sdl.INIT_SENSOR):
        raise RuntimeError(f"SDL_Init failed: {sdl.error()}")


def eligible(vendor, product, want=None):
    if want:
        return (vendor, product) == want
    return vendor not in SKIP_VENDORS and (vendor, product) not in SKIP_IDS


def list_pads(active_id=None, want=None):
    """Every gamepad SDL sees, as dicts for display and the control socket."""
    return [{"id": jid, "vid": vid, "pid": pid, "name": name, "type": sdl.gamepad_type(jid),
             "path": sdl.gamepad_path(jid), "active": jid == active_id,
             "eligible": eligible(vid, pid), "preferred": (vid, pid) == want}
            for jid, vid, pid, name in sdl.gamepads()]


class Source:
    def __init__(self, want=None, log=print):
        self.want = want            # (vid, pid) to insist on, or None for "first eligible"
        self.log = log
        self.quiet = Quiet(log)
        self.pad = None
        self.pad_id = None
        self.info = None            # (vendor, product, name, serial)
        self.caps = {}              # {"gyro", "accel", "rumble": bool, "type": str, "buttons": [str]}
        self.state = PadState()
        self._f3 = (C.c_float * 3)()

    # -- connection -------------------------------------------------------

    def try_open(self, only_id=None):
        """Open the first eligible pad, or exactly only_id (any vendor: the
        user picked it)."""
        if self.pad:
            return True
        for jid, vid, pid, name in sdl.gamepads():
            if only_id is not None:
                if jid != only_id:
                    continue
            elif not eligible(vid, pid, self.want):
                continue
            pad = sdl.lib.SDL_OpenGamepad(jid)
            if not pad:
                self.log(f"cannot open {name} {vid:04x}:{pid:04x}: {sdl.error()}")
                continue
            serial = (sdl.lib.SDL_GetGamepadSerial(pad) or b"").decode(errors="replace")
            self.pad, self.pad_id, self.info = pad, jid, (vid, pid, name, serial)
            sensors = []
            for kind, label in ((sdl.SENSOR_GYRO, "gyro"), (sdl.SENSOR_ACCEL, "accel")):
                if sdl.lib.SDL_GamepadHasSensor(pad, kind) and \
                        sdl.lib.SDL_SetGamepadSensorEnabled(pad, kind, True):
                    sensors.append(label)
            self.caps = {"gyro": "gyro" in sensors, "accel": "accel" in sensors,
                         "rumble": sdl.has_rumble(pad), "type": sdl.gamepad_type(jid),
                         "buttons": [b for i, b in enumerate(BUTTONS)
                                     if sdl.lib.SDL_GamepadHasButton(pad, i)]}
            self.log(f"source: {name} {vid:04x}:{pid:04x} sensors={'+'.join(sensors) or 'none'}"
                     f" rumble={'yes' if self.caps['rumble'] else 'no'}")
            self.quiet.hold(sdl.gamepad_path(jid))
            self.state = PadState(connected=True)
            return True
        return False

    def close(self):
        self.quiet.release()
        if self.pad:
            sdl.lib.SDL_RumbleGamepad(self.pad, 0, 0, 0)
            sdl.lib.SDL_CloseGamepad(self.pad)
        self.pad = self.pad_id = self.info = None
        self.caps = {}
        self.state = PadState()

    # -- events -----------------------------------------------------------

    def handle(self, ev):
        """Feed one SDL event. Returns True when a fresh state is ready to send
        (one per controller report) or the pad went away."""
        t = ev.type
        if t == sdl.EV_GAMEPAD_UPDATE_COMPLETE and self.pad and ev.which == self.pad_id:
            self._snapshot(ev.timestamp_ns)
            return True
        if t == sdl.EV_GAMEPAD_REMOVED and self.pad and ev.which == self.pad_id:
            self.log("source disconnected")
            self.close()
            return True
        if t == sdl.EV_GAMEPAD_ADDED and not self.pad:
            return self.try_open()
        return False

    def _snapshot(self, ts):
        p, lib, s = self.pad, sdl.lib, self.state
        s.buttons = {b for i, b in enumerate(BUTTONS) if lib.SDL_GetGamepadButton(p, i)}
        ax = [lib.SDL_GetGamepadAxis(p, i) for i in range(6)]
        s.lx, s.ly, s.rx, s.ry = (max(-1.0, a / 32767.0) for a in ax[:4])
        s.lt, s.rt = max(0.0, ax[4] / 32767.0), max(0.0, ax[5] / 32767.0)
        if lib.SDL_GetGamepadSensorData(p, sdl.SENSOR_GYRO, self._f3, 3):
            s.gyro = tuple(v * RAD2DEG for v in self._f3)
        if lib.SDL_GetGamepadSensorData(p, sdl.SENSOR_ACCEL, self._f3, 3):
            s.accel = tuple(v / STANDARD_GRAVITY for v in self._f3)
        # Host time of the report, not the pad's own counter: SDL 3.4.18's
        # Switch 2 driver passes a 32-bit microsecond counter that wraps every
        # ~72 minutes (fixed in 3.4.22).
        s.timestamp_ns = ts
        s.connected = True

    # -- output -----------------------------------------------------------

    def rumble(self, strong, weak):
        """Levels 0..255. Held until changed, like real hardware -- SDL caps a
        single request at ~65 s, which is longer than any game effect."""
        if self.pad:
            sdl.lib.SDL_RumbleGamepad(self.pad, strong * 257, weak * 257,
                                      sdl.MAX_RUMBLE_MS if (strong or weak) else 0)

