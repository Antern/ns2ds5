# SPDX-License-Identifier: MIT
"""uhid event handling against a socketpair standing in for /dev/uhid -- no
device is created, nothing appears on the system."""
import ctypes
import socket
import unittest

from ns2ds5 import uhid


def fake_device(features, gate=None):
    ours, kernel = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    dev = uhid.Device.__new__(uhid.Device)
    dev.unknown = set()
    dev.features, dev.started, dev.opened, dev._gate = dict(features), False, False, gate
    dev.fd = ours.fileno()
    dev._sock = ours                       # keep it alive
    return dev, kernel


def get_report(rid, req_id=7):
    ev = uhid._Event(type=uhid.UHID_GET_REPORT)
    ev.u.get_report.id, ev.u.get_report.rnum, ev.u.get_report.rtype = req_id, rid, uhid.RTYPE_FEATURE
    return bytes(memoryview(ev).cast("B"))


def parse(raw):
    ev = uhid._Event()
    ctypes.memmove(ctypes.byref(ev), raw, len(raw))
    return ev


class GetReport(unittest.TestCase):
    def test_answers_with_payload(self):
        dev, kernel = fake_device({0x09: b"\x09abc"})
        kernel.send(get_report(0x09))
        list(dev.poll())
        rep = parse(kernel.recv(uhid.EVENT_SIZE)).u.get_report_reply
        self.assertEqual((rep.id, rep.err, rep.size), (7, 0, 4))
        self.assertEqual(bytes(rep.data[:4]), b"\x09abc")

    def test_unknown_report_is_an_error_not_silence(self):
        dev, kernel = fake_device({})
        kernel.send(get_report(0x42))
        list(dev.poll())
        self.assertNotEqual(parse(kernel.recv(uhid.EVENT_SIZE)).u.get_report_reply.err, 0)

    def test_gate_runs_once_and_before_the_first_reply(self):
        seen = []

        def gate():
            kernel.setblocking(False)
            try:
                kernel.recv(uhid.EVENT_SIZE)
                seen.append("reply already sent")
            except BlockingIOError:
                seen.append("held")

        dev, kernel = fake_device({0x05: b"\x05x", 0x09: b"\x09y"}, gate=gate)
        kernel.send(get_report(0x05, 1))
        kernel.send(get_report(0x09, 2))
        list(dev.poll())
        self.assertEqual(seen, ["held"])
        kernel.setblocking(True)
        ids = [parse(kernel.recv(uhid.EVENT_SIZE)).u.get_report_reply.id for _ in range(2)]
        self.assertEqual(ids, [1, 2])


class Output(unittest.TestCase):
    def test_output_report_is_yielded(self):
        dev, kernel = fake_device({})
        ev = uhid._Event(type=uhid.UHID_OUTPUT)
        ev.u.output.size, ev.u.output.rtype = 3, uhid.RTYPE_OUTPUT
        ctypes.memmove(ev.u.output.data, b"\x02\x01\x00", 3)
        kernel.send(bytes(memoryview(ev).cast("B")))
        self.assertEqual(list(dev.poll()), [(uhid.RTYPE_OUTPUT, b"\x02\x01\x00")])


if __name__ == "__main__":
    unittest.main()
