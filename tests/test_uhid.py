# SPDX-License-Identifier: MIT
"""uhid event handling against a socketpair standing in for /dev/uhid -- no
device is created, nothing appears on the system."""
import struct
import socket
import unittest

from ns2ds5 import uhid


def fake_device(features, gate=None):
    ours, kernel = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    dev = uhid.Device.__new__(uhid.Device)
    dev.unknown, dev.features, dev.before_first_feature = set(), features, gate
    dev.fd = ours.fileno()
    dev._sock = ours                       # keep it alive
    return dev, kernel


# Events are written out here by hand, from include/uapi/linux/uhid.h, so that a
# wrong layout in uhid.py cannot hide. The kernel always sends 4376 bytes.
def event(kind, fields):
    return (struct.pack("<I", kind) + fields).ljust(4376, b"\0")


def get_report(number, request=7):
    return event(9, struct.pack("<IBB", request, number, 0))


def reply(kernel):
    """(type, request, error, data) of a get-report reply."""
    raw = kernel.recv(5000)
    kind, request, error, size = struct.unpack_from("<IIHH", raw)
    return kind, request, error, raw[12:12 + size]


class GetReport(unittest.TestCase):
    def test_answers_with_payload(self):
        dev, kernel = fake_device({0x09: b"\x09abc"})
        kernel.send(get_report(0x09))
        self.assertEqual(list(dev.poll()), [])
        self.assertEqual(reply(kernel), (10, 7, 0, b"\x09abc"))

    def test_unknown_report_is_an_error_not_silence(self):
        dev, kernel = fake_device({})
        kernel.send(get_report(0x42))
        list(dev.poll())
        self.assertNotEqual(reply(kernel)[2], 0)
        self.assertEqual(dev.unknown, {0x42})

    def test_gate_runs_once_and_before_the_first_reply(self):
        seen = []

        def gate():
            kernel.setblocking(False)
            try:
                kernel.recv(5000)
                seen.append("reply already sent")
            except BlockingIOError:
                seen.append("held")

        dev, kernel = fake_device({0x05: b"\x05x", 0x09: b"\x09y"}, gate=gate)
        kernel.send(get_report(0x05, 1))
        kernel.send(get_report(0x09, 2))
        list(dev.poll())
        self.assertEqual(seen, ["held"])
        self.assertEqual([reply(kernel)[1] for _ in range(2)], [1, 2])


class Output(unittest.TestCase):
    def test_output_report_is_yielded(self):
        dev, kernel = fake_device({})
        kernel.send(event(6, b"\x02\x01\x00".ljust(4096, b"\0") + struct.pack("<HB", 3, 1)))
        self.assertEqual(list(dev.poll()), [b"\x02\x01\x00"])

    def test_set_report_is_acknowledged(self):
        dev, kernel = fake_device({})
        kernel.send(event(13, struct.pack("<IBBH", 5, 0x08, 0, 2) + b"\x08\x01"))
        self.assertEqual(list(dev.poll()), [])             # a feature, not an output report
        self.assertEqual(struct.unpack("<IIH", kernel.recv(5000)), (14, 5, 0))


class Input(unittest.TestCase):
    def test_layout(self):
        dev, kernel = fake_device({})
        dev.send_input(b"\x01abc")
        self.assertEqual(kernel.recv(5000), struct.pack("<IH", 12, 4) + b"\x01abc")


if __name__ == "__main__":
    unittest.main()
