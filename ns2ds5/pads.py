# SPDX-License-Identifier: MIT
"""What we know about particular pads, by (vid, pid): the names printed on their
buttons, hints for people setting them up, and defaults of their own.

A pad that is not listed here works too; it just gets SDL's general names.
"""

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
PRINTED = {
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
# The record button never reaches the PC, so Create goes on a spare one.
_CREATE_ON_L4 = {"lpaddle1": "create"}
DEFAULTS = {(0x2DC8, 0x6012): _CREATE_ON_L4, (0x2DC8, 0x6011): _CREATE_ON_L4}
# Pads that hide features in the mode they start in: how to get them.
MODE_HINTS = {
    (0x2DC8, 0x310B): "X-input mode: no gyro or back buttons. On the 2.4 GHz dongle, "
                      "turn the pad off, then hold B and press Home.",
}


def button_label(button, pad=None):
    """The name a person knows a button by: the printed one if we know the pad."""
    return PRINTED.get(pad, {}).get(button) or BUTTON_LABELS[button]
