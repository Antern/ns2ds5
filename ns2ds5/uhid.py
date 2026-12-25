# SPDX-License-Identifier: MIT
# Adapted from flydigi-apex4-linux (MIT, Copyright (c) 2026 Jackwmtr /
# Mikalai Kaliaha) -- see NOTICE.
"""Minimal /dev/uhid binding: a kernel-side HID device driven from userspace.

uhid rather than uinput because a uhid device speaks real HID: it gets a hidraw
node, which is what Proton hands to a game as a genuine controller, and games
can send it output reports (rumble, lightbar, trigger effects) that come back
to us here.

Reference: include/uapi/linux/uhid.h. Every event is a u32 type followed by a
union; writes always send the full union size.
"""
import ctypes
import errno
import os
import select

UHID_PATH = "/dev/uhid"

UHID_DESTROY = 1
UHID_START = 2
UHID_STOP = 3
UHID_OPEN = 4
UHID_CLOSE = 5
UHID_OUTPUT = 6
UHID_GET_REPORT = 9
UHID_GET_REPORT_REPLY = 10
UHID_CREATE2 = 11
UHID_INPUT2 = 12
UHID_SET_REPORT = 13
UHID_SET_REPORT_REPLY = 14

BUS_USB = 0x03

RTYPE_FEATURE = 0
RTYPE_OUTPUT = 1
RTYPE_INPUT = 2

_DATA_MAX = 4096


class _Create2(ctypes.Structure):
    _pack_ = 1
    _layout_ = "ms"         # what _pack_ always meant; Python 3.19 wants it said
    _fields_ = [("name", ctypes.c_char * 128), ("phys", ctypes.c_char * 64),
                ("uniq", ctypes.c_char * 64), ("rd_size", ctypes.c_uint16),
                ("bus", ctypes.c_uint16), ("vendor", ctypes.c_uint32),
                ("product", ctypes.c_uint32), ("version", ctypes.c_uint32),
                ("country", ctypes.c_uint32), ("rd_data", ctypes.c_uint8 * _DATA_MAX)]


class _Input2(ctypes.Structure):
    _pack_ = 1
    _layout_ = "ms"
    _fields_ = [("size", ctypes.c_uint16), ("data", ctypes.c_uint8 * _DATA_MAX)]


class _Output(ctypes.Structure):
    _pack_ = 1
    _layout_ = "ms"
    _fields_ = [("data", ctypes.c_uint8 * _DATA_MAX), ("size", ctypes.c_uint16),
                ("rtype", ctypes.c_uint8)]


class _GetReport(ctypes.Structure):
    _pack_ = 1
    _layout_ = "ms"
    _fields_ = [("id", ctypes.c_uint32), ("rnum", ctypes.c_uint8), ("rtype", ctypes.c_uint8)]


class _GetReportReply(ctypes.Structure):
    _pack_ = 1
    _layout_ = "ms"
    _fields_ = [("id", ctypes.c_uint32), ("err", ctypes.c_uint16),
                ("size", ctypes.c_uint16), ("data", ctypes.c_uint8 * _DATA_MAX)]


class _SetReport(ctypes.Structure):
    _pack_ = 1
    _layout_ = "ms"
    _fields_ = [("id", ctypes.c_uint32), ("rnum", ctypes.c_uint8), ("rtype", ctypes.c_uint8),
                ("size", ctypes.c_uint16), ("data", ctypes.c_uint8 * _DATA_MAX)]


class _SetReportReply(ctypes.Structure):
    _pack_ = 1
    _layout_ = "ms"
    _fields_ = [("id", ctypes.c_uint32), ("err", ctypes.c_uint16)]


class _Union(ctypes.Union):
    _pack_ = 1
    _layout_ = "ms"
    _fields_ = [("create2", _Create2), ("input2", _Input2), ("output", _Output),
                ("get_report", _GetReport), ("get_report_reply", _GetReportReply),
                ("set_report", _SetReport), ("set_report_reply", _SetReportReply)]


class _Event(ctypes.Structure):
    _pack_ = 1
    _layout_ = "ms"
    _fields_ = [("type", ctypes.c_uint32), ("u", _Union)]


EVENT_SIZE = ctypes.sizeof(_Event)


class UHIDError(Exception):
    pass


class Device:
    """One virtual HID device. Feature reports are answered from a dict keyed
    by report number; the values must already include the report id byte."""

    def __init__(self, *, name, vendor, product, descriptor, features,
                 phys="", uniq="", bus=BUS_USB, version=0x100, before_first_feature=None):
        self.features = dict(features)
        self.unknown = set()     # feature reports asked for that we do not have
        # Called once, before the first feature report is answered. The driver
        # probing us creates the hidraw node first and the evdev nodes only
        # after its feature reads succeed, so holding the first reply orders
        # what userspace sees -- see hidraw.wait_ready().
        self._gate = before_first_feature
        self.started = False
        self.opened = False
        try:
            self.fd = os.open(UHID_PATH, os.O_RDWR | os.O_CLOEXEC)
        except FileNotFoundError as exc:
            raise UHIDError(f"{UHID_PATH} missing: the uhid module is not loaded") from exc
        except PermissionError as exc:
            raise UHIDError(f"{UHID_PATH} is not writable: run sudo ./install.sh "
                            "(see README)") from exc
        ev = _Event(type=UHID_CREATE2)
        c = ev.u.create2
        c.name, c.phys, c.uniq = name.encode()[:127], phys.encode()[:63], uniq.encode()[:63]
        c.rd_size, c.bus, c.vendor, c.product, c.version = len(descriptor), bus, vendor, product, version
        ctypes.memmove(c.rd_data, bytes(descriptor), len(descriptor))
        self._write(ev)

    def fileno(self):
        return self.fd

    def _write(self, ev):
        n = os.write(self.fd, bytes(memoryview(ev).cast("B")))
        if n != EVENT_SIZE:
            raise UHIDError(f"short write to {UHID_PATH} ({n}/{EVENT_SIZE})")

    def send_input(self, report):
        ev = _Event(type=UHID_INPUT2)
        ev.u.input2.size = len(report)
        ctypes.memmove(ev.u.input2.data, bytes(report), len(report))
        self._write(ev)

    def poll(self):
        """Handle everything queued without blocking. Yields (rtype, data) for
        output and set-feature reports; answers get-feature itself, because a
        driver probing the device (hid-playstation reads calibration, pairing
        and firmware info) detaches when a request goes unanswered."""
        while select.select([self.fd], [], [], 0)[0]:
            raw = os.read(self.fd, EVENT_SIZE)
            if not raw:
                return
            ev = _Event()
            ctypes.memmove(ctypes.byref(ev), raw, min(len(raw), EVENT_SIZE))
            t = ev.type
            if t == UHID_START:
                self.started = True
            elif t == UHID_STOP:
                self.started = False
            elif t == UHID_OPEN:
                self.opened = True
            elif t == UHID_CLOSE:
                self.opened = False
            elif t == UHID_OUTPUT:
                o = ev.u.output
                yield o.rtype, bytes(o.data[:min(o.size, _DATA_MAX)])
            elif t == UHID_GET_REPORT:
                if self._gate:
                    gate, self._gate = self._gate, None
                    gate()
                g = ev.u.get_report
                payload = self.features.get(g.rnum) if g.rtype == RTYPE_FEATURE else None
                rep = _Event(type=UHID_GET_REPORT_REPLY)
                r = rep.u.get_report_reply
                r.id = g.id
                if payload is None:
                    self.unknown.add(g.rnum)
                    r.err = errno.EIO
                else:
                    r.size = len(payload)
                    ctypes.memmove(r.data, payload, len(payload))
                self._write(rep)
            elif t == UHID_SET_REPORT:
                s = ev.u.set_report
                rep = _Event(type=UHID_SET_REPORT_REPLY)
                rep.u.set_report_reply.id = s.id
                self._write(rep)
                yield s.rtype, bytes(s.data[:min(s.size, _DATA_MAX)])

    def destroy(self):
        if self.fd is None:
            return
        try:
            self._write(_Event(type=UHID_DESTROY))
        except OSError:
            pass
        os.close(self.fd)
        self.fd = None
