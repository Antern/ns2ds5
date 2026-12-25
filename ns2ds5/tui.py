# SPDX-License-Identifier: MIT
"""`ns2ds5 config`: interactive setup in the terminal (curses, stdlib only).

It never opens a pad itself. It talks to the running relay over the control
socket (control.py) -- the relay owns the pad -- and reads the virtual
DualSense's hidraw node to show exactly what a game receives. If no relay is
running it starts one for as long as the tool is open.

Tabs: Devices (detect, identify, pick), Mapping (pad button -> DualSense
control, learn by pressing), Test (pad side vs game side, rumble), Settings
(DualSense/Edge, gyro, deadzone, trigger threshold, preferred pad).
"""
import curses
import os
import select
import struct
import subprocess
import sys
import textwrap
import time

from . import config, control, dualsense
from .config import MODE_HINTS, TARGET_LABELS, TARGETS, EDGE_ONLY, Profile
from .state import BUTTONS, INPUTS, TRIGGERS

TABS = ("Devices", "Mapping", "Test", "Settings")
FRAME = 0.05            # redraw / poll interval, seconds
FLASH = 0.6             # identify highlight duration, seconds
# Mapping: extra buttons first, they are what people come to set up; then what
# sits together on the pad, so triggers are seen without scrolling.
_FIRST = ("rpaddle1", "lpaddle1", "rpaddle2", "lpaddle2",
          "misc1", "misc2", "misc3", "misc4", "misc5", "misc6",
          "south", "east", "west", "north",
          "lshoulder", "rshoulder", "ltrigger", "rtrigger")
ROW_ORDER = _FIRST + tuple(b for b in INPUTS if b not in _FIRST)
TRIGGER_PULLED = 0.5    # counts as "pressed" on screen and while learning
SETTINGS = ("target", "gyro", "deadzone", "trigger_threshold", "device")

_FACE = {0x10: "square", 0x20: "cross", 0x40: "circle", 0x80: "triangle"}
_B9 = {0x01: "l1", 0x02: "r1", 0x04: "l2", 0x08: "r2", 0x10: "create", 0x20: "options",
       0x40: "l3", 0x80: "r3"}
_B10 = {0x01: "ps", 0x02: "touchpad", 0x04: "mute", 0x10: "fn1", 0x20: "fn2",
        0x40: "lpaddle", 0x80: "rpaddle"}
_HAT_DIRS = [("up",), ("up", "right"), ("right",), ("down", "right"), ("down",),
             ("down", "left"), ("left",), ("up", "left")]


def decode_output(r):
    """What a game reads from one DualSense input report: controls pressed,
    sticks -1..1, triggers 0..1, gyro deg/s, accel g."""
    on = [n for m, n in _FACE.items() if r[8] & m]
    if (r[8] & 0x0F) < 8:
        on += list(_HAT_DIRS[r[8] & 0x0F])
    on += [n for m, n in _B9.items() if r[9] & m]
    on += [n for m, n in _B10.items() if r[10] & m]
    gs, acs = dualsense.scales()
    return {
        "controls": on,
        "axes": [(r[i] - 127.5) / 127.5 for i in (1, 2, 3, 4)] + [r[5] / 255, r[6] / 255],
        "gyro": [struct.unpack_from("<h", r, 16 + 2 * i)[0] / gs[i] for i in range(3)],
        "accel": [struct.unpack_from("<h", r, 22 + 2 * i)[0] / acs[i] for i in range(3)],
    }


def rumble_report(strong, weak):
    """A DualSense output report as a game sends it (compatible-vibration mode)."""
    r = bytearray(48)
    r[0], r[1], r[3], r[4] = 0x02, 0x01 if (strong or weak) else 0x00, weak, strong
    return bytes(r)


class Model:
    """Everything the screen shows, and every action, without curses -- so it
    can be driven by tests. conn is a control.Connection (or a fake)."""

    def __init__(self, conn, relay_note=""):
        self.conn = conn
        self.tab = 0
        self.cursor = [0, 0, 0, 0]
        self.scroll = 0
        self.msg = relay_note
        self.status = {}
        self.pads = []
        self.profile = Profile()
        self.saved = Profile()
        self.device = "auto"
        self.saved_device = "auto"
        self.src = {"buttons": [], "axes": [0] * 6, "gyro": [0] * 3, "accel": [0, 1, 0],
                    "connected": False, "rumble": [0, 0]}
        self.out = None
        self.flash = {}            # pad id -> (time, button)
        self.learning = False
        self.picker = None         # {"button": b, "index": i} while choosing a target
        self.confirm = None        # (question, callback) while asking y/n
        self.quit = False
        self.rumbling = False      # we started a motor and have not stopped it
        self.refresh()

    # -- relay sync -----------------------------------------------------------

    def refresh(self):
        st = self.conn.request("status")
        self.status = st
        self.profile = Profile.from_dict(st["profile"])
        self.device = st["device"]
        self._load_saved()
        self.refresh_pads()
        self.watch()

    def _load_saved(self):
        cfg = config.load(self.status["config"])
        src = self.status.get("source")
        self.saved = cfg.profile(src["vid"], src["pid"]) if src else Profile()
        self.saved_device = cfg.device

    def refresh_pads(self):
        self.pads = self.conn.request("pads")["pads"]
        self.cursor[0] = min(self.cursor[0], max(0, len(self.pads) - 1))

    def watch(self):
        self.conn.request("watch", on=True, identify=self.tab == 0)

    @property
    def dirty(self):
        return self.profile_dirty or self.device != self.saved_device

    @property
    def profile_dirty(self):
        return self.profile.to_dict() != self.saved.to_dict()

    @property
    def source(self):
        return self.status.get("source")

    @property
    def rows(self):
        """The buttons this pad has, extras first. An older relay does not say
        which it has: then all of them."""
        have = (self.source or {}).get("buttons") or BUTTONS
        # An override stays visible even if the pad does not report the button.
        have = [b for b in INPUTS if b in have or b in TRIGGERS or b in self.profile.map]
        return [b for b in ROW_ORDER if b in have]

    def label(self, button):
        src = self.source or {}
        return config.button_label(button, src.get("vid"), src.get("pid"))

    @property
    def hint(self):
        """Something about this pad a newcomer cannot guess, or ''."""
        src = self.source
        if not src:
            return ""
        known = MODE_HINTS.get((src["vid"], src["pid"]))
        if known:
            return known
        if not src.get("gyro"):
            return "No gyro from this pad. Some pads have it only in another mode (see its manual)."
        if src.get("buttons") and not any(self.profile.target_for(b) == "create" for b in self.rows):
            return ("The PC sees no record button, so nothing is Create yet. "
                    "If a game needs it, set it in Mapping.")
        return ""

    def handle_event(self, ev):
        kind = ev["ev"]
        if kind == "state":
            self.src = ev
            pulled = [b for b in self.pressed if b in TRIGGERS]
            if self.learning and pulled:
                self._learned(pulled[0])
        elif kind == "press":
            self.flash[ev["id"]] = (time.monotonic(), ev["button"])
            src = self.source
            if self.learning and src and ev["id"] == src["id"]:
                self._learned(ev["button"])
        elif kind == "pads":
            self.refresh_pads()

    @property
    def pressed(self):
        """What is held on the pad now, a pulled trigger included."""
        axes = self.src.get("axes", [0] * 6)
        return list(self.src.get("buttons", [])) + [
            b for b, v in zip(TRIGGERS, axes[4:6]) if v > TRIGGER_PULLED]

    def _learned(self, button):
        self.learning = False
        if button in self.rows:
            self.tab = 1
            self.cursor[1] = self.rows.index(button)
            self.open_picker(button)

    def apply(self, profile):
        """Send a profile to the relay (live, not saved)."""
        reply = self.conn.request("apply", profile=profile.to_dict())
        if not reply.get("ok"):
            self.msg = f"relay refused: {reply.get('error')}"
            return
        self.status = reply
        self.profile = Profile.from_dict(reply["profile"])
        if reply.get("recreated"):
            self.msg = "virtual pad re-created as " + (
                "DualSense Edge" if self.profile.edge else "DualSense")

    def save(self):
        src = self.source
        cfg = config.load(self.status["config"])
        if src:
            cfg.pads[src["key"]] = self.profile.copy()
        cfg.device = self.device
        config.save(cfg)
        reply = self.conn.request("reload")
        if reply.get("ok"):
            self.status = reply
            self.profile = Profile.from_dict(reply["profile"])
        self._load_saved()
        self.msg = f"saved to {cfg.path}"

    # -- actions ----------------------------------------------------------------

    def set_tab(self, i):
        if i != self.tab:
            self.stop_rumble()
            self.tab = i
            self.learning = False
            self.picker = None
            self.watch()

    def select_pad(self):
        if not self.pads:
            return
        pad = self.pads[self.cursor[0]]
        if pad.get("self"):
            self.msg = "that is not a real pad: it is what games see"
            return
        if not pad["active"] and self.profile_dirty:
            self.confirm = (f"Unsaved changes for {self.source['name'][:24]}. Switch and lose them?",
                            lambda: self._select(pad))
            return
        self._select(pad)

    def _select(self, pad):
        reply = self.conn.request("select", id=pad["id"])
        if not reply.get("ok"):
            self.msg = reply.get("error", "cannot select")
            return
        self.status = reply
        self.profile = Profile.from_dict(reply["profile"])
        self._load_saved()
        self.refresh_pads()
        self.cursor[1] = self.scroll = 0
        self.msg = f"now using {pad['name']}"

    @property
    def choices(self):
        """What a button can become: Edge controls only on an Edge."""
        return [t for t in TARGETS if self.profile.edge or t not in EDGE_ONLY]

    def open_picker(self, button):
        cur = self.profile.target_for(button)
        self.picker = {"button": button, "index": self.choices.index(cur)}

    def pick(self):
        p = self.picker
        self.picker = None
        target = self.choices[p["index"]]
        prof = self.profile.copy()
        prof.set(p["button"], target)
        self.apply(prof)

    def reset_button(self, button):
        prof = self.profile.copy()
        prof.map.pop(button, None)
        self.apply(prof)

    def set_none(self, button):
        prof = self.profile.copy()
        prof.set(button, "none")
        self.apply(prof)

    def rumble(self, strong, weak):
        node = self.status.get("hidraw")
        if not node:
            self.msg = "no virtual pad to rumble"
            return
        try:
            fd = os.open(node, os.O_WRONLY)
            try:
                os.write(fd, rumble_report(strong, weak))
            finally:
                os.close(fd)
            self.rumbling = bool(strong or weak)
            self.msg = "rumble: " + ("stop" if not (strong or weak) else f"strong {strong} weak {weak}")
        except OSError as e:
            self.msg = f"rumble failed: {e}"

    def stop_rumble(self):
        """Nobody expects a motor to run on after leaving the page or the tool."""
        if self.rumbling:
            self.rumble(0, 0)
            self.rumbling = False      # also when the pad is gone: nothing to stop

    def change_setting(self, name, step):
        """step: +1/-1 for arrows, 0 for Enter."""
        prof = self.profile.copy()
        if name == "target":
            new = "dualsense" if prof.edge else "edge"
            if self.status.get("forced_edge") and new == "dualsense":
                self.msg = "the relay was started with --edge"
                return

            def go():
                prof.target = new
                self.apply(prof)
            self.confirm = ("Re-create the virtual pad as " +
                            ("DualSense Edge" if new == "edge" else "DualSense") +
                            "? Games see it replug.", go)
            return
        if name == "gyro":
            prof.gyro = not prof.gyro
        elif name == "deadzone":
            prof.deadzone = round(min(0.5, max(0.0, prof.deadzone + 0.01 * (step or 1))), 2)
        elif name == "trigger_threshold":
            prof.trigger_threshold = round(min(1.0, max(0.0, prof.trigger_threshold + 0.01 * (step or 1))), 2)
        elif name == "device":
            src = self.source
            self.device = "auto" if self.device != "auto" or not src else src["key"]
            self.msg = "preferred pad: " + self.device + " (saved with S)"
            return
        self.apply(prof)

    def key(self, k):
        """One key press. k: int (curses key code) or str."""
        self.msg = ""              # it was about the previous key
        if self.confirm:
            q, cb = self.confirm
            self.confirm = None
            if k in ("y", "Y"):
                cb()
            return
        if self.picker:
            p = self.picker
            if k in (curses.KEY_UP, "k"):
                p["index"] = (p["index"] - 1) % len(self.choices)
            elif k in (curses.KEY_DOWN, "j"):
                p["index"] = (p["index"] + 1) % len(self.choices)
            elif k in ("\n", curses.KEY_ENTER, " "):
                self.pick()
            elif k in ("\x1b", "q"):
                self.picker = None
            return
        if self.learning and k in ("\x1b", "l", "L"):
            self.learning = False
            return
        if k in ("1", "2", "3", "4"):
            self.set_tab(int(k) - 1)
        elif k in ("\t", curses.KEY_RIGHT) and self.tab != 3:
            self.set_tab((self.tab + 1) % 4)
        elif k == curses.KEY_BTAB or (k == curses.KEY_LEFT and self.tab != 3):
            self.set_tab((self.tab - 1) % 4)
        elif k in ("q", "Q"):
            if self.dirty:
                def leave():
                    self.quit = True
                self.confirm = ("Unsaved changes. Quit without saving?", leave)
            else:
                self.quit = True
        elif k in ("s", "S"):
            self.save()
        elif self.tab == 0:
            self._key_list(k, len(self.pads))
            if k in ("\n", curses.KEY_ENTER):
                self.select_pad()
            elif k in ("r", "R"):
                self.refresh_pads()
        elif self.tab == 1:
            self._key_list(k, len(self.rows))
            b = self.rows[min(self.cursor[1], len(self.rows) - 1)]
            if k in ("\n", curses.KEY_ENTER):
                self.open_picker(b)
            elif k in ("l", "L"):
                if not self.source:
                    self.msg = "no pad connected"
                else:
                    self.learning = True
            elif k in ("d", "D", curses.KEY_DC, curses.KEY_BACKSPACE, "\x7f"):
                self.reset_button(b)
            elif k in ("x", "X"):
                self.set_none(b)
        elif self.tab == 2:
            if k in ("h", "H"):
                self.rumble(255, 0)
            elif k in ("w", "W"):
                self.rumble(0, 255)
            elif k in ("b", "B"):
                self.rumble(255, 255)
            elif k in ("0", " "):
                self.rumble(0, 0)
        elif self.tab == 3:
            self._key_list(k, len(SETTINGS))
            name = SETTINGS[self.cursor[3]]
            if k in ("\n", curses.KEY_ENTER):
                self.change_setting(name, 0)
            elif k == curses.KEY_RIGHT:
                if name in ("deadzone", "trigger_threshold"):
                    self.change_setting(name, +1)
            elif k == curses.KEY_LEFT:
                if name in ("deadzone", "trigger_threshold"):
                    self.change_setting(name, -1)

    def _key_list(self, k, n):
        if n == 0:
            return
        if k in (curses.KEY_UP, "k"):
            self.cursor[self.tab] = (self.cursor[self.tab] - 1) % n
        elif k in (curses.KEY_DOWN, "j"):
            self.cursor[self.tab] = (self.cursor[self.tab] + 1) % n
        elif k == curses.KEY_PPAGE:
            self.cursor[self.tab] = max(0, self.cursor[self.tab] - 10)
        elif k == curses.KEY_NPAGE:
            self.cursor[self.tab] = min(n - 1, self.cursor[self.tab] + 10)


# -- drawing -------------------------------------------------------------------

class Screen:
    def __init__(self, win):
        self.win = win
        self.color = curses.has_colors()
        if self.color:
            curses.use_default_colors()
            curses.init_pair(1, curses.COLOR_CYAN, -1)     # headings
            curses.init_pair(2, curses.COLOR_GREEN, -1)    # active / pressed
            curses.init_pair(3, curses.COLOR_YELLOW, -1)   # changed / warnings
            curses.init_pair(4, curses.COLOR_BLACK, curses.COLOR_CYAN)  # selection

    def attr(self, n, extra=0):
        return (curses.color_pair(n) if self.color else 0) | extra

    def put(self, y, x, text, attr=0):
        h, w = self.win.getmaxyx()
        if y < 0 or y >= h or x >= w:
            return
        text = str(text)[: max(0, w - x - (1 if y == h - 1 else 0))]
        try:
            self.win.addstr(y, x, text, attr)
        except curses.error:
            pass

    def draw(self, m):
        win = self.win
        win.erase()
        h, w = win.getmaxyx()
        if h < 20 or w < 72:
            self.put(0, 0, f"ns2ds5 config needs at least 72x20 (now {w}x{h})")
            win.refresh()
            return
        x = 0
        self.put(0, x, " ns2ds5 ", curses.A_BOLD)
        x += 8
        for i, name in enumerate(TABS):
            label = f" {i + 1} {name} "
            self.put(0, x, label, self.attr(4) if i == m.tab else curses.A_DIM)
            x += len(label) + 1
        src = m.source
        tail = " *unsaved*" if m.dirty else ""
        right = (src["name"] if src else "no pad")[: max(0, w - x - 2 - len(tail))] + tail
        self.put(0, max(x + 1, w - len(right) - 1), right, self.attr(3) if m.dirty else 0)
        self.put(1, 0, "─" * w, curses.A_DIM)
        body = (self.devices, self.mapping, self.test, self.settings)[m.tab]
        body(m, 2, h - 4, w)
        self.put(h - 2, 0, "─" * w, curses.A_DIM)
        # Messages sit on the rule, so the keys below are always readable.
        note = self.note(m)
        if note:
            self.put(h - 2, 2, f" {note} "[: w - 4], self.attr(3, curses.A_BOLD))
        self.put(h - 1, 0, self.footer(m), self.attr(3) if (m.confirm or m.learning) else 0)
        if m.picker:
            self.picker(m, h, w)
        win.refresh()

    @staticmethod
    def note(m):
        if m.confirm:
            return m.confirm[0]
        if m.learning:
            return "Press the button you want to change, on the pad"
        return m.msg

    @staticmethod
    def footer(m):
        """Never wider than 71 columns: the window may be 72."""
        if m.confirm:
            return "Y: yes   any other key: no"
        if m.learning:
            return "Esc: cancel"
        return {
            0: "↑↓ move  Enter: use this pad  R: rescan  1-4: tabs  S: save  Q: quit",
            1: "Enter: change  L: press to find  D: default  X: off  S: save  Q: quit",
            2: "Rumble: H heavy  W light  B both  Space stop  1-4: tabs S: save Q: quit",
            3: "↑↓ move  Enter: change  ←→: adjust  1-4: tabs  S: save  Q: quit",
        }[m.tab]

    # -- tabs --

    def devices(self, m, top, height, w):
        self.put(top, 1, "Your gamepads. Press any button on a pad to light up its row.",
                 curses.A_DIM)
        self.put(top + 2, 1, f"   {'Name':38} {'ID':10} Status", self.attr(1))
        now = time.monotonic()
        for i, p in enumerate(m.pads):
            y = top + 3 + i
            if y >= top + height:
                break
            fl = m.flash.get(p["id"])
            lit = fl and now - fl[0] < FLASH
            mark = "●" if p["active"] else ("·" if p.get("self") else " ")
            name = "What games see (made by ns2ds5)" if p.get("self") else p["name"]
            note = ("in use" if p["active"] else "not a real pad" if p.get("self") else
                    "Enter: use it" if p["eligible"] else "needs no ns2ds5")
            text = f" {mark} {name[:38]:38} {p['vid']:04x}:{p['pid']:04x}  {note}"
            attr = self.attr(4) if i == m.cursor[0] else (self.attr(2, curses.A_BOLD) if lit else 0)
            self.put(y, 0, text.ljust(w - 1), attr)
            if lit:
                self.put(y, w - 14, f" [{fl[1][:10]}] ", self.attr(2, curses.A_BOLD))
        if not m.pads:
            self.put(top + 3, 3, "no gamepad found -- is it switched on? (or another program holds it)")
        src = m.source
        y = top + height - 3
        if m.hint:
            self.put(y - 3, 1, "Tip:", self.attr(3, curses.A_BOLD))
            for i, line in enumerate(textwrap.wrap(m.hint, w - 8)[:2]):
                self.put(y - 3 + i, 6, line, self.attr(3))
        if src:
            caps = ", ".join(k for k in ("gyro", "accel", "rumble") if src.get(k)) or "none"
            self.put(y, 1, f"In use: {src['name'][:40]} -- {caps}", self.attr(2))
        self.put(y + 1, 1, f"Games see: {'DualSense Edge' if m.profile.edge else 'DualSense'}"
                           f"    preferred pad: {m.device}",
                 curses.A_DIM)

    def mapping(self, m, top, height, w):
        self.put(top, 1, f"   {'Button on the pad':24}    {'What games get':22}", self.attr(1))
        pressed = set(m.pressed)
        rows = height - 2
        buttons = m.rows
        cur = min(m.cursor[1], len(buttons) - 1)
        if cur < m.scroll:
            m.scroll = cur
        elif cur >= m.scroll + rows:
            m.scroll = cur - rows + 1
        for i in range(m.scroll, min(len(buttons), m.scroll + rows)):
            b = buttons[i]
            y = top + 1 + i - m.scroll
            t = m.profile.map.get(b, m.profile.default_for(b))
            dead = t in EDGE_ONLY and not m.profile.edge
            changed = b in m.profile.map
            live = "●" if b in pressed else " "
            text = (f" {live} {m.label(b)[:24]:24} →  "
                    f"{TARGET_LABELS[t]:22}{' *' if changed else '  '}"
                    f"{'  (Edge only: inactive)' if dead else ''}")
            if i == cur:
                attr = self.attr(4)
            elif b in pressed:
                attr = self.attr(2, curses.A_BOLD)
            elif dead:
                attr = curses.A_DIM
            elif changed:
                attr = self.attr(3)
            else:
                attr = 0
            self.put(y, 0, text.ljust(w - 1), attr)
        more = len(buttons) - m.scroll - rows
        self.put(top + height - 1, 1, "● pressed   * changed   Changes work at once; S keeps them." +
                 (f"  ↓ {more} more" if more > 0 else ""), curses.A_DIM)

    def _stick(self, y, x, sx, sy, label):
        # 7x3 box with a dot where the stick is.
        self.put(y, x, label)
        cx = int(round((max(-1, min(1, sx)) + 1) * 3))
        cy = int(round((max(-1, min(1, sy)) + 1) * 1))
        for row in range(3):
            line = "".join("o" if (col == cx and row == cy) else "·" for col in range(7))
            self.put(y + 1 + row, x, f"[{line}]")

    def _bar(self, y, x, label, v, width=12, lo=0.0, hi=1.0):
        frac = 0 if hi == lo else (max(lo, min(hi, v)) - lo) / (hi - lo)
        n = int(round(frac * width))
        self.put(y, x, f"{label:6}[{'█' * n}{' ' * (width - n)}] {v:7.2f}")

    def _side(self, m, top, x, title, names, axes, gyro, accel):
        self.put(top, x, title, self.attr(1, curses.A_BOLD))
        self._stick(top + 1, x, axes[0], axes[1], "Left")
        self._stick(top + 1, x + 12, axes[2], axes[3], "Right")
        self._bar(top + 6, x, "L2" if "DualSense" in title else "LT", axes[4])
        self._bar(top + 7, x, "R2" if "DualSense" in title else "RT", axes[5])
        self.put(top + 9, x, "gyro  " + " ".join(f"{v:7.1f}" for v in gyro) + " °/s")
        self.put(top + 10, x, "accel " + " ".join(f"{v:7.2f}" for v in accel) + " g")
        self.put(top + 12, x, "pressed:", curses.A_DIM)
        line, y = "", top + 13
        for n in names:
            if len(line) + len(n) + 2 > 34:
                self.put(y, x, line, self.attr(2, curses.A_BOLD))
                line, y = "", y + 1
            line += n + "  "
        self.put(y, x, line, self.attr(2, curses.A_BOLD))

    def test(self, m, top, height, w):
        s = m.src
        self._side(m, top, 1, "Pad (what the controller sends)",
                   [m.label(b).split(" (")[0] for b in m.pressed],
                   s.get("axes", [0] * 6), s.get("gyro", [0] * 3), s.get("accel", [0] * 3))
        if m.out:
            o = m.out
            self._side(m, top, w // 2, "DualSense (what a game reads)",
                       [TARGET_LABELS[c] for c in o["controls"]], o["axes"],
                       o["gyro"], o["accel"])
        else:
            self.put(top, w // 2, "DualSense (what a game reads)", self.attr(1, curses.A_BOLD))
            self.put(top + 2, w // 2, "no reports yet -- is the virtual pad up?", curses.A_DIM)
        rum = s.get("rumble", [0, 0])
        src = m.source
        note = "" if (src and src.get("rumble")) else "   (this pad reports no rumble)"
        self.put(top + height - 1, 1, f"Rumble now: strong {rum[0]:3} weak {rum[1]:3}{note}", curses.A_DIM)

    def settings(self, m, top, height, w):
        p = m.profile
        rows = [
            ("Virtual pad", "DualSense Edge (real back paddles)" if p.edge else "DualSense",
             "Enter: switch (re-creates the virtual pad)"),
            ("Gyro", "on" if p.gyro else "off (games see a still pad)", "Enter: toggle"),
            ("Stick deadzone", f"{p.deadzone:.2f}", "←→: 0..0.50, radial, rescaled to full range"),
            ("Trigger threshold", f"{p.trigger_threshold:.2f}",
             "←→: how far an analog trigger must go before L2/R2 count as pressed"),
            ("Preferred pad", m.device, "Enter: this pad / auto (first non-Sony gamepad)"),
        ]
        self.put(top, 1, "Settings for the pad in use; saved per controller model.", curses.A_DIM)
        for i, (name, value, hint) in enumerate(rows):
            y = top + 2 + i * 2
            attr = self.attr(4) if i == m.cursor[3] else 0
            self.put(y, 1, f" {name:18} {value:36}".ljust(w - 2), attr)
            self.put(y + 1, 4, hint, curses.A_DIM)

    def picker(self, m, h, w):
        p = m.picker
        choices = m.choices
        bw, bh = 34, min(len(choices) + 2, h - 4)
        y0, x0 = (h - bh) // 2, (w - bw) // 2
        self.put(y0, x0, "┌" + f" {m.label(p['button'])[:26]} → ".center(bw - 2, "─") + "┐")
        rows = bh - 2
        start = max(0, min(p["index"] - rows // 2, len(choices) - rows))
        for r in range(rows):
            i = start + r
            label = TARGET_LABELS[choices[i]]
            attr = self.attr(4) if i == p["index"] else 0
            self.put(y0 + 1 + r, x0, "│" + f" {label}".ljust(bw - 2)[: bw - 2], attr)
            self.put(y0 + 1 + r, x0 + bw - 1, "│")
        self.put(y0 + bh - 1, x0, "└" + " Enter pick · Esc cancel ".center(bw - 2, "─") + "┘")


# -- running -------------------------------------------------------------------

def _connect(path, start_relay, log):
    """A Connection to the relay, starting one if allowed. Returns (conn, child, note)."""
    try:
        return control.Connection(path), None, ""
    except (FileNotFoundError, ConnectionRefusedError):
        pass
    if not start_relay:
        raise SystemExit(f"no relay running at {path} (start one: ns2ds5 run)")
    exe = os.path.abspath(sys.argv[0])
    os.makedirs(control.RUNTIME_DIR, exist_ok=True)
    logf = open(os.path.join(control.RUNTIME_DIR, "config-relay.log"), "a")
    child = subprocess.Popen([sys.executable, "-I", exe, "run", "--control", path],
                             stdout=logf, stderr=logf, start_new_session=True)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if child.poll() is not None:
            raise SystemExit(f"relay failed to start, see {logf.name}")
        try:
            return control.Connection(path), child, "started a relay for this session (stops on quit)"
        except (FileNotFoundError, ConnectionRefusedError):
            time.sleep(0.1)
    child.terminate()
    raise SystemExit("relay did not come up in 5 s")


def _loop(win, model):
    curses.curs_set(0)
    win.nodelay(True)
    win.keypad(True)
    curses.set_escdelay(25)
    scr = Screen(win)
    hid_fd, hid_node = None, None
    try:
        while not model.quit:
            node = model.status.get("hidraw")
            if node != hid_node:
                if hid_fd is not None:
                    os.close(hid_fd)
                hid_fd, hid_node = None, node
                if node:
                    try:
                        hid_fd = os.open(node, os.O_RDONLY | os.O_NONBLOCK)
                    except OSError as e:
                        model.msg = f"cannot read {node}: {e}"
            fds = [model.conn, sys.stdin] + ([hid_fd] if hid_fd is not None else [])
            ready, _, _ = select.select(fds, [], [], FRAME)
            if hid_fd is not None and hid_fd in ready:
                last = None
                try:
                    while True:
                        r = os.read(hid_fd, 64)
                        if len(r) == 64 and r[0] == 0x01:
                            last = r
                except BlockingIOError:
                    pass
                except OSError:                      # node vanished (re-created)
                    os.close(hid_fd)
                    hid_fd = hid_node = None
                if last:
                    model.out = decode_output(last)
            for ev in model.conn.poll_events():
                model.handle_event(ev)
            while True:
                try:
                    k = win.get_wch()
                except curses.error:
                    break
                if k == curses.KEY_RESIZE:
                    continue
                model.key(k)
            scr.draw(model)
    finally:
        if hid_fd is not None:
            os.close(hid_fd)


def run(path=control.DEFAULT_PATH, start_relay=True):
    conn, child, note = _connect(path, start_relay, print)
    model = None
    try:
        model = Model(conn, relay_note=note)
        curses.wrapper(_loop, model)
    except ConnectionError:
        print("The relay stopped: the pad was probably switched off or unplugged.\n"
              "Turn it on and run `ns2ds5 config` again. Unsaved changes are lost.")
        return 1
    finally:
        if model:
            try:
                model.stop_rumble()
            except (OSError, ConnectionError):
                pass
        conn.close()
        if child:
            child.terminate()
            try:
                child.wait(5)
            except subprocess.TimeoutExpired:
                child.kill()
    return 0
