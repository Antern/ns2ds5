# SPDX-License-Identifier: MIT
# Adapted from flydigi-apex4-linux (MIT, Copyright (c) 2026 Jackwmtr /
# Mikalai Kaliaha) -- see NOTICE.
"""A virtual HID device: the kernel's /dev/uhid.

uhid rather than uinput because a uhid device speaks real HID: it gets a hidraw
node, which is what Proton hands to a game as a genuine controller, and games
can send it output reports (rumble, lightbar, trigger effects) that come back
to us here.

We and the kernel exchange events: a u32 type, then the packed fields of that
event (include/uapi/linux/uhid.h). Reads return the largest event's size
whatever the type; writes may stop after the last field that matters.
"""
import errno
import os
import select
import struct

PATH = "/dev/uhid"
BUS_USB = 3
DATA_MAX = 4096
EVENT_SIZE = 4376

# To the kernel. Report data follows the last field.
CREATE2 = struct.Struct("<I 128s 64s 64s HHIIII")   # name phys uniq size bus vendor product version country
DESTROY = struct.Struct("<I")
INPUT2 = struct.Struct("<I H")                      # size
GET_REPORT_REPLY = struct.Struct("<I IHH")          # request, error, size
SET_REPORT_REPLY = struct.Struct("<I IH")           # request, error
# From the kernel. An output event has its data first, then size and kind.
OUTPUT = struct.Struct(f"<4x {DATA_MAX}s HB")
GET_REPORT = struct.Struct("<4x IBB")               # request, report number, kind
SET_REPORT = struct.Struct(f"<4x IBBH {DATA_MAX}s")  # request, report number, kind, size, data

T_DESTROY, T_OUTPUT, T_GET_REPORT, T_GET_REPORT_REPLY = 1, 6, 9, 10
T_CREATE2, T_INPUT2, T_SET_REPORT, T_SET_REPORT_REPLY = 11, 12, 13, 14
KIND_FEATURE, KIND_OUTPUT = 0, 1


class UHIDError(Exception):
    pass


class Device:
    """One virtual HID device. Feature reports are answered from a dict keyed
    by report number; the values must already include the report id byte."""

    def __init__(self, *, name, vendor, product, descriptor, features,
                 phys="", uniq="", before_first_feature=None):
        self.uniq = uniq
        self.features = features
        self.unknown = set()     # feature reports asked for that we do not have
        # The driver probing us creates the hidraw node first and the evdev
        # nodes only after its feature reads succeed, so holding the first reply
        # orders what userspace sees -- see hidraw.wait_ready().
        self.before_first_feature = before_first_feature
        try:
            self.fd = os.open(PATH, os.O_RDWR | os.O_CLOEXEC)
        except FileNotFoundError as e:
            raise UHIDError(f"{PATH} missing: the uhid module is not loaded") from e
        except PermissionError as e:
            raise UHIDError(f"{PATH} is not writable: run sudo ./install.sh (see README)") from e
        os.write(self.fd, CREATE2.pack(
            T_CREATE2, name.encode()[:127], phys.encode()[:63], uniq.encode()[:63],
            len(descriptor), BUS_USB, vendor, product, 0x100, 0) + descriptor)

    def send_input(self, report):
        os.write(self.fd, INPUT2.pack(T_INPUT2, len(report)) + report)

    def poll(self):
        """Handle everything queued, without blocking. Yields the output reports
        that were sent to the device."""
        while select.select([self.fd], [], [], 0)[0]:
            event = os.read(self.fd, EVENT_SIZE)
            kind = int.from_bytes(event[:4], "little")
            if kind == T_OUTPUT:
                data, size, report_kind = OUTPUT.unpack_from(event)
                if report_kind == KIND_OUTPUT:
                    yield data[:size]
            elif kind == T_GET_REPORT:
                self._answer(*GET_REPORT.unpack_from(event))
            elif kind == T_SET_REPORT:
                request, _, report_kind, size, data = SET_REPORT.unpack_from(event)
                os.write(self.fd, SET_REPORT_REPLY.pack(T_SET_REPORT_REPLY, request, 0))
                if report_kind == KIND_OUTPUT:
                    yield data[:size]

    def _answer(self, request, number, report_kind):
        """Every request needs a reply, if only an error: hid-playstation reads
        calibration, pairing and firmware info and gives up on silence."""
        if self.before_first_feature:
            self.before_first_feature()
            self.before_first_feature = None
        data = self.features.get(number) if report_kind == KIND_FEATURE else None
        if data is None:
            self.unknown.add(number)
        os.write(self.fd, GET_REPORT_REPLY.pack(
            T_GET_REPORT_REPLY, request, errno.EIO if data is None else 0, len(data or b""))
            + (data or b""))

    def destroy(self):
        try:
            os.write(self.fd, DESTROY.pack(T_DESTROY))
        except OSError:
            pass                 # closing removes it as well
        os.close(self.fd)
