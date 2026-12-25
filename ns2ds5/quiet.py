# SPDX-License-Identifier: MIT
"""Keeps a relayed pad's own input device silent, so a game does not get every
press twice: once from the virtual DualSense and once from the pad itself.

The kernel offers a pad as /dev/hidraw* and as /dev/input/event*. SDL reads the
first for most pads; then the second can be grabbed, which leaves everyone else
without its events until we let go or exit. A pad that SDL reads through
/dev/input is left alone, because the grab would shut out SDL as well.
"""
import fcntl
import glob
import os

EVIOCGRAB = 0x40044590


def event_nodes(path, sysfs="/sys/class/hidraw"):
    """The input devices belonging to a /dev/hidrawN, or none for another path."""
    name = os.path.basename(path or "")
    if not name.startswith("hidraw"):
        return []
    return sorted("/dev/input/" + os.path.basename(p)
                  for p in glob.glob(os.path.join(sysfs, name, "device/input/input*/event*")))


class Quiet:
    def __init__(self, log=print):
        self.log = log
        self.fds = []

    def hold(self, path):
        self.release()
        for node in event_nodes(path):
            fd = None
            try:
                fd = os.open(node, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
                fcntl.ioctl(fd, EVIOCGRAB, 1)
                self.fds.append(fd)
            except OSError as e:
                if fd is not None:
                    os.close(fd)
                self.log(f"cannot silence {node}: {e.strerror}; games may see the pad twice")
        if self.fds:
            self.log("the pad's own input device is silent while it is relayed")

    def release(self):
        for fd in self.fds:         # closing also ends the grab
            os.close(fd)
        self.fds = []
