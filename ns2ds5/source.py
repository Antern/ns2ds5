# SPDX-License-Identifier: MIT
"""The physical pad, read through SDL.

Any controller SDL supports works. Sony pads are skipped by default -- they need
no bridge, and our own virtual DualSense is one of them.
"""
import ctypes as C
import math

from . import sdl
from .quiet import Quiet
from .state import BUTTONS, PadState

SONY = 0x054C
STEAM_VIRTUAL_PAD = (0x28DE, 0x11FF)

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


def eligible(vid, pid, want=None):
    """Whether to relay this pad when nobody picked one by hand."""
    if want:
        return (vid, pid) == want
    return vid != SONY and (vid, pid) != STEAM_VIRTUAL_PAD


class Source:
    def __init__(self, want=None, log=print):
        self.want = want            # (vid, pid) to insist on, or None for the first eligible
        self.log = log
        self.quiet = Quiet(log)
        self.pad = None             # SDL's handle while open, and what we know about it:
        self.id = None
        self.info = None            # (vid, pid, name, serial)
        self.caps = {}              # {"gyro", "accel", "rumble": bool, "buttons": [str]}

    def open(self, only_id=None):
        """Open the first eligible pad, or exactly only_id (any make: the user
        picked it). Returns whether that worked."""
        for jid, vid, pid, name in sdl.gamepads():
            wanted = eligible(vid, pid, self.want) if only_id is None else jid == only_id
            if not wanted:
                continue
            pad = sdl.lib.SDL_OpenGamepad(jid)
            if pad:
                self._opened(pad, jid, vid, pid, name)
                return True
            self.log(f"cannot open {name} {vid:04x}:{pid:04x}: {sdl.error()}")
        return False

    def _opened(self, pad, jid, vid, pid, name):
        serial = (sdl.lib.SDL_GetGamepadSerial(pad) or b"").decode(errors="replace")
        self.pad, self.id, self.info = pad, jid, (vid, pid, name, serial)
        self.caps = {
            "gyro": sdl.lib.SDL_SetGamepadSensorEnabled(pad, sdl.SENSOR_GYRO, True),
            "accel": sdl.lib.SDL_SetGamepadSensorEnabled(pad, sdl.SENSOR_ACCEL, True),
            "rumble": sdl.has_rumble(pad),
            "buttons": [b for i, b in enumerate(BUTTONS) if sdl.lib.SDL_GamepadHasButton(pad, i)]}
        sensors = "+".join(k for k in ("gyro", "accel") if self.caps[k]) or "none"
        self.log(f"source: {name} {vid:04x}:{pid:04x} sensors={sensors}"
                 f" rumble={'yes' if self.caps['rumble'] else 'no'}")
        self.quiet.hold(sdl.gamepad_path(jid))

    def close(self):
        self.quiet.release()
        if self.pad:
            self.rumble(0, 0)
            sdl.lib.SDL_CloseGamepad(self.pad)
        self.pad = self.id = self.info = None
        self.caps = {}

    def read(self, timestamp_ns):
        """The pad's state now. The time is the host's, not the pad's own counter:
        SDL 3.4.18's Switch 2 driver passes a 32-bit microsecond counter that
        wraps every ~72 minutes (fixed in 3.4.22)."""
        axes = [sdl.lib.SDL_GetGamepadAxis(self.pad, i) / 32767 for i in range(6)]
        return PadState(
            {b for i, b in enumerate(BUTTONS) if sdl.lib.SDL_GetGamepadButton(self.pad, i)},
            *(max(-1.0, v) for v in axes[:4]), *(max(0.0, v) for v in axes[4:]),
            gyro=tuple(math.degrees(v) for v in self._sensor(sdl.SENSOR_GYRO, (0.0, 0.0, 0.0))),
            accel=tuple(v / STANDARD_GRAVITY
                        for v in self._sensor(sdl.SENSOR_ACCEL, (0.0, STANDARD_GRAVITY, 0.0))),
            timestamp_ns=timestamp_ns)

    def _sensor(self, kind, missing):
        values = (C.c_float * 3)()
        return values if sdl.lib.SDL_GetGamepadSensorData(self.pad, kind, values, 3) else missing

    def rumble(self, strong, weak):
        """Levels 0..255. Held until changed, like real hardware -- SDL caps a
        single request at ~65 s, which is longer than any game effect."""
        if self.pad:
            sdl.lib.SDL_RumbleGamepad(self.pad, strong * 257, weak * 257,
                                      sdl.MAX_RUMBLE_MS if strong or weak else 0)
