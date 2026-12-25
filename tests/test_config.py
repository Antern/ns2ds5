# SPDX-License-Identifier: MIT
"""Profiles, remapping, the control socket and the config tool's model.
No hardware, no root: python3 -m unittest discover -s tests -t ."""
import os
import tempfile
import threading
import unittest

from ns2ds5 import config, control, tool, tui
from ns2ds5 import dualsense as ds
from ns2ds5.config import Profile
from ns2ds5.state import PadState


class Profiles(unittest.TestCase):
    def test_defaults_are_positional(self):
        p = Profile()
        self.assertEqual(p.target_for("south"), "cross")
        self.assertEqual(p.target_for("west"), "square")
        self.assertEqual(p.target_for("lpaddle1"), "none")
        self.assertEqual(Profile(target="edge").target_for("lpaddle1"), "lpaddle")

    def test_minus_is_touchpad_and_record_is_create_on_every_pad(self):
        for pad in ((0x057E, 0x2069), (0x2DC8, 0x6012), (0x045E, 0x0B12)):
            p = config.Config().profile(*pad)
            self.assertEqual(p.target_for("back"), "touchpad")
            self.assertEqual(p.target_for("misc1"), "create")

    def test_ultimate2_has_create_on_l4(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = config.Config(path=os.path.join(d, "c.toml"))
            p = cfg.profile(0x2DC8, 0x6012)
            self.assertEqual(p.target_for("lpaddle1"), "create")
            r = ds.Packer(profile=Profile.from_dict(p.to_dict())).pack(PadState(buttons={"lpaddle1"}))
            self.assertTrue(r[9] & ds.CREATE)
            p.set("lpaddle1", "none")                   # can be turned off, and stays off
            cfg.pads["2dc8:6012"] = p
            config.save(cfg)
            self.assertEqual(config.load(cfg.path).profile(0x2DC8, 0x6012).target_for("lpaddle1"), "none")
        self.assertEqual(config.Config().profile(0x057E, 0x2069).target_for("lpaddle1"), "none")

    def test_edge_only_controls_do_nothing_on_dualsense(self):
        p = Profile(map={"south": "lpaddle"})
        self.assertEqual(p.target_for("south"), "none")
        p.target = "edge"
        self.assertEqual(p.target_for("south"), "lpaddle")

    def test_setting_the_default_removes_the_override(self):
        p = Profile()
        p.set("lpaddle1", "l3")
        self.assertEqual(p.map, {"lpaddle1": "l3"})
        p.set("lpaddle1", "none")
        self.assertEqual(p.map, {})

    def test_bad_entries_are_dropped_with_a_warning(self):
        warnings = []
        p = Profile.from_dict({"target": "xbox", "deadzone": 9, "map": {"nope": "cross", "south": "zz",
                                                                         "north": "l3"}},
                              warn=warnings.append)
        self.assertEqual(p.target, "dualsense")
        self.assertEqual(p.deadzone, 0.5)
        self.assertEqual(p.map, {"north": "l3"})
        self.assertEqual(len(warnings), 3)


class File(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "sub", "config.toml")
            cfg = config.Config(device="057e:2069", path=path)
            cfg.pads["057e:2069"] = Profile(target="edge", gyro=False, deadzone=0.05,
                                            trigger_threshold=0.1, map={"misc2": "ps", "lpaddle1": "l3"})
            config.save(cfg)
            back = config.load(path)
            self.assertEqual(back.device, "057e:2069")
            self.assertEqual(back.want(), (0x057E, 0x2069))
            self.assertEqual(back.pads["057e:2069"].to_dict(), cfg.pads["057e:2069"].to_dict())
            self.assertEqual(back.profile(1, 2).to_dict(), Profile().to_dict())

    def test_missing_and_broken_files_give_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(config.load(os.path.join(d, "none.toml")).device, "auto")
            bad = os.path.join(d, "bad.toml")
            with open(bad, "w") as f:
                f.write("device = [\n")
            warnings = []
            self.assertEqual(config.load(bad, warn=warnings.append).pads, {})
            self.assertTrue(warnings)

    def test_wrong_types_are_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c.toml")
            for text in ("pads = 3", '[pads."057e:2069"]\nmap = 3'):
                with open(path, "w") as f:
                    f.write(text)
                self.assertEqual(config.load(path).profile(0x057E, 0x2069).map, {})

    def test_hand_written_keys_are_normalised(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c.toml")
            with open(path, "w") as f:
                f.write('device = "057E:2069"\n[pads."57e:2069".map]\nsouth = "circle"\n')
            cfg = config.load(path)
            self.assertEqual(cfg.device, "057e:2069")
            self.assertEqual(cfg.profile(0x057E, 0x2069).target_for("south"), "circle")


class Remapping(unittest.TestCase):
    def test_remapped_button(self):
        p = ds.Packer(profile=Profile(map={"south": "circle", "lpaddle1": "l3"}))
        r = p.pack(PadState(buttons={"south", "lpaddle1"}))
        self.assertEqual(r[8] & 0xF0, ds.CIRCLE)
        self.assertTrue(r[9] & ds.L3)

    def test_two_buttons_one_control(self):
        p = ds.Packer(profile=Profile(map={"misc2": "cross"}))
        self.assertEqual(p.pack(PadState(buttons={"misc2"}))[8] & 0xF0, ds.CROSS)
        self.assertEqual(p.pack(PadState(buttons={"south", "misc2"}))[8] & 0xF0, ds.CROSS)

    def test_button_to_dpad_and_trigger(self):
        p = ds.Packer(profile=Profile(map={"lpaddle1": "up", "rpaddle1": "r2"}))
        r = p.pack(PadState(buttons={"lpaddle1", "rpaddle1"}))
        self.assertEqual(r[8] & 0x0F, 0)                 # hat up
        self.assertEqual(r[6], 255)
        self.assertTrue(r[9] & ds.R2)

    def test_triggers(self):
        def out(lt, rt, **m):
            r = ds.Packer(profile=Profile(map=m)).pack(PadState(lt=lt, rt=rt))
            return r[5], r[6], r[8] & 0xF0
        self.assertEqual(out(0.4, 1.0), (102, 255, 0))               # L2 and R2 by default
        self.assertEqual(out(0.4, 0, ltrigger="r2", rtrigger="l2"), (0, 102, 0))
        self.assertEqual(out(0.4, 0, ltrigger="cross"), (0, 0, 0))   # a button from half way
        self.assertEqual(out(0.6, 0, ltrigger="cross"), (0, 0, ds.CROSS))
        self.assertEqual(out(1.0, 0, ltrigger="none"), (0, 0, 0))

    def test_trigger_switch_in_short_click_mode(self):
        """Pads with trigger stops then jump from 0 to full in one report."""
        for threshold in (0.0, 0.9):
            p = ds.Packer(profile=Profile(trigger_threshold=threshold))
            got = [(r[5], bool(r[9] & ds.L2)) for r in (p.pack(PadState(lt=v)) for v in (0, 1.0, 0))]
            self.assertEqual(got, [(0, False), (255, True), (0, False)])
        p = ds.Packer(profile=Profile(map={"ltrigger": "cross"}))
        self.assertEqual([p.pack(PadState(lt=v))[8] & 0xF0 for v in (0, 1.0, 0)], [0, ds.CROSS, 0])

    def test_none_disables(self):
        p = ds.Packer(profile=Profile(map={"south": "none"}))
        self.assertEqual(p.pack(PadState(buttons={"south"}))[8] & 0xF0, 0)

    def test_deadzone(self):
        p = ds.Packer(profile=Profile(deadzone=0.2))
        self.assertEqual(p.pack(PadState(lx=0.1, ly=-0.1))[1:3], bytes([128, 128]))
        self.assertEqual(p.pack(PadState(lx=1.0))[1], 255)          # still full range

    def test_trigger_threshold(self):
        p = ds.Packer(profile=Profile(trigger_threshold=0.5))
        self.assertFalse(p.pack(PadState(lt=0.3))[9] & ds.L2)
        self.assertTrue(p.pack(PadState(lt=0.6))[9] & ds.L2)

    def test_gyro_off(self):
        p = ds.Packer(profile=Profile(gyro=False))
        self.assertEqual(p.pack(PadState(gyro=(100.0, 0, 0)))[16:22], bytes(6))

    def test_live_profile_change(self):
        p = ds.Packer()
        st = PadState(buttons={"south"})
        self.assertEqual(p.pack(st)[8] & 0xF0, ds.CROSS)
        p.set_profile(Profile(map={"south": "triangle"}))
        self.assertEqual(p.pack(st)[8] & 0xF0, ds.TRIANGLE)


class ControlSocket(unittest.TestCase):
    def test_request_reply_and_events(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c.sock")
            seen = []

            def handler(client, req):
                seen.append(req)
                if req["cmd"] == "watch":
                    client.watch = True
                    return {}
                if req["cmd"] == "fail":
                    raise ValueError("boom")
                return {"echo": req.get("x")}

            server = control.Server(path, handler)
            stop = threading.Event()

            def pump():
                while not stop.is_set():
                    server.poll()
                    stop.wait(0.005)
            t = threading.Thread(target=pump)
            t.start()
            try:
                conn = control.Connection(path)
                self.assertEqual(conn.request("hello", x=5)["echo"], 5)
                bad = conn.request("fail")
                self.assertFalse(bad["ok"])
                self.assertIn("boom", bad["error"])
                conn.request("watch")
                server.broadcast({"ev": "state", "n": 1}, want=lambda c: c.watch)
                for _ in range(100):
                    evs = conn.poll_events()
                    if evs:
                        break
                    stop.wait(0.01)
                self.assertEqual(evs, [{"ev": "state", "n": 1}])
                with self.assertRaises(RuntimeError):      # one relay per socket
                    control.Server(path, handler)
                conn.close()
            finally:
                stop.set()
                t.join()
                server.close()
            self.assertFalse(os.path.exists(path))

    def test_stale_socket_is_replaced(self):
        import socket
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c.sock")
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.bind(path)
            s.close()                                    # left behind, nobody listening
            control.Server(path, lambda c, r: {}).close()


class FakeRelay:
    """Stands in for control.Connection in the model tests."""

    def __init__(self, cfg_path):
        self.profile = Profile().to_dict()
        self.cfg_path = cfg_path
        self.requests = []

    def status(self):
        return {"ok": True, "source": {"id": 7, "vid": 0x057E, "pid": 0x2069, "name": "Pad",
                                       "key": "057e:2069", "rumble": True},
                "target": "edge" if self.profile["target"] == "edge" else "dualsense",
                "hidraw": None, "forced_edge": False, "profile": self.profile, "device": "auto", "config": self.cfg_path}

    def request(self, cmd, **kw):
        self.requests.append((cmd, kw))
        if cmd == "pads":
            return {"ok": True, "pads": [{"id": 7, "vid": 0x057E, "pid": 0x2069, "name": "Pad",
                                          "type": "Switch Pro", "path": "", "active": True,
                                          "eligible": True}]}
        if cmd == "apply":
            recreated = kw["profile"]["target"] != self.profile["target"]
            self.profile = kw["profile"]
            return dict(self.status(), recreated=recreated)
        if cmd == "reload":
            self.profile = config.load(self.cfg_path).profile(0x057E, 0x2069).to_dict()
        return self.status() if cmd in ("status", "reload", "select") else {"ok": True}

    def poll_events(self):
        return []


class ToolModel(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.dir.name, "config.toml")
        self.relay = FakeRelay(self.cfg_path)
        self.m = tool.Model(self.relay)

    def tearDown(self):
        self.dir.cleanup()

    def test_learn_then_pick_applies_live_and_saves(self):
        m = self.m
        m.set_tab(1)
        m.key("l")
        self.assertTrue(m.learning)
        m.handle_event({"ev": "press", "id": 7, "button": "lpaddle1"})
        self.assertEqual(m.picker["button"], "lpaddle1")
        m.picker["index"] = config.TARGETS.index("l3")
        m.key("enter")
        self.assertEqual(self.relay.profile["map"], {"lpaddle1": "l3"})
        self.assertTrue(m.dirty)
        m.key("s")
        self.assertFalse(m.dirty)
        self.assertEqual(config.load(self.cfg_path).pads["057e:2069"].map, {"lpaddle1": "l3"})

    def test_presses_from_other_pads_do_not_learn(self):
        m = self.m
        m.set_tab(1)
        m.key("l")
        m.handle_event({"ev": "press", "id": 99, "button": "south"})
        self.assertTrue(m.learning)
        self.assertIsNone(m.picker)

    def test_a_file_that_cannot_be_read_is_not_overwritten(self):
        for bad in (b"device = ", b"\xff\xfe"):
            with open(self.cfg_path, "wb") as f:
                f.write(bad)
            self.m.key("s")
            self.assertIn("not saved", self.m.msg)
            with open(self.cfg_path, "rb") as f:
                self.assertEqual(f.read(), bad)

    def test_saving_survives_a_relay_that_refuses(self):
        ask = self.relay.request
        self.relay.request = lambda cmd, **kw: (
            {"ok": False, "error": "no"} if cmd == "reload" else ask(cmd, **kw))
        self.m.key("s")
        self.assertIn("refused", self.m.msg)

    def test_forced_edge_is_not_a_change_and_is_not_saved(self):
        self.relay.profile["target"] = "edge"
        status = self.relay.status
        self.relay.status = lambda: {**status(), "forced_edge": True}
        m = tool.Model(self.relay)
        self.assertFalse(m.dirty)
        m.key("s")
        self.assertEqual(config.load(self.cfg_path).pads["057e:2069"].target, "dualsense")

    def test_edge_switch_asks_first(self):
        m = self.m
        m.set_tab(3)
        m.key("enter")                                     # first row: virtual pad type
        self.assertIsNotNone(m.confirm)
        m.key("n")
        self.assertEqual(self.relay.profile["target"], "dualsense")
        m.key("enter")
        m.key("y")
        self.assertEqual(self.relay.profile["target"], "edge")
        self.assertIn("re-created", m.msg)

    def test_quit_with_unsaved_changes_asks(self):
        m = self.m
        m.set_tab(1)
        m.cursor[1] = m.rows.index("south")
        m.key("x")                                      # south -> none
        m.key("q")
        self.assertFalse(m.quit)
        m.key("y")
        self.assertTrue(m.quit)

    def test_s_saves_on_every_tab(self):
        m = self.m
        m.set_tab(1)
        m.cursor[1] = m.rows.index("south")
        m.key("x")
        m.set_tab(2)
        self.assertTrue(m.dirty)
        m.key("s")
        self.assertFalse(m.dirty)
        self.assertIn("saved", m.msg)

    def test_rumble_stops_when_the_tab_is_left(self):
        m = self.m
        with tempfile.NamedTemporaryFile() as node:
            m.status["hidraw"] = node.name
            m.set_tab(2)
            m.key("b")
            self.assertTrue(m.rumbling)
            m.key("4")
            self.assertFalse(m.rumbling)
            self.assertEqual(node.read(), ds.rumble_report(0, 0))

    def test_learning_works_with_a_trigger(self):
        m = self.m
        m.set_tab(1)
        m.key("l")
        m.handle_event({"ev": "state", "buttons": [], "axes": [0, 0, 0, 0, 0.9, 0]})
        self.assertFalse(m.learning)
        self.assertEqual(m.picker["button"], "ltrigger")
        self.assertEqual(m.choices[m.picker["index"]], "l2")

    def test_switching_pads_asks_before_losing_changes(self):
        m = self.m
        m.set_tab(1)
        m.cursor[1] = m.rows.index("south")
        m.key("x")
        m.set_tab(0)
        m.pads = m.pads + [dict(m.pads[0], id=8, active=False)]
        m.cursor[0] = 1
        m.key("enter")
        self.assertIsNotNone(m.confirm)
        m.key("n")
        self.assertNotIn("select", [c for c, _ in self.relay.requests])
        m.key("enter")
        m.key("y")
        self.assertIn(("select", {"id": 8}), self.relay.requests)

    def test_every_input_has_a_row(self):
        from ns2ds5.state import INPUTS
        self.assertEqual(sorted(tool.ROW_ORDER), sorted(INPUTS))

    def test_edge_controls_are_offered_only_on_an_edge(self):
        m = self.m
        self.assertNotIn("fn1", m.choices)
        m.open_picker("lpaddle1")                       # nothing: the last choice
        m.key("enter")
        self.assertEqual(m.profile.target_for("lpaddle1"), "none")
        m.profile.target = "edge"
        self.assertIn("fn1", m.choices)

    def test_rows_are_the_pads_own_buttons_extras_first(self):
        m = self.m
        m.status["source"].update(vid=0x2DC8, pid=0x6012, gyro=True,
                                  buttons=["south", "rpaddle1", "rpaddle2"])
        self.assertIn("Create", m.hint)                 # no record button: say so
        m.profile.set("rpaddle1", "create")
        self.assertEqual(m.rows, ["rpaddle1", "rpaddle2", "south", "ltrigger", "rtrigger"])
        self.assertTrue(m.label("rpaddle2").startswith("PR"))
        self.assertTrue(m.label("rpaddle1").startswith("R4"))
        self.assertEqual(m.hint, "")
        m.status["source"].update(pid=0x310B, gyro=False)
        self.assertIn("hold B", m.hint)

    def test_the_keys_fit_the_smallest_window(self):
        for tab in range(4):
            self.m.tab = tab
            keys = tui.Screen.footer(self.m)
            self.assertLess(len(keys), 72)
            self.assertIn("S: save", keys)
            self.assertIn("Q: quit", keys)

    def test_decode_output_round_trip(self):
        p = ds.Packer(profile=Profile(map={"west": "triangle"}))
        out = ds.unpack(p.pack(PadState(buttons={"west", "up"}, lt=1.0)))
        self.assertIn("triangle", out["controls"])
        self.assertIn("up", out["controls"])
        self.assertIn("l2", out["controls"])
        self.assertAlmostEqual(out["axes"][4], 1.0)


if __name__ == "__main__":
    unittest.main()
