# SPDX-License-Identifier: MIT
"""What `ns2ds5 config` can ask a running relay, and what the relay tells it.

The relay owns the pad (a USB pad allows one owner), so the tool never opens it;
it asks here instead. control.py carries the messages.

Requests: each cmd_* method below answers the command of that name.
Events:   "state"  what the pad does, about 30 times a second   (to who watches)
          "press"  a button went down, on any pad with identify (to who watches)
          "pads"   the list of pads changed                     (to everyone)
"""
import time

from . import config, control, hidraw, sdl
from .control import Refused
from .source import eligible
from .state import BUTTONS

STATE_EVERY = 1 / 30


class Remote:
    def __init__(self, bridge, path):
        self.bridge, self.path = bridge, path
        self.server = None
        self.others = {}            # pads opened only to identify them: id -> SDL handle
        self.state_sent = 0.0

    @property
    def clients(self):
        return self.server.clients if self.server else []

    def listen(self):
        if not self.path:
            return
        try:
            self.server = control.Server(self.path, self._handle)
        except (RuntimeError, OSError) as e:
            # Relaying matters more than being configurable.
            self.bridge.log(f"control socket unavailable ({e}); "
                            "`ns2ds5 config` cannot reach this relay")

    def close(self):
        self._close_others()
        if self.server:
            self.server.close()

    def poll(self):
        if not self.server:
            return
        self.server.poll()
        if not self._identifying():
            self._close_others()
        now = time.monotonic()
        if now - self.state_sent >= STATE_EVERY and any(c.watch for c in self.clients):
            self.state_sent = now
            self.server.broadcast(self._state(), want=lambda c: c.watch)

    # -- requests -------------------------------------------------------------

    def _handle(self, client, req):
        command = getattr(self, f"cmd_{req['cmd']}", None)
        if not command:
            raise Refused(f"unknown command {req['cmd']!r}")
        return command(client, req)

    def cmd_status(self, client, req):
        return self._status()

    def cmd_pads(self, client, req):
        return {"pads": self._pads()}

    def cmd_select(self, client, req):
        """Relay another pad."""
        pad = next((p for p in self._pads() if p["id"] == req["id"]), None)
        if not pad:
            raise Refused("no such pad")
        if pad["self"]:
            raise Refused("that is ns2ds5's own virtual pad")
        if not pad["active"]:
            self._close_other(pad["id"])
            switched = self.bridge.switch_pad(pad["id"])
            self._open_others()              # the previous pad is one of them now
            if not switched:
                raise Refused(f"cannot open {pad['name']}; another program may hold it")
        return self._status()

    def cmd_watch(self, client, req):
        """Send this client events from now on."""
        client.watch = bool(req.get("on", True))
        client.identify = bool(req.get("identify", False))
        self._open_others()

    def cmd_apply(self, client, req):
        """Use a profile without saving it."""
        if not self.bridge.src.pad:
            raise Refused("no pad")
        return self._use(config.Profile.from_dict(req["profile"], warn=self.bridge.log))

    def cmd_reload(self, client, req):
        """Read the settings file again."""
        b = self.bridge
        b.cfg = config.load(b.cfg.path, warn=b.log)
        b.log("config reloaded")
        if not b.src.pad:
            return {**self._status(), "recreated": False}
        return self._use(b.cfg.profile(*b.src.info[:2]))

    def _use(self, profile):
        recreated = self.bridge.use_profile(profile)
        return {**self._status(), "recreated": recreated}

    def _status(self):
        b = self.bridge
        source = None
        if b.src.pad:
            vid, pid, name, _ = b.src.info
            source = {"id": b.src.id, "vid": vid, "pid": pid, "name": name,
                      "key": config.pad_key(vid, pid), **b.src.caps}
        return {
            "source": source,
            "hidraw": hidraw.node(hidraw.find(f"HID_UNIQ={b.dev.uniq}")) if b.dev else None,
            "profile": b.profile.to_dict(),
            "forced_edge": b.force_edge,
            "device": b.cfg.device,
            "config": b.cfg.path,
        }

    def _pads(self):
        """Every gamepad SDL sees, our own virtual one included."""
        own = self._own_nodes()
        pads = []
        for jid, vid, pid, name in sdl.gamepads():
            ours = sdl.gamepad_path(jid) in own
            pads.append({"id": jid, "vid": vid, "pid": pid, "name": name, "self": ours,
                         "active": jid == self.bridge.src.id,
                         "eligible": eligible(vid, pid) and not ours})
        return pads

    # -- events ---------------------------------------------------------------

    def _state(self):
        s = self.bridge.state
        return {
            "ev": "state",
            "buttons": sorted(s.buttons, key=BUTTONS.index),
            "axes": [round(v, 3) for v in (s.lx, s.ly, s.rx, s.ry, s.lt, s.rt)],
            "gyro": [round(v, 1) for v in s.gyro], "accel": [round(v, 3) for v in s.accel],
            "rumble": list(self.bridge.rumble),
        }

    def on_event(self, ev):
        """An SDL event, from any pad."""
        if not self.clients:
            return
        if ev.type == sdl.EV_GAMEPAD_BUTTON_DOWN and ev.button < len(BUTTONS):
            self.server.broadcast({"ev": "press", "id": ev.which, "button": BUTTONS[ev.button]},
                                  want=lambda c: c.identify or c.watch)
        elif ev.type == sdl.EV_GAMEPAD_ADDED:
            self._open_others()
            self.server.broadcast({"ev": "pads"})
        elif ev.type == sdl.EV_GAMEPAD_REMOVED:
            self._close_other(ev.which)
            self.server.broadcast({"ev": "pads"})

    # -- identify: hear the buttons of every pad, not only the relayed one ------

    def _identifying(self):
        return any(c.identify for c in self.clients)

    def _open_others(self):
        if not self._identifying():
            return
        own = self._own_nodes()
        for jid, *_ in sdl.gamepads():
            if jid != self.bridge.src.id and jid not in self.others and sdl.gamepad_path(jid) not in own:
                pad = sdl.lib.SDL_OpenGamepad(jid)
                if pad:
                    self.others[jid] = pad

    def _close_other(self, jid):
        if jid in self.others:
            sdl.lib.SDL_CloseGamepad(self.others.pop(jid))

    def _close_others(self):
        for jid in list(self.others):
            self._close_other(jid)

    def _own_nodes(self):
        """Input devices of our virtual pad, which SDL sees as one more gamepad."""
        dev = self.bridge.dev
        return hidraw.event_nodes(hidraw.find(f"HID_UNIQ={dev.uniq}")) if dev else []
