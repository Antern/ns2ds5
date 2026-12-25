# SPDX-License-Identifier: MIT
import math
import unittest

from ns2ds5.pacer import Pacer
from ns2ds5.state import PadState


def run(states, step):
    """Feed one state every `step` seconds, as the relay does. Returns what was
    sent, with its time."""
    p, out = Pacer(), []
    for i, s in enumerate(states):
        if got := p.add(s, i * step):
            out.append((i * step, got))
    return p, out


class PacerTest(unittest.TestCase):
    def test_a_fast_pad_is_slowed_to_a_dualsense(self):
        _, out = run([PadState() for _ in range(1000)], 0.001)
        self.assertAlmostEqual(len(out), 250, delta=2)

    def test_a_pad_at_the_right_pace_keeps_every_report(self):
        _, out = run([PadState() for _ in range(250)], 0.004)
        self.assertEqual(len(out), 250)

    def test_the_shortest_press_gets_through_at_once(self):
        states = [PadState(buttons={"south"} if i in (501, 503) else set()) for i in range(1000)]
        _, out = run(states, 0.001)
        presses = [round(t * 1000) for t, s in out if "south" in s.buttons]
        self.assertEqual(presses, [501, 503])
        self.assertIn(502, [round(t * 1000) for t, s in out])

    def test_a_turn_keeps_its_angle(self):
        speeds = [200 * math.sin(i / 40) ** 2 for i in range(1001)]
        _, out = run([PadState(gyro=(v, 0, -v)) for v in speeds], 0.001)
        real = sum(speeds) * 0.001
        sent = sum(s.gyro[0] * (t - before) for (before, _), (t, s) in zip(out, out[1:]))
        self.assertAlmostEqual(sent, real, delta=real * 0.01)

    def test_the_last_position_is_not_held_back(self):
        p, out = run([PadState(), PadState(lx=0.5), PadState(lx=0.0)], 0.001)
        self.assertEqual(len(out), 1)
        self.assertLessEqual(p.wait_ms(0.002, 4), 2)
        self.assertIsNone(p.due(0.003))
        self.assertEqual(p.due(0.004).lx, 0.0)
        self.assertIsNone(p.due(0.02))
        self.assertEqual(p.wait_ms(0.02, 4), 4)

    def test_later_changes_do_not_alter_a_waiting_state(self):
        p, s = Pacer(), PadState(buttons={"south"})
        p.add(s, 0.0)
        p.add(s, 0.001)
        s.buttons.clear()
        self.assertEqual(p.due(0.01).buttons, {"south"})

    def dpad(self, script, step=0.001, only_changes=False):
        """script: (ms, buttons) changes. Returns the (ms, d-pad) changes sent."""
        p, out, now, last = Pacer(), [], set(), None
        for ms in range(0, script[-1][0] + 200):
            new = dict(script).get(ms, now)
            changed, now = new != now or ms == 0, new
            t = ms * step
            got = p.add(PadState(buttons=set(now)), t) if changed or not only_changes else p.due(t)
            if got and got.buttons != last:
                last = got.buttons
                out.append((ms, "+".join(sorted(last))))
        return out[1:]

    def test_dpad_as_the_8bitdo_really_sends_it(self):
        for only_changes in (False, True):
            with self.subTest(only_changes=only_changes):
                short = self.dpad([(100, {"up"}), (102, set())], only_changes=only_changes)
                self.assertEqual([b for _, b in short], ["up", ""])
                self.assertEqual(short[0][0], 100)                  # at once
                self.assertGreaterEqual(short[1][0] - 100, 17)      # a frame at 60 fps
                bounce = [(100, {"up"}), (105, set()), (122, {"up"}), (265, set())]
                got = self.dpad(bounce, only_changes=only_changes)
                self.assertEqual([b for _, b in got], ["up", ""])
                self.assertEqual(got[1][0], 265)                    # no delay

    def test_dpad_quick_double_tap_stays_two(self):
        got = self.dpad([(100, {"up"}), (160, set()), (220, {"up"}), (280, set())])
        self.assertEqual(got, [(100, "up"), (160, ""), (220, "up"), (280, "")])

    def test_dpad_other_way_does_not_cancel_out(self):
        got = self.dpad([(100, {"left"}), (150, {"right"}), (200, set())])
        self.assertEqual([b for _, b in got], ["left", "right", ""])

    def test_dpad_held(self):
        for only_changes in (False, True):
            got = self.dpad([(100, {"up"}), (900, set())], only_changes=only_changes)
            self.assertEqual([b for _, b in got], ["up", ""])


if __name__ == "__main__":
    unittest.main()
