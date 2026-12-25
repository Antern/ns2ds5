# SPDX-License-Identifier: MIT
"""Keeps a relayed pad's own input device silent, so a game does not get every
press twice: once from the virtual DualSense and once from the pad itself.

The kernel offers a pad as /dev/hidraw* and as /dev/input/event*. SDL reads the
first for most pads; then the second can be grabbed, which leaves everyone else
without its events until we let go or exit. A pad that SDL reads through
/dev/input is left alone, because the grab would shut out SDL as well.
"""
import fcntl
import os
import time

from . import hidraw

EVIOCGRAB = 0x40044590
ACCESS_TIMEOUT = 1.0     # seconds


def event_nodes(path, sysfs="/sys/class/hidraw"):
    """The input devices belonging to a /dev/hidrawN, or none for another path."""
    name = os.path.basename(path)
    return hidraw.event_nodes(f"{sysfs}/{name}/device") if name.startswith("hidraw") else []


def _grab(node):
    # A pad that was connected just now: udev lets us read it a moment later.
    deadline = time.monotonic() + ACCESS_TIMEOUT
    while not os.access(node, os.R_OK) and time.monotonic() < deadline:
        time.sleep(0.01)
    f = open(node, "rb", buffering=0)
    try:
        fcntl.ioctl(f, EVIOCGRAB, 1)
    except OSError:
        f.close()
        raise
    return f


class Quiet:
    def __init__(self, log=print):
        self.log = log
        self.grabbed = []           # open files; closing one ends its grab

    def hold(self, path):
        """Silence the pad that SDL reads through path."""
        self.release()
        for node in event_nodes(path):
            try:
                self.grabbed.append(_grab(node))
                self.log(f"{node} is silent while the pad is relayed")
            except OSError as e:
                self.log(f"cannot silence {node}: {e.strerror}; games may see the pad twice")

    def release(self):
        while self.grabbed:
            self.grabbed.pop().close()
