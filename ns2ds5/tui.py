# SPDX-License-Identifier: MIT
"""The screen of `ns2ds5 config` (curses, stdlib only). What it shows and does is
decided in tool.py; this file draws it and passes the keys on.

The relay owns the pad, so everything goes through it: the pad's side arrives
over the control socket, and what a game receives is read from the virtual
DualSense itself. If no relay is running, one is started for as long as the tool
is open.
"""
import curses
import os
import select
import subprocess
import sys
import textwrap
import time

from . import control, dualsense
from .config import EDGE_ONLY, TARGET_LABELS
from .tool import DEVICES, MAPPING, SETTING_ROWS, SETTINGS, TEST, Model, device_name

TABS = ("Devices", "Mapping", "Test", "Settings")
FRAME = 0.05            # redraw at least this often, seconds
FLASH = 0.6             # identify highlight duration, seconds


# Keys with more than one spelling. Letters work in both cases.
KEYS = {
    curses.KEY_UP: "up", "k": "up", curses.KEY_DOWN: "down", "j": "down",
    curses.KEY_LEFT: "left", curses.KEY_RIGHT: "right",
    curses.KEY_PPAGE: "page up", curses.KEY_NPAGE: "page down",
    curses.KEY_BTAB: "back tab", "\n": "enter", curses.KEY_ENTER: "enter", "\x1b": "esc",
    curses.KEY_DC: "d", curses.KEY_BACKSPACE: "d", "\x7f": "d",
}


class Screen:
    def __init__(self, win):
        self.win = win
        self.scroll = 0             # first visible row of the mapping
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
        self.put(0, 0, " ns2ds5 ", curses.A_BOLD)
        x = 8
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
            DEVICES: "↑↓ move  Enter: use this pad  R: rescan  1-4: tabs  S: save  Q: quit",
            MAPPING: "Enter: change  L: press to find  D: default  X: off  S: save  Q: quit",
            TEST: "Rumble: H heavy  W light  B both  Space stop  1-4: tabs S: save Q: quit",
            SETTINGS: "↑↓ move  Enter: change  ←→: adjust  1-4: tabs  S: save  Q: quit",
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
            attr = self.attr(4) if i == m.cursor[DEVICES] else (self.attr(2, curses.A_BOLD) if lit else 0)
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
        self.put(y + 1, 1, f"Games see: {device_name(m.profile.edge)}"
                           f"    preferred pad: {m.device}",
                 curses.A_DIM)

    def mapping(self, m, top, height, w):
        self.put(top, 1, f"   {'Button on the pad':24}    {'What games get':22}", self.attr(1))
        pressed = set(m.pressed)
        rows = height - 2
        buttons = m.rows
        cur = min(m.cursor[MAPPING], len(buttons) - 1)
        if cur < self.scroll:
            self.scroll = cur
        elif cur >= self.scroll + rows:
            self.scroll = cur - rows + 1
        for i in range(self.scroll, min(len(buttons), self.scroll + rows)):
            b = buttons[i]
            y = top + 1 + i - self.scroll
            t = m.profile.chosen(b)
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
        more = len(buttons) - self.scroll - rows
        self.put(top + height - 1, 1, "● pressed   * changed   Changes work at once; S keeps them." +
                 (f"  ↓ {more} more" if more > 0 else ""), curses.A_DIM)

    def _stick(self, y, x, sx, sy, label):
        """A 7x3 box with a dot where the stick is."""
        self.put(y, x, label)
        dot = round((sx + 1) * 3), round(sy + 1)
        for row in range(3):
            line = "".join("o" if (col, row) == dot else "·" for col in range(7))
            self.put(y + 1 + row, x, f"[{line}]")

    def _bar(self, y, x, label, v):
        self.put(y, x, f"{label:6}[{'█' * round(v * 12):12}] {v:7.2f}")

    def _side(self, top, x, title, triggers, names, axes, gyro, accel):
        self.put(top, x, title, self.attr(1, curses.A_BOLD))
        self._stick(top + 1, x, axes[0], axes[1], "Left")
        self._stick(top + 1, x + 12, axes[2], axes[3], "Right")
        self._bar(top + 6, x, triggers[0], axes[4])
        self._bar(top + 7, x, triggers[1], axes[5])
        self.put(top + 9, x, "gyro  " + " ".join(f"{v:7.1f}" for v in gyro) + " °/s")
        self.put(top + 10, x, "accel " + " ".join(f"{v:7.2f}" for v in accel) + " g")
        self.put(top + 12, x, "pressed:", curses.A_DIM)
        whole = (n.replace(" ", "\u00a0") for n in names)      # do not break inside a name
        for i, line in enumerate(textwrap.wrap("  ".join(whole), 34)):
            self.put(top + 13 + i, x, line, self.attr(2, curses.A_BOLD))

    def test(self, m, top, height, w):
        s, out = m.src, m.out
        self._side(top, 1, "Pad (what the controller sends)", ("LT", "RT"),
                   [m.label(b).split(" (")[0] for b in m.pressed], s["axes"], s["gyro"], s["accel"])
        title = "DualSense (what a game reads)"
        if out:
            self._side(top, w // 2, title, ("L2", "R2"),
                       [TARGET_LABELS[c] for c in out["controls"]], out["axes"], out["gyro"], out["accel"])
        else:
            self.put(top, w // 2, title, self.attr(1, curses.A_BOLD))
            self.put(top + 2, w // 2, "no reports yet -- is the virtual pad up?", curses.A_DIM)
        note = "" if m.source and m.source.get("rumble") else "   (this pad reports no rumble)"
        self.put(top + height - 1, 1,
                 "Rumble now: strong {:3} weak {:3}".format(*s["rumble"]) + note, curses.A_DIM)

    def settings(self, m, top, height, w):
        p = m.profile
        rows = {
            "target": ("Virtual pad", "DualSense Edge (real back paddles)" if p.edge else "DualSense",
                       "Enter: switch (re-creates the virtual pad)"),
            "gyro": ("Gyro", "on" if p.gyro else "off (games see a still pad)", "Enter: toggle"),
            "deadzone": ("Stick deadzone", f"{p.deadzone:.2f}",
                         "←→: 0..0.50, radial, rescaled to full range"),
            "trigger_threshold": ("Trigger threshold", f"{p.trigger_threshold:.2f}",
                                  "←→: how far an analog trigger must go before L2/R2 count as pressed"),
            "device": ("Preferred pad", m.device, "Enter: this pad / auto (first non-Sony gamepad)"),
        }
        self.put(top, 1, "Settings for the pad in use; saved per controller model.", curses.A_DIM)
        for i, key in enumerate(SETTING_ROWS):
            name, value, hint = rows[key]
            y = top + 2 + i * 2
            attr = self.attr(4) if i == m.cursor[SETTINGS] else 0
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

def _connect(path, start_relay):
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


class GameSide:
    """Reads the virtual pad's hidraw node, as a game does."""

    def __init__(self):
        self.path = self.file = None

    def follow(self, path):
        """The node to read; it changes when the virtual pad is re-created.
        Returns the open files to wait for."""
        if path != self.path:
            self.close()
            self.path = path
            if path:
                self.file = open(path, "rb", buffering=0, opener=_nonblocking)
        return [self.file] if self.file else []

    def latest(self):
        """The newest report, or None if nothing came."""
        report = None
        try:
            while self.file and (data := self.file.read(dualsense.REPORT_LEN)):
                report = data
        except OSError:                              # the node is gone
            self.close()
        return report

    def close(self):
        if self.file:
            self.file.close()
        self.path = self.file = None


def _nonblocking(path, flags):
    return os.open(path, flags | os.O_NONBLOCK)


def _loop(win, model):
    curses.curs_set(0)
    win.nodelay(True)
    win.keypad(True)
    curses.set_escdelay(25)
    screen = Screen(win)
    game = GameSide()
    try:
        while not model.quit:
            try:
                files = game.follow(model.status.get("hidraw"))
            except OSError as e:
                files, model.msg = [], f"cannot read the virtual pad: {e}"
            select.select([model.conn, sys.stdin, *files], [], [], FRAME)
            if report := game.latest():
                model.out = dualsense.unpack(report) or model.out
            for ev in model.conn.poll_events():
                model.handle_event(ev)
            for k in _keys(win):
                model.key(k)
            screen.draw(model)
    finally:
        game.close()


def _keys(win):
    """The keys pressed since the last time, as tool.py names them."""
    while True:
        try:
            k = win.get_wch()
        except curses.error:
            return
        if isinstance(k, str):
            k = k.lower()
        yield KEYS.get(k, k)


def run(path=control.DEFAULT_PATH, start_relay=True):
    conn, child, note = _connect(path, start_relay)
    model = None
    try:
        model = Model(conn, note)
        curses.wrapper(_loop, model)
    except (ConnectionError, TimeoutError):
        print("The relay stopped: the pad was probably switched off or unplugged.\n"
              "Turn it on and run `ns2ds5 config` again. Unsaved changes are lost.")
        return 1
    finally:
        if model:
            try:
                model.stop_rumble()
            except OSError:
                pass
        conn.close()
        if child:
            child.terminate()
            try:
                child.wait(5)
            except subprocess.TimeoutExpired:
                child.kill()
    return 0
