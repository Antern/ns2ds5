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
Python reads TOML (tomllib) but cannot write it, so save() writes this small
subset itself.
"""
import os
import tomllib
from dataclasses import dataclass, field, replace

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

# What SDL calls each pad button, and what it usually is on common pads.
BUTTON_LABELS = {
    "south": "bottom face", "east": "right face", "west": "left face", "north": "top face",
    "back": "back / select / -", "guide": "guide / home", "start": "start / +",
    "lstick": "left stick click", "rstick": "right stick click",
    "lshoulder": "left bumper", "rshoulder": "right bumper",
    "ltrigger": "left trigger", "rtrigger": "right trigger",
    "up": "d-pad up", "down": "d-pad down", "left": "d-pad left", "right": "d-pad right",
    "misc1": "share / capture", "misc2": "extra 2",
    "rpaddle1": "right paddle 1", "lpaddle1": "left paddle 1",
    "rpaddle2": "right paddle 2", "lpaddle2": "left paddle 2",
    "touchpad": "touchpad click",
    "misc3": "extra 3", "misc4": "extra 4", "misc5": "extra 5", "misc6": "extra 6",
}

# What is printed on the pads we know. SDL numbers paddles differently per pad:
# "right paddle 1" is GR on a Switch 2 Pro but the small R4 on an Ultimate 2,
# so without these names people map the wrong button.
_ULTIMATE2 = {
    "south": "A", "east": "B", "west": "X", "north": "Y",
    "rpaddle2": "PR (right, back)", "lpaddle2": "PL (left, back)",
    "rpaddle1": "R4 (small, by RB)", "lpaddle1": "L4 (small, by LB)",
    "lshoulder": "LB", "rshoulder": "RB", "ltrigger": "LT", "rtrigger": "RT",
    "back": "- (minus)", "start": "+ (plus)", "guide": "Home",
}
PAD_NAMES = {
    (0x2DC8, 0x6012): _ULTIMATE2,        # 2.4 GHz dongle, D-input
    (0x2DC8, 0x6011): _ULTIMATE2,        # Bluetooth
    (0x057E, 0x2069): {
        "south": "B", "east": "A", "west": "Y", "north": "X",
        "back": "- (minus)", "start": "+ (plus)", "guide": "Home",
        "misc1": "Capture", "misc2": "C",
        "rpaddle1": "GR (right, back)", "lpaddle1": "GL (left, back)",
        "lshoulder": "L", "rshoulder": "R", "ltrigger": "ZL", "rtrigger": "ZR",
    },
}
# Pads that hide features in the mode they start in: how to get them.
MODE_HINTS = {
    (0x2DC8, 0x310B): "X-input mode: no gyro or back buttons. On the 2.4 GHz dongle, "
                      "turn the pad off, then hold B and press Home.",
}


def button_label(button, vid=None, pid=None):
    """The name a person knows a button by: the printed one if we know the pad."""
    return PAD_NAMES.get((vid, pid), {}).get(button) or BUTTON_LABELS.get(button, button)


# Positional defaults: the bottom face button is Cross whatever is printed on it.
# -/select sits where the DualSense touchpad is; record/share is Create.
DEFAULT_MAP = {
    "south": "cross", "east": "circle", "west": "square", "north": "triangle",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "lshoulder": "l1", "rshoulder": "r1", "ltrigger": "l2", "rtrigger": "r2", "lstick": "l3", "rstick": "r3",
    "back": "touchpad", "start": "options", "guide": "ps",
    "touchpad": "touchpad", "misc1": "create", "misc2": "mute",
}
# Pads whose record button never reaches the PC get Create on a spare button.
_CREATE_ON_L4 = {"lpaddle1": "create"}
PAD_DEFAULTS = {(0x2DC8, 0x6012): _CREATE_ON_L4, (0x2DC8, 0x6011): _CREATE_ON_L4}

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
        if button in self.defaults:
            return self.defaults[button]
        if self.edge and button in EDGE_DEFAULT_MAP:
            return EDGE_DEFAULT_MAP[button]
        return DEFAULT_MAP.get(button, "none")

    def target_for(self, button):
        """Effective DualSense control for a pad button; Edge-only controls
        count as nothing on a plain DualSense."""
        t = self.map.get(button, self.default_for(button))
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
        return {"target": self.target, "gyro": self.gyro, "deadzone": self.deadzone,
                "trigger_threshold": self.trigger_threshold, "map": dict(self.map),
                "defaults": dict(self.defaults)}

    @classmethod
    def from_dict(cls, d, warn=lambda msg: None):
        p = cls()
        if d.get("target", "dualsense") in ("dualsense", "edge"):
            p.target = d.get("target", "dualsense")
        else:
            warn(f"unknown target {d.get('target')!r}, using dualsense")
        p.gyro = bool(d.get("gyro", True))
        p.defaults = {b: t for b, t in (d.get("defaults") or {}).items()
                      if b in INPUTS and t in TARGETS}
        p.deadzone = _clamp(d.get("deadzone", 0.0), 0.0, 0.5)
        p.trigger_threshold = _clamp(d.get("trigger_threshold", 0.0), 0.0, 1.0)
        for b, t in (d.get("map") or {}).items():
            if b not in INPUTS:
                warn(f"unknown pad button {b!r} ignored")
            elif t not in TARGETS:
                warn(f"unknown DualSense control {t!r} for {b} ignored")
            else:
                p.map[b] = t
        return p

    def copy(self):
        return replace(self, map=dict(self.map))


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

    def profile(self, vid, pid):
        p = (self.pads.get(pad_key(vid, pid)) or Profile()).copy()
        p.defaults = dict(PAD_DEFAULTS.get((vid, pid), {}))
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
    except (OSError, tomllib.TOMLDecodeError) as e:
        warn(f"{path}: {e}; using defaults")
        return cfg
    dev = str(data.get("device", "auto")).lower()
    try:
        cfg.device = "auto" if dev == "auto" else pad_key(*parse_pad_key(dev))
    except ValueError:
        warn(f"device {dev!r} is not VID:PID, using auto")
    for key, d in (data.get("pads") or {}).items():
        try:
            k = pad_key(*parse_pad_key(key))
        except ValueError:
            warn(f"pad {key!r} is not VID:PID, ignored")
            continue
        if isinstance(d, dict):
            cfg.pads[k] = Profile.from_dict(d, warn=lambda m, k=k: warn(f"pads.{k}: {m}"))
    return cfg


def _toml_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return f"{v:g}" if "." in f"{v:g}" or "e" in f"{v:g}" else f"{v:g}.0"
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


def dumps(cfg):
    out = ["# ns2ds5 configuration -- written by `ns2ds5 config`, safe to edit by hand.",
           "# Pad buttons are SDL's positional names; see README for the list.", "",
           f"device = {_toml_value(cfg.device)}"]
    for key in sorted(cfg.pads):
        p = cfg.pads[key]
        out += ["", f'[pads."{key}"]']
        for name in ("target", "gyro", "deadzone", "trigger_threshold"):
            out.append(f"{name} = {_toml_value(getattr(p, name))}")
        if p.map:
            out += ["", f'[pads."{key}".map]']
            out += [f"{b} = {_toml_value(t)}" for b, t in sorted(p.map.items(),
                                                                  key=lambda kv: INPUTS.index(kv[0]))]
    return "\n".join(out) + "\n"


def save(cfg):
    os.makedirs(os.path.dirname(cfg.path), exist_ok=True)
    tmp = cfg.path + ".tmp"
    with open(tmp, "w") as f:
        f.write(dumps(cfg))
    os.replace(tmp, cfg.path)
