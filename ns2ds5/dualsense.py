# SPDX-License-Identifier: MIT
# Descriptor and feature-report bytes captured from a real DualSense, via
# flydigi-apex4-linux (MIT); report layouts after inputtino (MIT) -- see NOTICE.
"""The DualSense target: what to create, how to answer, how to pack a report.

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

from .config import Profile
from .state import PadState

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

# Input report 0x01 (USB), 64 bytes. Offsets include the report id.
REPORT_LEN = 64
# byte 8: hat in the low nibble, face buttons above it
SQUARE, CROSS, CIRCLE, TRIANGLE = 0x10, 0x20, 0x40, 0x80
# byte 9
L1, R1, L2, R2, CREATE, OPTIONS, L3, R3 = 0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80
# byte 10 (Edge adds the upper nibble)
PS, TOUCHPAD, MUTE = 0x01, 0x02, 0x04
EDGE_FN1, EDGE_FN2, EDGE_LPADDLE, EDGE_RPADDLE = 0x10, 0x20, 0x40, 0x80
HAT_NEUTRAL = 8

# DualSense control (config.TARGETS) -> (byte offset, mask). Which pad button
# drives which control is the profile's business (config.Profile); the d-pad
# and L2/R2 are handled separately because they are not plain bits.
TARGET_BITS = {
    "cross": (8, CROSS), "circle": (8, CIRCLE), "square": (8, SQUARE), "triangle": (8, TRIANGLE),
    "l1": (9, L1), "r1": (9, R1), "create": (9, CREATE), "options": (9, OPTIONS),
    "l3": (9, L3), "r3": (9, R3),
    "ps": (10, PS), "touchpad": (10, TOUCHPAD), "mute": (10, MUTE),
}
EDGE_TARGET_BITS = {
    "lpaddle": (10, EDGE_LPADDLE), "rpaddle": (10, EDGE_RPADDLE),
    "fn1": (10, EDGE_FN1), "fn2": (10, EDGE_FN2),
}

_HAT = {(0, -1): 0, (1, -1): 1, (1, 0): 2, (1, 1): 3,
        (0, 1): 4, (-1, 1): 5, (-1, 0): 6, (-1, -1): 7}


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


def scales(calibration=CALIBRATION):
    """Raw units per deg/s (per gyro axis) and per g (per accel axis), derived
    the way hid-playstation and SDL derive them from report 0x05."""
    speed_2x = _s16(calibration, 18) + _s16(calibration, 20)
    gyro = tuple((abs(_s16(calibration, o)) + abs(_s16(calibration, o + 2))) / speed_2x
                 for o in range(6, 18, 4))
    accel = tuple((_s16(calibration, o) - _s16(calibration, o + 2)) / 2 for o in range(22, 34, 4))
    return gyro, accel


def mac_for(seed: str) -> bytes:
    """A stable, locally administered, unicast address derived from seed."""
    h = bytearray(hashlib.sha256(b"ns2ds5:" + seed.encode()).digest()[:6])
    h[0] = (h[0] | 0x02) & 0xFE
    return bytes(h)


def mac_str(mac: bytes) -> str:
    return ":".join(f"{x:02x}" for x in reversed(mac))  # reports store it LSB first


def features(mac: bytes):
    """Feature replies keyed by report id, id byte prepended exactly once."""
    blobs = dict(_FEATURES)
    blobs[0x05] = CALIBRATION
    blobs[0x09] = mac + blobs[0x09][6:]
    blobs[0x0B] = mac + blobs[0x0B][6:]
    return {rid: bytes([rid]) + blob for rid, blob in blobs.items()}


def _u8_axis(v):
    return max(0, min(255, round((v + 1.0) * 127.5)))


def _clamp16(v):
    return max(-32768, min(32767, round(v)))


def _deadzone(x, y, dz):
    """Radial deadzone, rescaled so the stick still reaches full deflection."""
    if dz <= 0.0:
        return x, y
    m = math.hypot(x, y)
    if m <= dz:
        return 0.0, 0.0
    k = min(1.0, (m - dz) / (1.0 - dz)) / m
    return x * k, y * k


TRIGGER_AS_BUTTON = 0.5      # a trigger mapped to a button presses it from half way


class Packer:
    """PadState (pad buttons) -> input report 0x01, through a Profile.
    Holds the sequence counter. set_profile() may be called between reports."""

    def __init__(self, edge=False, calibration=CALIBRATION, profile=None):
        self.gyro_scale, self.accel_scale = scales(calibration)
        self.seq = 0
        self.set_profile(profile or Profile(target="edge" if edge else "dualsense"))

    def set_profile(self, profile):
        self.profile = profile
        self.edge = profile.edge
        self.targets = profile.resolved()            # pad button -> control
        self.bits = dict(TARGET_BITS, **(EDGE_TARGET_BITS if self.edge else {}))

    def controls(self, s: PadState):
        """The set of DualSense controls the pad state presses."""
        return {self.targets[b] for b in s.buttons if b in self.targets}

    def pack(self, s: PadState) -> bytes:
        p = self.profile
        on = self.controls(s)
        lx, ly = _deadzone(s.lx, s.ly, p.deadzone)
        rx, ry = _deadzone(s.rx, s.ry, p.deadzone)
        pull = {"l2": 0.0, "r2": 0.0}
        for name, v in (("ltrigger", s.lt), ("rtrigger", s.rt)):
            t = self.targets.get(name)
            if t in pull:                        # stays analog, also when swapped
                pull[t] = max(pull[t], min(1.0, v))
            elif t and v > max(p.trigger_threshold, TRIGGER_AS_BUTTON):
                on.add(t)
        lt = 1.0 if "l2" in on else pull["l2"]
        rt = 1.0 if "r2" in on else pull["r2"]
        r = bytearray(REPORT_LEN)
        r[0] = 0x01
        r[1], r[2], r[3], r[4] = (_u8_axis(lx), _u8_axis(ly), _u8_axis(rx), _u8_axis(ry))
        r[5], r[6] = round(lt * 255), round(rt * 255)
        r[7] = self.seq
        dx = ("right" in on) - ("left" in on)
        dy = ("down" in on) - ("up" in on)
        r[8] = _HAT.get((dx, dy), HAT_NEUTRAL)
        for c in on:
            m = self.bits.get(c)
            if m:
                r[m[0]] |= m[1]
        if lt > p.trigger_threshold and r[5]:
            r[9] |= L2
        if rt > p.trigger_threshold and r[6]:
            r[9] |= R2
        gyro = s.gyro if p.gyro else (0.0, 0.0, 0.0)
        for i in range(3):
            struct.pack_into("<h", r, 16 + 2 * i, _clamp16(gyro[i] * self.gyro_scale[i]))
            struct.pack_into("<h", r, 22 + 2 * i, _clamp16(s.accel[i] * self.accel_scale[i]))
        # Units of 1/3 us; hid-playstation divides deltas by 3. Leaving it
        # static makes the motion device look dead.
        struct.pack_into("<I", r, 28, (s.timestamp_ns * 3 // 1000) & 0xFFFFFFFF)
        r[33] = r[37] = 0x80                 # no touch contacts
        r[53] = 0x2A                         # wired: full, charging done
        r[54] = 0x0C
        self.seq = (self.seq + 1) & 0xFF
        return bytes(r)


# Output report 0x02 (USB). Offsets relative to the report id.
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
