# SPDX-License-Identifier: MIT
# Descriptor and feature-report bytes captured from a real DualSense, via
# flydigi-apex4-linux (MIT); report layouts after inputtino (MIT) -- see NOTICE.
"""The DualSense as games see it: its identity, its reports, and creating one.

    create()               a virtual DualSense
    Packer.pack(state)     what our pad does      -> input report for the game
    unpack(report)         the same back, for showing what a game reads
    rumble_from_output()   output report of a game -> motor levels

The descriptor and feature blobs are served verbatim because hosts compare
bytes; invented ones do not work. Two of them are adjusted on purpose:

* 0x05 (IMU calibration) has its biases zeroed and each +/- pair made
  symmetric. The kernel ignores gyro bias but SDL -- which is what a game under
  Proton effectively runs -- subtracts it, so the capturing unit's offsets
  would turn into a permanent drift. Our gyro is already calibrated by its
  source, so zero bias is the truth here.
* 0x09 / 0x0B carry a Bluetooth address. It is replaced with a stable,
  locally administered one so the virtual pad has an identity of its own.
"""
import hashlib
import math
import struct

from . import hidraw, uhid
from .config import Profile

VENDOR = 0x054C
PRODUCT = 0x0CE6
PRODUCT_EDGE = 0x0DF2
NAME = "Sony Interactive Entertainment DualSense Wireless Controller"
NAME_EDGE = "Sony Interactive Entertainment DualSense Edge Wireless Controller"

# 289 bytes, read from a real DualSense (bcdDevice 0100). Also valid for the
# Edge: hid-playstation keys Edge behaviour off the product id alone.
DESCRIPTOR = bytes.fromhex(
    "05010905a1018501093009310932093509330934150026ff0075089506810206"
    "00ff09209501810205010939150025073500463b016514750495018142650005"
    "091901290f150025017501950f81020600ff0921950d81020600ff0922150026"
    "ff0075089534810285020923952f9102850509339528b10285080934952fb102"
    "850909249513b102850a0925951ab102850b09419529b102850c09429529b102"
    "85200926953fb102852109279504b10285220940953fb10285800928953fb102"
    "85810929953fb1028582092a9509b1028583092b953fb1028584092c953fb102"
    "8585092d9502b10285a0092e9501b10285e0092f953fb10285f00930953fb102"
    "85f10931953fb10285f20932950fb10285f40935953fb10285f509369503b102"
    "c0"
)

# Feature report payloads WITHOUT the leading id (see features()).
_FEATURES = {
    0x05: bytes.fromhex("00000a00000092226edd8a228add8a2276dd1c021c020320f8dfe51fe7dff21f"
                        "e4df0a0000000000"),
    0x09: bytes.fromhex("74e7d63a53350825001e00ee74d0bc00000000"),
    0x0B: bytes.fromhex("74e7d63a5335082500011e00ee74d0bc001e00ee74d0bc000000000000000000"
                        "000000000000000000"),
    0x20: bytes.fromhex("4a756c202034203230323531303a33383a343003000b00110800002a00100101"
                        "48020000000000000000003006000001000300101003000600000000000000"),
}

def _s16(b, off):
    return struct.unpack_from("<h", b, off)[0]


def _symmetric_calibration(blob):
    """Zero every bias and make each +/- pair symmetric at its mean magnitude,
    so the scales a host derives survive while the offsets disappear."""
    b = bytearray(blob)
    for off in (0, 2, 4):                      # gyro pitch/yaw/roll bias
        struct.pack_into("<h", b, off, 0)
    for off in range(6, 18, 4):                # gyro +/- per axis
        m = round((abs(_s16(b, off)) + abs(_s16(b, off + 2))) / 2)
        struct.pack_into("<hh", b, off, m, -m)
    for off in range(22, 34, 4):               # accel +/- per axis
        m = round((_s16(b, off) - _s16(b, off + 2)) / 2)
        struct.pack_into("<hh", b, off, m, -m)
    return bytes(b)


CALIBRATION = _symmetric_calibration(_FEATURES[0x05])


def _scales(calibration):
    """Raw units per deg/s (per gyro axis) and per g (per accel axis), derived
    the way hid-playstation and SDL derive them from report 0x05."""
    speed_2x = _s16(calibration, 18) + _s16(calibration, 20)
    gyro = tuple((abs(_s16(calibration, o)) + abs(_s16(calibration, o + 2))) / speed_2x
                 for o in range(6, 18, 4))
    accel = tuple((_s16(calibration, o) - _s16(calibration, o + 2)) / 2 for o in range(22, 34, 4))
    return gyro, accel


GYRO_SCALE, ACCEL_SCALE = _scales(CALIBRATION)


def mac_for(seed: str) -> bytes:
    """A stable, locally administered, unicast address derived from seed."""
    h = bytearray(hashlib.sha256(b"ns2ds5:" + seed.encode()).digest()[:6])
    h[0] = (h[0] | 0x02) & 0xFE
    return bytes(h)


def features(mac: bytes):
    """Feature replies keyed by report id, id byte prepended exactly once."""
    blobs = {**_FEATURES, 0x05: CALIBRATION,
             0x09: mac + _FEATURES[0x09][6:], 0x0B: mac + _FEATURES[0x0B][6:]}
    return {rid: bytes([rid]) + blob for rid, blob in blobs.items()}


def create(identity, phys, *, edge=False, on_ready=lambda seconds: None):
    """A virtual DualSense. The same identity always gets the same address, so
    hosts recognise it again. on_ready is told how long its hidraw node took to
    become usable, or None if it did not (see hidraw.py)."""
    mac = mac_for(identity)
    uniq = ":".join(f"{x:02x}" for x in reversed(mac))     # reports store it LSB first
    return uhid.Device(
        name=NAME_EDGE if edge else NAME, vendor=VENDOR, product=PRODUCT_EDGE if edge else PRODUCT,
        descriptor=DESCRIPTOR, features=features(mac), phys=phys, uniq=uniq,
        before_first_feature=lambda: on_ready(hidraw.wait_ready(uniq)))


# -- input report 0x01, from the pad to the game ------------------------------

REPORT_LEN = 64
# id, both sticks, both triggers, sequence number; buttons; gyro, accel; time
_INPUT = struct.Struct("<8B 3s 5x 3h 3h I")

# Controls that are one bit: (byte, mask). The d-pad is a number instead, in the
# low half of byte 8.
SQUARE, CROSS, CIRCLE, TRIANGLE = 0x10, 0x20, 0x40, 0x80
L1, R1, L2, R2, CREATE, OPTIONS, L3, R3 = 0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80
PS, TOUCHPAD, MUTE = 0x01, 0x02, 0x04
EDGE_FN1, EDGE_FN2, EDGE_LPADDLE, EDGE_RPADDLE = 0x10, 0x20, 0x40, 0x80
BITS = {
    "square": (8, SQUARE), "cross": (8, CROSS), "circle": (8, CIRCLE), "triangle": (8, TRIANGLE),
    "l1": (9, L1), "r1": (9, R1), "l2": (9, L2), "r2": (9, R2),
    "create": (9, CREATE), "options": (9, OPTIONS), "l3": (9, L3), "r3": (9, R3),
    "ps": (10, PS), "touchpad": (10, TOUCHPAD), "mute": (10, MUTE),
    "fn1": (10, EDGE_FN1), "fn2": (10, EDGE_FN2),
    "lpaddle": (10, EDGE_LPADDLE), "rpaddle": (10, EDGE_RPADDLE),
}
# (right - left, down - up) -> the d-pad's number, clockwise from up
HAT = {(0, -1): 0, (1, -1): 1, (1, 0): 2, (1, 1): 3,
       (0, 1): 4, (-1, 1): 5, (-1, 0): 6, (-1, -1): 7}
HAT_NEUTRAL = 8
HAT_CONTROLS = (("up",), ("up", "right"), ("right",), ("down", "right"),
                ("down",), ("down", "left"), ("left",), ("up", "left"))

TRIGGER_AS_BUTTON = 0.5      # a trigger mapped to a button presses it from half way


def _u8_axis(v):
    return max(0, min(255, round((v + 1.0) * 127.5)))


def _s16_scaled(values, scales):
    return [max(-32768, min(32767, round(v * k))) for v, k in zip(values, scales)]


def _deadzone(x, y, size):
    """Radial deadzone, rescaled so the stick still reaches full deflection."""
    tilt = math.hypot(x, y)
    if size <= 0.0:
        return x, y
    if tilt <= size:
        return 0.0, 0.0
    k = min(1.0, (tilt - size) / (1.0 - size)) / tilt
    return x * k, y * k


class Packer:
    """Turns PadStates into input reports, through a Profile."""

    def __init__(self, profile=None):
        self.seq = 0
        self.set_profile(profile or Profile())

    def set_profile(self, profile):
        self.profile = profile
        self.controls = profile.resolved()           # pad button -> DualSense control

    def _pressed(self, s):
        """(controls that are on, how far L2 is pulled, how far R2 is)."""
        on = {self.controls[b] for b in s.buttons if b in self.controls}
        pull = {"l2": 0.0, "r2": 0.0}
        for button, v in (("ltrigger", s.lt), ("rtrigger", s.rt)):
            control = self.controls.get(button)
            if control in pull:                      # stays analog, also when swapped
                pull[control] = max(pull[control], min(1.0, v))
            elif control and v > max(self.profile.trigger_threshold, TRIGGER_AS_BUTTON):
                on.add(control)
        for control, v in pull.items():
            if control in on:                        # a button mapped to L2 pulls it fully
                pull[control] = 1.0
            elif v > self.profile.trigger_threshold and round(v * 255):
                on.add(control)
        return on, pull["l2"], pull["r2"]

    def pack(self, s) -> bytes:
        p = self.profile
        on, l2, r2 = self._pressed(s)
        sticks = _deadzone(s.lx, s.ly, p.deadzone) + _deadzone(s.rx, s.ry, p.deadzone)
        buttons = bytearray(3)
        buttons[0] = HAT.get((("right" in on) - ("left" in on), ("down" in on) - ("up" in on)),
                             HAT_NEUTRAL)
        for control in on & BITS.keys():
            byte, mask = BITS[control]
            buttons[byte - 8] |= mask
        r = bytearray(REPORT_LEN)
        _INPUT.pack_into(
            r, 0, 0x01, *map(_u8_axis, sticks), round(l2 * 255), round(r2 * 255), self.seq,
            bytes(buttons),
            *_s16_scaled(s.gyro if p.gyro else (0.0, 0.0, 0.0), GYRO_SCALE),
            *_s16_scaled(s.accel, ACCEL_SCALE),
            # Units of 1/3 us; hid-playstation divides deltas by 3. Leaving it
            # static makes the motion device look dead.
            (s.timestamp_ns * 3 // 1000) & 0xFFFFFFFF)
        r[33] = r[37] = 0x80                 # no touch contacts
        r[53] = 0x2A                         # wired: full, charging done
        r[54] = 0x0C
        self.seq = (self.seq + 1) & 0xFF
        return bytes(r)


def unpack(report):
    """What a game reads from an input report: controls pressed, sticks -1..1
    and triggers 0..1, gyro in deg/s, accel in g. None for any other report."""
    if len(report) < REPORT_LEN or report[0] != 0x01:
        return None
    _, lx, ly, rx, ry, l2, r2, _, _, *motion, _ = _INPUT.unpack_from(report)
    controls = [c for c, (byte, mask) in BITS.items() if report[byte] & mask]
    hat = report[8] & 0x0F
    if hat < HAT_NEUTRAL:
        controls += HAT_CONTROLS[hat]
    return {
        "controls": controls,
        "axes": [(v - 127.5) / 127.5 for v in (lx, ly, rx, ry)] + [l2 / 255, r2 / 255],
        "gyro": [v / k for v, k in zip(motion[:3], GYRO_SCALE)],
        "accel": [v / k for v, k in zip(motion[3:], ACCEL_SCALE)],
    }


# -- output report 0x02, from the game to the pad -----------------------------

FLAG0_MOTOR, FLAG0_RUMBLE_NOT_HAPTICS = 0x01, 0x02
FLAG2_COMPATIBLE_VIBRATION = 0x04


def rumble_from_output(data):
    """Rumble level (strong, weak) as 0..255, None when the report says
    nothing about the motors. Lightbar/LED/trigger-only reports return None:
    games send those mid-rumble and they must not stop it. A report with no
    validity flags at all and zero motors is a stop -- that is what Steam
    sends, and treating it as 'no information' leaves rumble stuck on."""
    if len(data) < 48 or data[0] != 0x02:
        return None
    flag0, flag1, right, left, flag2 = data[1], data[2], data[3], data[4], data[39]
    if flag0 & (FLAG0_MOTOR | FLAG0_RUMBLE_NOT_HAPTICS) or flag2 & FLAG2_COMPATIBLE_VIBRATION:
        return left, right
    if not (flag0 or flag1 or flag2) and not (left or right):
        return 0, 0
    return None


def rumble_report(strong, weak):
    """The output report with which a game sets the motors, 0..255 each. The
    stop is Steam's: no flags, zero motors."""
    r = bytearray(48)
    r[0], r[1], r[3], r[4] = 0x02, FLAG0_MOTOR if strong or weak else 0, weak, strong
    return bytes(r)
