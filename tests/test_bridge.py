# SPDX-License-Identifier: MIT
"""The relay loop with SDL, the clock and the virtual device played by a script."""
import types
import unittest
from unittest import mock

from ns2ds5 import dualsense

# bridge.py and what it imports need SDL only to call it.
sdl = types.ModuleType("ns2ds5.sdl")
sdl.EV_GAMEPAD_BUTTON_DOWN, sdl.EV_GAMEPAD_ADDED, sdl.EV_GAMEPAD_REMOVED = 1, 2, 3
sdl.EV_GAMEPAD_UPDATE_COMPLETE = 4
sdl.lib = mock.MagicMock()
with mock.patch.dict("sys.modules", {"ns2ds5.sdl": sdl}), mock.patch("ns2ds5.sdl", sdl, create=True):
    from ns2ds5 import bridge, source


class Pad(source.Source):
    """A pad that opens while it is in the list of gamepads."""
    held = ()

    def open(self, only_id=None):
        for jid, vid, pid, name in sdl.gamepads():
            if only_id in (None, jid):
                self.pad = self.id = jid
                self.info = (vid, pid, name, "")
                return True
        return False

    def read(self, timestamp_ns):
        return bridge.PadState(buttons=set(self.held))

    def rumble(self, strong, weak):
        self.rumbled = (strong, weak)


class Device:
    uniq = "aa"

    def __init__(self, *_, edge=False, **__):
        self.edge, self.unknown, self.sent, self.outputs, self.destroyed = edge, set(), [], [], False

    def send_input(self, report):
        self.sent.append(dualsense.unpack(report)["controls"])

    def poll(self):
        while self.outputs:
            yield self.outputs.pop(0)

    def destroy(self):
        self.destroyed = True


class Relay(unittest.TestCase):
    def play(self, script, pads=((1, 0x2DC8, 0x6012, "Pad"),), **options):
        """Run the relay; script maps a time in ms to what happens then."""
        self.now, self.pads, self.devices, self.log = 0.0, list(pads), [], []
        script = dict(script)

        def events(timeout_ms):
            before, self.now = self.now, self.now + timeout_ms / 1000
            for ms in [ms for ms in script if before * 1000 <= ms < self.now * 1000]:
                yield from script.pop(ms)() or ()

        def create(*args, **kw):
            self.devices.append(Device(*args, **kw))
            return self.devices[-1]

        sdl.events, sdl.gamepads = events, lambda: self.pads
        with mock.patch.object(bridge, "Source", Pad), mock.patch.object(bridge, "init"), \
                mock.patch.object(bridge.dualsense, "create", create), \
                mock.patch.object(bridge.signal, "signal"), \
                mock.patch.object(bridge.time, "monotonic", lambda: self.now):
            self.relay = bridge.Bridge(log=self.log.append, control_path=None, config_path="/nonexistent",
                                       exit_on_disconnect=True, **options)
            return self.relay.run()

    def event(self, kind, pad=1):
        return types.SimpleNamespace(type=kind, which=pad, button=0, timestamp_ns=0)

    def press(self, *buttons):
        def do():
            self.relay.src.held = buttons
            return [self.event(sdl.EV_GAMEPAD_UPDATE_COMPLETE)]
        return do

    def unplug(self):
        self.pads.clear()
        return [self.event(sdl.EV_GAMEPAD_REMOVED)]

    def test_press_then_unplug_releases_and_leaves(self):
        self.assertEqual(self.play({100: self.press("south"), 200: self.unplug}), 0)
        self.assertEqual(self.devices[0].sent, [["cross"], []])
        self.assertAlmostEqual(self.now, 0.2 + bridge.UNPLUG_GRACE, delta=0.05)
        self.assertTrue(self.devices[0].destroyed)

    def test_a_pad_that_returns_keeps_the_virtual_one(self):
        def plug():
            self.pads.append((5, 0x2DC8, 0x6012, "Pad"))
            return [self.event(sdl.EV_GAMEPAD_ADDED, 5)]
        self.play({100: self.unplug, 1000: plug, 9000: self.relay_stop})
        self.assertGreater(self.now, 8.9)
        self.assertEqual(len(self.devices), 1)

    def relay_stop(self):
        self.relay.stop()

    def test_rumble_reaches_the_pad(self):
        def game():
            self.devices[0].outputs.append(dualsense.rumble_report(200, 10))
        self.play({100: game, 150: lambda: self.assertEqual(self.relay.src.rumbled, (200, 10)),
                   200: self.relay_stop})
        self.assertIn("rumble strong=200 weak=10", self.log)
        self.assertEqual(self.relay.src.rumbled, (0, 0))       # off when we leave

    def test_only_edge_replaces_the_virtual_pad(self):
        profile = bridge.config.Profile

        def remap():
            self.assertFalse(self.relay.use_profile(profile(map={"south": "circle"})))

        def edge():
            self.assertTrue(self.relay.use_profile(profile(target="edge")))
        self.play({100: remap, 200: edge, 300: self.relay_stop})
        self.assertEqual([d.edge for d in self.devices], [False, True])
        self.assertTrue(self.devices[0].destroyed)

    def test_a_failed_replacement_keeps_the_old_one(self):
        def edge():
            with mock.patch.object(bridge.dualsense, "create", side_effect=OSError):
                with self.assertRaises(OSError):
                    self.relay.use_profile(bridge.config.Profile(target="edge"))
        self.play({100: edge, 200: self.press("south"), 300: self.relay_stop})
        self.assertEqual(self.devices[0].sent, [["cross"]])

    def test_leaves_when_there_is_no_pad(self):
        self.assertEqual(self.play({}, pads=()), 0)
        self.assertAlmostEqual(self.now, bridge.NO_PAD_TIMEOUT, delta=0.05)

    def test_fails_when_the_pad_cannot_be_opened(self):
        with mock.patch.object(Pad, "open", lambda self, only_id=None: False):
            self.assertEqual(self.play({}), 3)
        self.assertAlmostEqual(self.now, bridge.FIND_TIMEOUT, delta=0.05)


if __name__ == "__main__":
    unittest.main()
