# SPDX-License-Identifier: MIT
"""Byte-level checks of the DualSense target. No hardware, no root:
python3 -m unittest discover -s tests"""
import struct
import unittest

from ns2ds5 import dualsense as ds
from ns2ds5.config import Profile
from ns2ds5.state import PadState


def s16(b, o):
    return struct.unpack_from("<h", b, o)[0]


class Calibration(unittest.TestCase):
    def test_biases_are_zero(self):
        for off in (0, 2, 4):
            self.assertEqual(s16(ds.CALIBRATION, off), 0)

    def test_pairs_are_symmetric(self):
        for off in range(6, 34, 4):
            if off in (18,):            # speed +/- pair is not a +/- range
                continue
            self.assertEqual(s16(ds.CALIBRATION, off), -s16(ds.CALIBRATION, off + 2), off)

    def test_scales_match_kernel_formula(self):
        # hid-playstation: deg/s = raw * speed_2x / (|plus| + |minus|)
        gyro, accel = (ds.GYRO_SCALE, ds.ACCEL_SCALE)
        for g in gyro:
            self.assertAlmostEqual(g, 16.4, delta=0.1)
        for a in accel:
            self.assertAlmostEqual(a, 8192, delta=40)

    def test_gyro_round_trip(self):
        gyro, _ = (ds.GYRO_SCALE, ds.ACCEL_SCALE)
        r = ds.Packer().pack(PadState(gyro=(100.0, -50.0, 3.0)))
        back = [s16(r, 16 + 2 * i) / gyro[i] for i in range(3)]
        for want, got in zip((100.0, -50.0, 3.0), back):
            self.assertAlmostEqual(want, got, delta=0.1)


class Features(unittest.TestCase):
    def test_sizes_include_report_id(self):
        f = ds.features(ds.mac_for("x"))
        self.assertEqual({k: len(v) for k, v in f.items() if k in (0x05, 0x09, 0x20)},
                         {0x05: 41, 0x09: 20, 0x20: 64})
        for rid, blob in f.items():
            self.assertEqual(blob[0], rid)

    def test_mac_is_ours_and_stable(self):
        mac = ds.mac_for("pad-a")
        self.assertEqual(mac, ds.mac_for("pad-a"))
        self.assertNotEqual(mac, ds.mac_for("pad-b"))
        self.assertEqual(mac[0] & 0x03, 0x02)            # locally administered, unicast
        self.assertEqual(ds.features(mac)[0x09][1:7], mac)


class InputReport(unittest.TestCase):
    def test_neutral(self):
        r = ds.Packer().pack(PadState())
        self.assertEqual(len(r), 64)
        self.assertEqual(r[0], 0x01)
        self.assertEqual(list(r[1:5]), [128] * 4)
        self.assertEqual(r[8], ds.HAT_NEUTRAL)
        self.assertEqual(r[33] & 0x80, 0x80)              # no touch

    def test_positional_faces(self):
        p = ds.Packer()
        for button, mask in (("south", ds.CROSS), ("east", ds.CIRCLE),
                             ("west", ds.SQUARE), ("north", ds.TRIANGLE)):
            self.assertEqual(p.pack(PadState(buttons={button}))[8] & 0xF0, mask, button)

    def test_dpad_hat(self):
        p = ds.Packer()
        self.assertEqual(p.pack(PadState(buttons={"up"}))[8] & 0x0F, 0)
        self.assertEqual(p.pack(PadState(buttons={"down", "left"}))[8] & 0x0F, 5)

    def test_triggers_set_buttons(self):
        r = ds.Packer().pack(PadState(lt=1.0))
        self.assertEqual(r[5], 255)
        self.assertTrue(r[9] & ds.L2)
        self.assertFalse(r[9] & ds.R2)

    def test_paddles_only_on_edge(self):
        st = PadState(buttons={"lpaddle1", "rpaddle1"})
        self.assertEqual(ds.Packer().pack(st)[10] & 0xF0, 0)
        self.assertEqual(ds.Packer(Profile(target="edge")).pack(st)[10] & 0xF0,
                         ds.EDGE_LPADDLE | ds.EDGE_RPADDLE)

    def test_timestamp_third_microseconds(self):
        r = ds.Packer().pack(PadState(timestamp_ns=1_000_000))   # 1 ms
        self.assertEqual(struct.unpack_from("<I", r, 28)[0], 3000)

    def test_sequence_advances(self):
        p = ds.Packer()
        self.assertEqual([p.pack(PadState())[7] for _ in range(3)], [0, 1, 2])


class Rumble(unittest.TestCase):
    def out(self, flag0=0, flag1=0, right=0, left=0, flag2=0):
        b = bytearray(48)
        b[0], b[1], b[2], b[3], b[4], b[39] = 0x02, flag0, flag1, right, left, flag2
        return bytes(b)

    def test_level(self):
        self.assertEqual(ds.rumble_from_output(self.out(flag0=1, left=200, right=50)), (200, 50))

    def test_compatible_vibration_flag(self):
        self.assertEqual(ds.rumble_from_output(self.out(flag2=4, left=9)), (9, 0))

    def test_steam_style_stop(self):
        self.assertEqual(ds.rumble_from_output(self.out()), (0, 0))

    def test_led_only_report_is_not_a_stop(self):
        self.assertIsNone(ds.rumble_from_output(self.out(flag1=0x04)))

    def test_other_reports_ignored(self):
        self.assertIsNone(ds.rumble_from_output(b"\x31" + bytes(77)))


if __name__ == "__main__":
    unittest.main()
