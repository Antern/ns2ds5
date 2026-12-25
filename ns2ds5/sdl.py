# SPDX-License-Identifier: MIT
"""The slice of SDL3 we use, through ctypes against the system library.

SDL is the source because it already speaks almost every controller --
including the Switch 2 Pro over USB, with gyro -- and normalises them all to
one positional layout. That is what lets this tool handle "any gamepad" without
per-device protocol code. No build step, no headers: just libSDL3.so.0.
"""
import ctypes as C
import os

INIT_GAMEPAD = 0x00002000
INIT_SENSOR = 0x00008000
SENSOR_ACCEL, SENSOR_GYRO = 1, 2

EV_GAMEPAD_BUTTON_DOWN = 0x651     # gamepad button event: u8 button at offset 20
EV_GAMEPAD_ADDED = 0x653
EV_GAMEPAD_REMOVED = 0x654
EV_GAMEPAD_UPDATE_COMPLETE = 0x65A   # one per controller report: all state applied

AXIS_LEFTX, AXIS_LEFTY, AXIS_RIGHTX, AXIS_RIGHTY, AXIS_LT, AXIS_RT = range(6)
MAX_RUMBLE_MS = 0xFFFF

_CANDIDATES = ("/usr/lib64/libSDL3.so.0", "/usr/lib/libSDL3.so.0", "libSDL3.so.0")


def _load():
    # Absolute paths first: under a Steam launch LD_LIBRARY_PATH points into
    # the Steam runtime, and its SDL is not the one we tested against.
    for p in _CANDIDATES:
        if os.path.isabs(p) and not os.path.exists(p):
            continue
        try:
            return C.CDLL(p)
        except OSError:
            continue
    raise OSError("libSDL3.so.0 not found (install SDL3 >= 3.4)")


lib = _load()

_SIGS = {
    "SDL_Init": ([C.c_uint32], C.c_bool),
    "SDL_Quit": ([], None),
    "SDL_GetError": ([], C.c_char_p),
    "SDL_GetVersion": ([], C.c_int),
    "SDL_SetHint": ([C.c_char_p, C.c_char_p], C.c_bool),
    "SDL_free": ([C.c_void_p], None),
    "SDL_GetGamepads": ([C.POINTER(C.c_int)], C.POINTER(C.c_uint32)),
    "SDL_GetGamepadNameForID": ([C.c_uint32], C.c_char_p),
    "SDL_GetGamepadVendorForID": ([C.c_uint32], C.c_uint16),
    "SDL_GetGamepadProductForID": ([C.c_uint32], C.c_uint16),
    "SDL_GetGamepadTypeForID": ([C.c_uint32], C.c_int),
    "SDL_GetGamepadPathForID": ([C.c_uint32], C.c_char_p),
    "SDL_GetGamepadProperties": ([C.c_void_p], C.c_uint32),
    "SDL_GetBooleanProperty": ([C.c_uint32, C.c_char_p, C.c_bool], C.c_bool),
    "SDL_OpenGamepad": ([C.c_uint32], C.c_void_p),
    "SDL_CloseGamepad": ([C.c_void_p], None),
    "SDL_GetGamepadID": ([C.c_void_p], C.c_uint32),
    "SDL_GetGamepadSerial": ([C.c_void_p], C.c_char_p),
    "SDL_GamepadHasSensor": ([C.c_void_p, C.c_int], C.c_bool),
    "SDL_SetGamepadSensorEnabled": ([C.c_void_p, C.c_int, C.c_bool], C.c_bool),
    "SDL_GetGamepadSensorData": ([C.c_void_p, C.c_int, C.POINTER(C.c_float), C.c_int], C.c_bool),
    "SDL_GamepadHasButton": ([C.c_void_p, C.c_int], C.c_bool),
    "SDL_GetGamepadButton": ([C.c_void_p, C.c_int], C.c_bool),
    "SDL_GetGamepadAxis": ([C.c_void_p, C.c_int], C.c_int16),
    "SDL_RumbleGamepad": ([C.c_void_p, C.c_uint16, C.c_uint16, C.c_uint32], C.c_bool),
    "SDL_WaitEventTimeout": ([C.c_void_p, C.c_int32], C.c_bool),
    "SDL_PollEvent": ([C.c_void_p], C.c_bool),
}
for _name, (_args, _res) in _SIGS.items():
    _f = getattr(lib, _name)
    _f.argtypes, _f.restype = _args, _res


def error():
    return (lib.SDL_GetError() or b"").decode(errors="replace")


def version():
    v = lib.SDL_GetVersion()
    return f"{v // 1000000}.{v // 1000 % 1000}.{v % 1000}"


class Event:
    """An SDL_Event buffer with the few fields we read. Layout (SDL3): u32
    type, u32 reserved, u64 timestamp (ns, SDL_GetTicksNS clock), u32 which."""
    __slots__ = ("buf",)

    def __init__(self):
        self.buf = C.create_string_buffer(128)

    @property
    def type(self):
        return int.from_bytes(self.buf.raw[0:4], "little")

    @property
    def timestamp_ns(self):
        return int.from_bytes(self.buf.raw[8:16], "little")

    @property
    def which(self):
        return int.from_bytes(self.buf.raw[16:20], "little")

    @property
    def button(self):
        return self.buf.raw[20]


def gamepads():
    """[(id, vendor, product, name)] for every gamepad SDL can see."""
    n = C.c_int()
    ids = lib.SDL_GetGamepads(C.byref(n))
    if not ids:
        return []
    try:
        return [(ids[i], lib.SDL_GetGamepadVendorForID(ids[i]), lib.SDL_GetGamepadProductForID(ids[i]),
                 (lib.SDL_GetGamepadNameForID(ids[i]) or b"?").decode(errors="replace"))
                for i in range(n.value)]
    finally:
        lib.SDL_free(ids)


# SDL_GamepadType, for display.
GAMEPAD_TYPES = {0: "unknown", 1: "generic", 2: "Xbox 360", 3: "Xbox One/Series", 4: "PS3",
                 5: "PS4", 6: "PS5", 7: "Switch Pro", 8: "Joy-Con L", 9: "Joy-Con R",
                 10: "Joy-Con pair", 11: "GameCube"}


def gamepad_type(jid):
    return GAMEPAD_TYPES.get(lib.SDL_GetGamepadTypeForID(jid), "other")


def gamepad_path(jid):
    return (lib.SDL_GetGamepadPathForID(jid) or b"").decode(errors="replace")


def has_rumble(pad):
    return bool(lib.SDL_GetBooleanProperty(lib.SDL_GetGamepadProperties(pad),
                                           b"SDL.joystick.cap.rumble", False))
