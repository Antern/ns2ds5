# SPDX-License-Identifier: MIT
"""The relay loop: SDL source -> PadState -> virtual DualSense, and rumble back.

Event-driven: it sleeps in SDL_WaitEventTimeout and turns controller reports
(SDL's UPDATE_COMPLETE) into DualSense reports, at most about 250 a second
(pacer.py) except that button changes go out at once. The uhid side and the
control socket are drained between waits; their traffic is rare (probe-time
feature reads, rumble, the config tool).

The mapping comes from the pad's profile (config.py) and can change while
running: switching pads or editing the mapping keeps the virtual device, so a
game never loses its controller. Only switching DualSense <-> Edge re-creates
it, because that changes the device's identity.
"""
import glob
import os
import signal
import time

from . import __version__, config, control, dualsense, hidraw, sdl, source, uhid
from .pacer import Pacer
from .state import BUTTONS, PadState

WAIT_MS = 4          # also bounds how late a rumble change can be applied
REOPEN_EVERY = 1.0   # seconds between attempts while no pad is usable
UNPLUG_GRACE = 3.0   # --exit-on-disconnect: how long a vanished pad may take to return
FIND_TIMEOUT = 15.0  # --exit-on-disconnect: give up if no pad can be opened at all
NO_PAD_TIMEOUT = 5.0  # --exit-on-disconnect: leave sooner if SDL sees no gamepad at all
STATE_EVERY = 1 / 30  # control socket: state stream rate


class Bridge:
    def __init__(self, *, edge=False, want=None, log=print, ready=None, exit_on_disconnect=False,
                 config_path=config.CONFIG_PATH, control_path=control.DEFAULT_PATH):
        # --edge on the command line wins over the profile.
        self.force_edge = edge
        # Service mode: udev starts us when a pad is plugged in, so we leave
        # when it is unplugged -- and fail loudly if it cannot be opened.
        self.exit_on_disconnect = exit_on_disconnect
        self.exit_code = 0
        self.log = log
        self.ready = ready            # called once with the source info
        self.running = True
        self.cfg = config.load(config_path, warn=log)
        self.src = source.Source(want=want or self.cfg.want(), log=log)
        self.profile = self._effective(config.Profile())
        self.packer = dualsense.Packer(profile=self.profile)
        self.pacer = Pacer()
        self.dev = None
        self.uniq = None
        self.rumble = (0, 0)
        self.control_path = control_path
        self.server = None
        self.extra = {}               # identify mode: other pads opened briefly, id -> handle
        self.last_state_push = 0.0
        self.seen_outputs = set()     # distinct output-report headers, for the log
        self.stats = {"reports": 0, "since": time.monotonic()}

    def stop(self, *_):
        self.running = False

    # -- profile ----------------------------------------------------------

    def _effective(self, profile):
        if self.force_edge and not profile.edge:
            profile = profile.copy()
            profile.target = "edge"
        return profile

    def _use_profile(self, profile):
        """Switch the mapping; re-create the virtual pad only if DualSense vs
        Edge changed. Returns True if it was re-created."""
        profile = self._effective(profile)
        recreate = self.dev is not None and profile.edge != self.profile.edge
        self.profile = profile
        self.packer.set_profile(profile)
        if recreate:
            self.log(f"target changes to {'Edge' if profile.edge else 'DualSense'}: re-creating")
            self._destroy_target()
            self._create_target()
        return recreate

    def _source_opened(self):
        vid, pid = self.src.info[:2]
        self._use_profile(self.cfg.profile(vid, pid))
        if not self.dev:
            self._create_target()

    # -- target -----------------------------------------------------------

    def _create_target(self):
        vid, pid, name, serial = self.src.info
        edge = self.profile.edge
        mac = dualsense.mac_for(f"{vid:04x}:{pid:04x}:{serial}:{int(edge)}")
        uniq = dualsense.mac_str(mac)

        def hold_until_hidraw_ready():
            took = hidraw.wait_ready(uniq, log=self.log)
            if took is not None:
                self.log(f"hidraw ready after {took * 1000:.0f} ms")

        self.dev = uhid.Device(
            name=dualsense.NAME_EDGE if edge else dualsense.NAME,
            vendor=dualsense.VENDOR,
            product=dualsense.PRODUCT_EDGE if edge else dualsense.PRODUCT,
            descriptor=dualsense.DESCRIPTOR,
            features=dualsense.features(mac),
            phys=f"ns2ds5/{vid:04x}:{pid:04x}",
            uniq=uniq,
            before_first_feature=hold_until_hidraw_ready,
        )
        self.uniq = uniq
        self.log(f"target: virtual DualSense{' Edge' if edge else ''} {uniq}")
        if self.ready:
            self.ready(self.src.info)
            self.ready = None

    def _destroy_target(self):
        if self.dev:
            self.dev.destroy()
        self.dev = self.uniq = None

    def _own_event_nodes(self):
        """/dev/input/event* of our virtual pad, so it is never offered as a source."""
        if not self.uniq:
            return set()
        nodes = set()
        for ue in glob.glob("/sys/bus/hid/devices/*/uevent"):
            if f"HID_UNIQ={self.uniq}\n" in open(ue).read():
                for ev in glob.glob(os.path.join(os.path.dirname(ue), "input", "input*", "event*")):
                    nodes.add(f"/dev/input/{os.path.basename(ev)}")
        return nodes

    def _send(self, state):
        if state is None:
            return
        self.dev.send_input(self.packer.pack(state))
        self.stats["reports"] += 1

    def _drain_uhid(self):
        known = len(self.dev.unknown)
        for rtype, data in self.dev.poll():
            if rtype != uhid.RTYPE_OUTPUT:
                continue
            self._note_output(data)
            level = dualsense.rumble_from_output(data)
            if level is not None and level != self.rumble:
                self.rumble = level
                self.src.rumble(*level)
                self.log(f"rumble strong={level[0]} weak={level[1]}")
        if len(self.dev.unknown) != known:
            self.log("asked for feature reports we do not have: "
                     + " ".join(f"0x{n:02x}" for n in sorted(self.dev.unknown)))

    def _note_output(self, data):
        """Log each new kind of output report once (id, length, validity
        flags), so a game whose rumble does nothing shows what it sends."""
        key = (data[0], len(data)) + (tuple(data[1:3]) + (data[39],) if len(data) > 39 else ())
        if key not in self.seen_outputs and len(self.seen_outputs) < 32:
            self.seen_outputs.add(key)
            self.log(f"output report: {data[:48].hex(' ')}")

    def _report_rate(self):
        now = time.monotonic()
        dt = now - self.stats["since"]
        if dt >= 30:
            self.log(f"{self.stats['reports'] / dt:.0f} reports/s")
            self.stats.update(reports=0, since=now)

    # -- control socket -----------------------------------------------------

    def _status(self):
        info = self.src.info
        return {
            "version": __version__,
            "source": None if not info else {
                "id": self.src.pad_id, "vid": info[0], "pid": info[1], "name": info[2],
                "key": config.pad_key(info[0], info[1]), **self.src.caps},
            "target": "edge" if self.profile.edge else "dualsense",
            "forced_edge": bool(self.force_edge),
            "hidraw": hidraw.node_for(self.uniq) if self.uniq else None,
            "profile": self.profile.to_dict(),
            "device": self.cfg.device,
            "config": self.cfg.path,
        }

    def _pads(self):
        own = self._own_event_nodes()
        pads = source.list_pads(self.src.pad_id, self.src.want)
        for p in pads:
            p["self"] = p["path"] in own
            if p["self"]:
                p["eligible"] = False
        return pads

    def _handle(self, client, req):
        cmd = req["cmd"]
        if cmd == "status":
            return self._status()
        if cmd == "pads":
            return {"pads": self._pads()}
        if cmd == "select":
            pad = next((p for p in self._pads() if p["id"] == req["id"]), None)
            if not pad:
                return {"ok": False, "error": "no such pad"}
            if pad["self"]:
                return {"ok": False, "error": "that is ns2ds5's own virtual pad"}
            if pad["active"]:
                return self._status()
            old = self.src.pad_id
            self._close_extra(pad["id"])
            self.src.close()
            if not self.src.try_open(only_id=pad["id"]):
                self.log(f"select: cannot open {pad['name']}, going back")
                self.src.try_open(only_id=old)
                if self.src.pad:
                    self._source_opened()
                return {"ok": False, "error": f"cannot open {pad['name']}: {sdl.error()}"}
            self.src.want = (pad["vid"], pad["pid"])
            self._source_opened()
            if self.dev:
                self._send(self.src.state)
            return self._status()
        if cmd == "watch":
            client.watch = bool(req.get("on", True))
            client.identify = bool(req.get("identify", False))
            self._sync_extra()
            return {}
        if cmd == "apply":
            if not self.src.info:
                return {"ok": False, "error": "no pad"}
            recreated = self._use_profile(config.Profile.from_dict(req["profile"], warn=self.log))
            return dict(self._status(), recreated=recreated)
        if cmd == "reload":
            self.cfg = config.load(self.cfg.path, warn=self.log)
            recreated = False
            if self.src.info:
                recreated = self._use_profile(self.cfg.profile(*self.src.info[:2]))
            self.log("config reloaded")
            return dict(self._status(), recreated=recreated)
        if cmd == "rumble":
            if not self.src.pad:
                return {"ok": False, "error": "no pad"}
            self.src.rumble(int(req.get("strong", 0)), int(req.get("weak", 0)))
            return {}
        return {"ok": False, "error": f"unknown command {cmd!r}"}

    def _sync_extra(self):
        """Identify mode: while a client asks, open every other pad so its
        button presses can be reported; close them when nobody asks."""
        wanted = any(c.identify for c in self.server.clients) if self.server else False
        if not wanted:
            self._close_extra()
            return
        own = self._own_event_nodes()
        for jid, vid, pid, name in sdl.gamepads():
            if jid == self.src.pad_id or jid in self.extra or sdl.gamepad_path(jid) in own:
                continue
            pad = sdl.lib.SDL_OpenGamepad(jid)
            if pad:
                self.extra[jid] = pad

    def _close_extra(self, only=None):
        for jid in [only] if only is not None else list(self.extra):
            pad = self.extra.pop(jid, None)
            if pad:
                sdl.lib.SDL_CloseGamepad(pad)

    def _control_event(self, ev):
        """Turn SDL events into control-socket events."""
        if not self.server or not self.server.clients:
            return
        t = ev.type
        if t == sdl.EV_GAMEPAD_BUTTON_DOWN:
            b = ev.button
            name = BUTTONS[b] if b < len(BUTTONS) else str(b)
            self.server.broadcast({"ev": "press", "id": ev.which, "button": name},
                                  want=lambda c: c.identify or c.watch)
        elif t in (sdl.EV_GAMEPAD_ADDED, sdl.EV_GAMEPAD_REMOVED):
            if t == sdl.EV_GAMEPAD_REMOVED:
                self._close_extra(ev.which)
            self.server.broadcast({"ev": "pads"})
            if t == sdl.EV_GAMEPAD_ADDED:
                self._sync_extra()

    def _push_state(self):
        if not self.server or not any(c.watch for c in self.server.clients):
            return
        now = time.monotonic()
        if now - self.last_state_push < STATE_EVERY:
            return
        self.last_state_push = now
        s = self.src.state
        self.server.broadcast({
            "ev": "state", "connected": bool(self.src.pad),
            "buttons": sorted(s.buttons, key=BUTTONS.index),
            "axes": [round(v, 3) for v in (s.lx, s.ly, s.rx, s.ry, s.lt, s.rt)],
            "gyro": [round(v, 1) for v in s.gyro], "accel": [round(v, 3) for v in s.accel],
            "rumble": list(self.rumble),
        }, want=lambda c: c.watch)

    # -- main loop ------------------------------------------------------------

    def run(self):
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, self.stop)
        source.init()
        if self.control_path:
            try:
                self.server = control.Server(self.control_path, self._handle, log=self.log)
            except (RuntimeError, OSError) as e:
                # Relaying matters more than being configurable.
                self.log(f"control socket unavailable ({e}); `ns2ds5 config` cannot reach this relay")
        ev = sdl.Event()
        next_try = 0.0
        started = time.monotonic()
        lost_at = None
        try:
            while self.running:
                attached = bool(self.server and self.server.clients)
                if self.exit_on_disconnect and not attached:
                    now = time.monotonic()
                    if self.src.pad:
                        lost_at = None
                    elif self.dev:
                        lost_at = lost_at or now
                        if now - lost_at >= UNPLUG_GRACE:
                            self.log("pad unplugged, exiting")
                            break
                    elif now - started >= NO_PAD_TIMEOUT:
                        visible = any(source.eligible(v, p, self.src.want)
                                      for _, v, p, _ in sdl.gamepads())
                        if not visible:
                            # udev starts us for any joystick-class device;
                            # this one is not a gamepad SDL knows.
                            self.log("no supported gamepad found, exiting (a pad that is plugged "
                                     "in but missing here is held by another program, e.g. Steam)")
                            break
                        if now - started >= FIND_TIMEOUT:
                            self.log("a pad is visible but cannot be opened -- another program "
                                     "holds it (Steam: see README, 'One owner per USB pad')")
                            self.exit_code = 3
                            break
                if not self.src.pad and time.monotonic() >= next_try:
                    next_try = time.monotonic() + REOPEN_EVERY
                    if self.src.try_open():
                        self._source_opened()
                got = sdl.lib.SDL_WaitEventTimeout(
                    ev.buf, self.pacer.wait_ms(time.monotonic(), WAIT_MS))
                while got:
                    was_open = bool(self.src.pad)
                    self._control_event(ev)
                    if self.src.handle(ev) and self.dev:
                        # A pad that left sends one neutral report, so nothing
                        # stays latched while it is gone; the virtual device
                        # itself stays, so the game keeps its controller.
                        if self.src.pad:
                            self._send(self.pacer.add(self.src.state, time.monotonic()))
                        else:
                            self.pacer.reset()
                            self._send(PadState())
                    if not was_open and self.src.pad:
                        self._source_opened()
                    got = sdl.lib.SDL_PollEvent(ev.buf)
                if self.dev:
                    self._send(self.pacer.due(time.monotonic()))
                    self._drain_uhid()
                    self._report_rate()
                if self.server:
                    self._push_state()
                    self.server.poll()
                    if not any(c.identify for c in self.server.clients) and self.extra:
                        self._close_extra()
        finally:
            self._close_extra()
            self.src.close()
            self._destroy_target()
            if self.server:
                self.server.close()
            sdl.lib.SDL_Quit()
            self.log("stopped")
        return self.exit_code
