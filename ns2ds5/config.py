# SPDX-License-Identifier: MIT
"""Per-controller profiles: which pad button becomes which DualSense control,
plus a few tweaks. Stored as TOML in ~/.config/ns2ds5/config.toml:

    device = "057e:2069"            # preferred pad, or "auto"

    [pads."057e:2069"]
    target = "edge"                 # "dualsense" or "edge"
    gyro = true
    deadzone = 0.05                 # sticks, 0..0.5 (radial)
    trigger_threshold = 0.05        # analog trigger -> L2/R2 button, 0..1

    [pads."057e:2069".map]          # pad button = DualSense control
    lpaddle1 = "l3"
    misc1 = "none"

Pad buttons use SDL's positional names (state.INPUTS), so one vocabulary
covers every controller. Anything not listed in [map] keeps the default.
"""
import json
import os
import tomllib
from dataclasses import asdict, dataclass, field, replace

from . import pads
from .state import INPUTS

CONFIG_PATH = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                           "ns2ds5", "config.toml")

# DualSense controls a pad button can become, in display order.
TARGETS = (
    "cross", "circle", "square", "triangle",
    "up", "down", "left", "right",
    "l1", "r1", "l2", "r2", "l3", "r3",
    "create", "options", "ps", "touchpad", "mute",
    "lpaddle", "rpaddle", "fn1", "fn2",       # DualSense Edge only
    "none",
)
EDGE_ONLY = {"lpaddle", "rpaddle", "fn1", "fn2"}

TARGET_LABELS = {
    "cross": "Cross", "circle": "Circle", "square": "Square", "triangle": "Triangle",
    "up": "D-pad up", "down": "D-pad down", "left": "D-pad left", "right": "D-pad right",
    "l1": "L1", "r1": "R1", "l2": "L2", "r2": "R2", "l3": "L3", "r3": "R3",
    "create": "Create", "options": "Options", "ps": "PS", "touchpad": "Touchpad click",
    "mute": "Mic mute", "lpaddle": "Edge left paddle", "rpaddle": "Edge right paddle",
    "fn1": "Edge Fn left", "fn2": "Edge Fn right", "none": "(nothing)",
}

# Positional defaults: the bottom face button is Cross whatever is printed on it.
# -/select sits where the DualSense touchpad is; record/share is Create.
DEFAULT_MAP = {
    "south": "cross", "east": "circle", "west": "square", "north": "triangle",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "lshoulder": "l1", "rshoulder": "r1", "ltrigger": "l2", "rtrigger": "r2", "lstick": "l3", "rstick": "r3",
    "back": "touchpad", "start": "options", "guide": "ps",
    "touchpad": "touchpad", "misc1": "create", "misc2": "mute",
}
# Back paddles become real paddles on an Edge; a plain DualSense has none.
EDGE_DEFAULT_MAP = {"lpaddle1": "lpaddle", "rpaddle1": "rpaddle",
                    "lpaddle2": "fn1", "rpaddle2": "fn2"}


@dataclass
class Profile:
    target: str = "dualsense"
    gyro: bool = True
    deadzone: float = 0.0
    trigger_threshold: float = 0.0
    map: dict = field(default_factory=dict)      # overrides only
    defaults: dict = field(default_factory=dict)  # this pad model's own; not stored

    @property
    def edge(self):
        return self.target == "edge"

    def default_for(self, button):
        defaults = {**DEFAULT_MAP, **(EDGE_DEFAULT_MAP if self.edge else {}), **self.defaults}
        return defaults.get(button, "none")

    def chosen(self, button):
        """The DualSense control set for a pad button."""
        return self.map.get(button, self.default_for(button))

    def target_for(self, button):
        """The one it really presses: Edge-only controls count as nothing on a
        plain DualSense."""
        t = self.chosen(button)
        return "none" if (t in EDGE_ONLY and not self.edge) else t

    def resolved(self):
        """{pad button: DualSense control} for every button that does something."""
        return {b: t for b in INPUTS if (t := self.target_for(b)) != "none"}

    def set(self, button, target):
        """Change one button; storing a default removes the override."""
        if target == self.default_for(button):
            self.map.pop(button, None)
        else:
            self.map[button] = target

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, d, warn=lambda msg: None):
        p = cls()
        if d.get("target", "dualsense") in ("dualsense", "edge"):
            p.target = d.get("target", "dualsense")
        else:
            warn(f"unknown target {d.get('target')!r}, using dualsense")
        p.gyro = bool(d.get("gyro", True))
        p.defaults = {b: t for b, t in _table(d, "defaults").items()
                      if b in INPUTS and t in TARGETS}
        p.deadzone = _clamp(d.get("deadzone", 0.0), 0.0, 0.5)
        p.trigger_threshold = _clamp(d.get("trigger_threshold", 0.0), 0.0, 1.0)
        for b, t in _table(d, "map").items():
            if b not in INPUTS:
                warn(f"unknown pad button {b!r} ignored")
            elif t not in TARGETS:
                warn(f"unknown DualSense control {t!r} for {b} ignored")
            else:
                p.map[b] = t
        return p

    def copy(self):
        return replace(self, map=dict(self.map))


def _table(d, key):
    value = d.get(key)
    return value if isinstance(value, dict) else {}


def _clamp(v, lo, hi):
    try:
        return max(lo, min(hi, float(v)))
    except (TypeError, ValueError):
        return lo


def pad_key(vid, pid):
    return f"{vid:04x}:{pid:04x}"


def parse_pad_key(text):
    vid, pid = text.split(":")
    return int(vid, 16), int(pid, 16)


@dataclass
class Config:
    device: str = "auto"                         # "auto" or "vvvv:pppp"
    pads: dict = field(default_factory=dict)     # "vvvv:pppp" -> Profile
    path: str = CONFIG_PATH
    broken: bool = False                         # the file is there but cannot be read

    def profile(self, vid, pid):
        p = (self.pads.get(pad_key(vid, pid)) or Profile()).copy()
        p.defaults = dict(pads.DEFAULTS.get((vid, pid), {}))
        return p

    def want(self):
        """(vid, pid) of the preferred pad, or None for automatic."""
        if self.device == "auto":
            return None
        try:
            return parse_pad_key(self.device)
        except ValueError:
            return None


def load(path=CONFIG_PATH, warn=lambda msg: None):
    cfg = Config(path=path)
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        return cfg
    except (OSError, ValueError) as e:           # ValueError: not TOML, or not even text
        warn(f"{path}: {e}; using defaults")
        cfg.broken = True
        return cfg
    dev = str(data.get("device", "auto")).lower()
    try:
        cfg.device = "auto" if dev == "auto" else pad_key(*parse_pad_key(dev))
    except ValueError:
        warn(f"device {dev!r} is not VID:PID, using auto")
    for key, d in _table(data, "pads").items():
        try:
            k = pad_key(*parse_pad_key(key))
        except ValueError:
            warn(f"pad {key!r} is not VID:PID, ignored")
            continue
        if isinstance(d, dict):
            cfg.pads[k] = Profile.from_dict(d, warn=lambda m, k=k: warn(f"pads.{k}: {m}"))
    return cfg


def dumps(cfg):
    """The settings as TOML. Python can only read it, but JSON writes strings,
    numbers and booleans the same way."""
    out = ["# ns2ds5 configuration -- written by `ns2ds5 config`, safe to edit by hand.",
           "# Pad buttons are SDL's positional names; see docs/reference.md for the list.", "",
           f"device = {json.dumps(cfg.device)}"]
    for key in sorted(cfg.pads):
        p = cfg.pads[key]
        out += ["", f'[pads."{key}"]']
        for name in ("target", "gyro", "deadzone", "trigger_threshold"):
            out.append(f"{name} = {json.dumps(getattr(p, name))}")
        if p.map:
            out += ["", f'[pads."{key}".map]']
            out += [f"{b} = {json.dumps(p.map[b])}" for b in INPUTS if b in p.map]
    return "\n".join(out) + "\n"


def save(cfg):
    os.makedirs(os.path.dirname(cfg.path), exist_ok=True)
    tmp = cfg.path + ".tmp"
    with open(tmp, "w") as f:
        f.write(dumps(cfg))
    os.replace(tmp, cfg.path)
