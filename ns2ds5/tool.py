# SPDX-License-Identifier: MIT
"""The logic of `ns2ds5 config`: everything its screen shows and every key does.
tui.py draws it; nothing here needs a terminal, so tests can press the keys.

Changes are sent to the relay at once, so a running game follows them, and are
kept only when saved.
"""
import time

from . import config, dualsense, pads
from .config import EDGE_ONLY, TARGETS, Profile
from .state import BUTTONS, INPUTS, TRIGGERS

DEVICES, MAPPING, TEST, SETTINGS = range(4)      # the tabs
TRIGGER_PULLED = 0.5    # counts as "pressed" on screen and while learning
# Rows of the mapping: extra buttons first, they are what people come to set up;
# then what sits together on the pad, so triggers are seen without scrolling.
_FIRST = ("rpaddle1", "lpaddle1", "rpaddle2", "lpaddle2",
          "misc1", "misc2", "misc3", "misc4", "misc5", "misc6",
          "south", "east", "west", "north",
          "lshoulder", "rshoulder", "ltrigger", "rtrigger")
ROW_ORDER = _FIRST + tuple(b for b in INPUTS if b not in _FIRST)
# Rows of the settings, and how far the ones with a number go.
SETTING_ROWS = ("target", "gyro", "deadzone", "trigger_threshold", "device")
HIGHEST = {"deadzone": 0.5, "trigger_threshold": 1.0}
RUMBLE_KEYS = {"h": (255, 0), "w": (0, 255), "b": (255, 255), "0": (0, 0), " ": (0, 0)}

STEPS = {"up": -1, "down": 1, "page up": -10, "page down": 10}


def device_name(edge):
    return "DualSense Edge" if edge else "DualSense"


class Model:
    """conn is a control.Connection, or a fake one in tests."""

    def __init__(self, conn, note=""):
        self.conn = conn
        self.tab = DEVICES
        self.cursor = [0, 0, 0, 0]   # the selected row of each tab
        self.msg = note
        self.confirm = None          # (question, what to do on yes) while asking
        self.picker = None           # {"button", "index"} while choosing a control
        self.learning = False        # waiting for a press on the pad
        self.rumbling = False        # we started a motor and have not stopped it
        self.quit = False
        self.src = {"axes": [0] * 6, "buttons": [], "gyro": [0] * 3, "accel": [0, 1, 0],
                    "rumble": [0, 0]}     # what the pad does: the latest "state" event
        self.out = None              # what a game reads: dualsense.unpack()
        self.flash = {}              # pad id -> (time, button) of its last press
        self._adopt(conn.request("status"))
        self.device = self.status["device"]
        self._load_saved()
        self.refresh_pads()
        self._watch()

    # -- what the relay says ----------------------------------------------------

    def _adopt(self, status):
        self.status = status
        self.source = status.get("source")
        self.profile = Profile.from_dict(status["profile"])

    def _load_saved(self):
        cfg = config.load(self.status["config"])
        self.saved = cfg.profile(*self.pad) if self.source else Profile()
        if self.status["forced_edge"]:
            self.saved.target = "edge"       # not the user's change
        self.saved_device = cfg.device

    def refresh_pads(self):
        self.pads = self.conn.request("pads")["pads"]
        self.cursor[DEVICES] = min(self.cursor[DEVICES], max(0, len(self.pads) - 1))

    def _watch(self):
        self.conn.request("watch", on=True, identify=self.tab == DEVICES)

    def handle_event(self, ev):
        if ev["ev"] == "state":
            self.src = ev
            for trigger in self.pulled:
                self._learned(trigger)
        elif ev["ev"] == "press":
            self.flash[ev["id"]] = (time.monotonic(), ev["button"])
            if self.source and ev["id"] == self.source["id"]:
                self._learned(ev["button"])
        elif ev["ev"] == "pads":
            # Maybe the relayed pad came or went, or the virtual one was replaced.
            self._adopt(self.conn.request("status"))
            self._load_saved()
            self.refresh_pads()

    # -- what the screen shows --------------------------------------------------

    @property
    def pad(self):
        return (self.source["vid"], self.source["pid"]) if self.source else None

    @property
    def profile_dirty(self):
        return self.profile != self.saved

    @property
    def dirty(self):
        return self.profile_dirty or self.device != self.saved_device

    @property
    def rows(self):
        """The buttons this pad has. One that is mapped stays visible even if the
        pad does not report it."""
        have = {*((self.source or {}).get("buttons") or BUTTONS), *TRIGGERS, *self.profile.map}
        return [b for b in ROW_ORDER if b in have]

    @property
    def choices(self):
        """What a button can become: Edge controls only on an Edge."""
        return [t for t in TARGETS if self.profile.edge or t not in EDGE_ONLY]

    @property
    def pressed(self):
        """What is held on the pad now."""
        return self.src["buttons"] + self.pulled

    @property
    def pulled(self):
        return [b for b, v in zip(TRIGGERS, self.src["axes"][4:]) if v > TRIGGER_PULLED]

    def label(self, button):
        return pads.button_label(button, self.pad)

    @property
    def hint(self):
        """Something about this pad a newcomer cannot guess, or ''."""
        if not self.source:
            return ""
        if self.pad in pads.MODE_HINTS:
            return pads.MODE_HINTS[self.pad]
        if not self.source.get("gyro"):
            return "No gyro from this pad. Some pads have it only in another mode (see its manual)."
        if not any(self.profile.target_for(b) == "create" for b in self.rows):
            return ("The PC sees no record button, so nothing is Create yet. "
                    "If a game needs it, set it in Mapping.")
        return ""

    # -- actions ----------------------------------------------------------------

    def set_tab(self, tab):
        if tab != self.tab:
            self.stop_rumble()
            self.tab, self.learning = tab, False
            self._watch()

    def select_pad(self):
        if not self.pads:
            return
        pad = self.pads[self.cursor[DEVICES]]
        if pad.get("self"):
            self.msg = "that is not a real pad: it is what games see"
        elif self.profile_dirty and self.source and not pad["active"]:
            self.confirm = (f"Unsaved changes for {self.source['name'][:24]}. Switch and lose them?",
                            lambda: self._select(pad))
        else:
            self._select(pad)

    def _select(self, pad):
        reply = self.conn.request("select", id=pad["id"])
        if not reply["ok"]:
            self.msg = reply["error"]
            return
        self._adopt(reply)
        self._load_saved()
        self.refresh_pads()
        self.cursor[MAPPING] = 0
        self.msg = f"now using {pad['name']}"

    def _apply(self, profile):
        """Send a profile to the relay (live, not saved)."""
        reply = self.conn.request("apply", profile=profile.to_dict())
        if not reply["ok"]:
            self.msg = f"relay refused: {reply['error']}"
            return
        self._adopt(reply)
        if reply["recreated"]:
            self.msg = f"virtual pad re-created as {device_name(self.profile.edge)}"

    def _map(self, button, target):
        profile = self.profile.copy()
        profile.set(button, target)
        self._apply(profile)

    def save(self):
        cfg = config.load(self.status["config"])
        if cfg.broken:
            self.msg = f"not saved: fix or remove {cfg.path} first, it cannot be read"
            return
        if self.source:
            profile = self.profile.copy()
            if self.status["forced_edge"]:
                profile.target = cfg.profile(*self.pad).target
            cfg.pads[self.source["key"]] = profile
        cfg.device = self.device
        try:
            config.save(cfg)
        except OSError as e:
            self.msg = f"not saved: {e}"
            return
        reply = self.conn.request("reload")
        if not reply["ok"]:
            self.msg = f"saved, but the relay refused: {reply['error']}"
            return
        self._adopt(reply)
        self._load_saved()
        self.msg = f"saved to {cfg.path}"

    def open_picker(self, button):
        self.picker = {"button": button,
                       "index": self.choices.index(self.profile.target_for(button))}

    def _learned(self, button):
        """A press on the pad picks its row, if that is what we wait for."""
        if self.learning:
            self.learning = False
            if button in self.rows:
                self.cursor[MAPPING] = self.rows.index(button)
                self.open_picker(button)

    def rumble(self, strong, weak):
        """Ask for rumble as a game would, through the virtual pad."""
        node = self.status.get("hidraw")
        if not node:
            self.msg = "no virtual pad to rumble"
            return
        try:
            with open(node, "wb", buffering=0) as f:
                f.write(dualsense.rumble_report(strong, weak))
        except OSError as e:
            self.msg = f"rumble failed: {e}"
            return
        self.rumbling = bool(strong or weak)
        self.msg = f"rumble: strong {strong} weak {weak}" if self.rumbling else "rumble: stop"

    def stop_rumble(self):
        """Nobody expects a motor to run on after leaving the page or the tool."""
        if self.rumbling:
            self.rumble(0, 0)
            self.rumbling = False      # also when the pad is gone: nothing to stop

    def adjust(self, name, step):
        """Change a setting that is a number."""
        profile = self.profile.copy()
        value = getattr(profile, name) + 0.01 * step
        setattr(profile, name, round(max(0.0, min(HIGHEST[name], value)), 2))
        self._apply(profile)

    def toggle(self, name):
        """Change a setting that has two values."""
        profile = self.profile.copy()
        if name == "gyro":
            profile.gyro = not profile.gyro
            self._apply(profile)
        elif name == "device":
            self.device = self.source["key"] if self.device == "auto" and self.source else "auto"
            self.msg = f"preferred pad: {self.device} (saved with S)"
        elif self.status["forced_edge"]:
            self.msg = "the relay was started with --edge"
        else:
            profile.target = "dualsense" if profile.edge else "edge"
            self.confirm = (f"Re-create the virtual pad as {device_name(profile.edge)}? "
                            "Games see it replug.", lambda: self._apply(profile))

    def ask_quit(self):
        if self.dirty:
            self.confirm = ("Unsaved changes. Quit without saving?", self._quit)
        else:
            self._quit()

    def _quit(self):
        self.quit = True

    # -- keys -------------------------------------------------------------------

    def key(self, k):
        """One key press: a lower-case character, or a name such as "enter"."""
        self.msg = ""                  # it was about the previous key
        if self.confirm:
            (_, yes), self.confirm = self.confirm, None
            if k == "y":
                yes()
        elif self.picker:
            self._key_picker(k)
        elif self.learning and k in ("esc", "l"):
            self.learning = False
        elif k in ("1", "2", "3", "4"):
            self.set_tab(int(k) - 1)
        elif k == "\t" or k == "right" and self.tab != SETTINGS:
            self.set_tab((self.tab + 1) % 4)
        elif k == "back tab" or k == "left" and self.tab != SETTINGS:
            self.set_tab((self.tab - 1) % 4)
        elif k == "q":
            self.ask_quit()
        elif k == "s":
            self.save()
        else:
            (self._key_devices, self._key_mapping, self._key_test, self._key_settings)[self.tab](k)

    def _key_picker(self, k):
        if k in ("up", "down"):
            self.picker["index"] = (self.picker["index"] + STEPS[k]) % len(self.choices)
        elif k in ("enter", " "):
            picker, self.picker = self.picker, None
            self._map(picker["button"], self.choices[picker["index"]])
        elif k in ("esc", "q"):
            self.picker = None

    def _key_devices(self, k):
        self._move(k, len(self.pads))
        if k == "enter":
            self.select_pad()
        elif k == "r":
            self.refresh_pads()

    def _key_mapping(self, k):
        self._move(k, len(self.rows))
        button = self.rows[min(self.cursor[MAPPING], len(self.rows) - 1)]
        if k == "enter":
            self.open_picker(button)
        elif k == "d":
            self._map(button, self.profile.default_for(button))
        elif k == "x":
            self._map(button, "none")
        elif k == "l" and self.source:
            self.learning = True
        elif k == "l":
            self.msg = "no pad connected"

    def _key_test(self, k):
        if k in RUMBLE_KEYS:
            self.rumble(*RUMBLE_KEYS[k])

    def _key_settings(self, k):
        self._move(k, len(SETTING_ROWS))
        name = SETTING_ROWS[self.cursor[SETTINGS]]
        if name in HIGHEST and k in ("enter", "left", "right"):
            self.adjust(name, -1 if k == "left" else 1)
        elif k == "enter":
            self.toggle(name)

    def _move(self, k, rows):
        """Up and down wrap around, pages stop at the ends."""
        if k in STEPS and rows:
            row = self.cursor[self.tab] + STEPS[k]
            self.cursor[self.tab] = row % rows if abs(STEPS[k]) == 1 else max(0, min(rows - 1, row))
