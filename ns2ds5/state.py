# SPDX-License-Identifier: MIT
"""The controller-neutral pad state that sources fill and targets read.

Sources (SDL today) and targets (DualSense today) only meet here, so adding a
controller or an output kind touches one side only. Units are physical, not
any device's raw format: sticks -1..1 with +y down (SDL's convention), triggers
0..1, gyro in deg/s and accel in g, both in SDL's sensor frame -- which is also
the DualSense's, so that target needs no axis swaps.
"""
from dataclasses import dataclass, field

# Logical buttons, named by position (SDL's model), not by printed label.
BUTTONS = (
    "south", "east", "west", "north",
    "back", "guide", "start",
    "lstick", "rstick", "lshoulder", "rshoulder",
    "up", "down", "left", "right",
    "misc1", "rpaddle1", "lpaddle1", "rpaddle2", "lpaddle2",
    "touchpad", "misc2", "misc3", "misc4", "misc5", "misc6",
)

# Triggers are axes, but people map them like buttons.
TRIGGERS = ("ltrigger", "rtrigger")
INPUTS = BUTTONS + TRIGGERS


@dataclass
class PadState:
    buttons: set = field(default_factory=set)
    lx: float = 0.0
    ly: float = 0.0
    rx: float = 0.0
    ry: float = 0.0
    lt: float = 0.0
    rt: float = 0.0
    gyro: tuple = (0.0, 0.0, 0.0)    # deg/s
    accel: tuple = (0.0, 1.0, 0.0)   # g; at rest, flat, +y reads +1
    timestamp_ns: int = 0            # host monotonic time of this sample
    connected: bool = False
