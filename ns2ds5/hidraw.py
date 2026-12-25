# SPDX-License-Identifier: MIT
"""Finding HID devices and their nodes in sysfs, and waiting until our own is usable.

Why wait: Steam (and any SDL program) picks a DualSense up through SDL. SDL's
DualSense driver needs the raw HID node; if that is not usable yet, SDL takes
the generic evdev joystick instead and keeps it -- a "PS5 Controller" without
the DualSense driver, so no proper rumble, LEDs or gyro through Steam. A new
hidraw node starts out root-only; udev's uaccess rule grants the seat user an
ACL a moment later, while the evdev nodes are usable at once. Which one SDL
sees first was down to timing.

hid-playstation creates the hidraw node, then reads feature reports from us,
and creates the evdev nodes only after those succeed. So the relay answers
nothing until the hidraw node is fully set up; then the evdev nodes can only
appear after it, and SDL finds the raw node ready first every time.
"""
import glob
import os
import time

OURS = "HID_PHYS=ns2ds5/"        # how to find the pad of a running relay


def find(prefix):
    """The sysfs directory of the HID device with a uevent line that starts with
    prefix, such as "HID_UNIQ=...", or None."""
    for path in glob.glob("/sys/bus/hid/devices/*/uevent"):
        try:
            with open(path) as f:
                if any(line.startswith(prefix) for line in f):
                    return os.path.dirname(path)
        except OSError:
            continue             # unplugged just now
    return None


def node(device):
    """/dev/hidrawN of a HID device's sysfs directory, or None."""
    found = glob.glob(f"{device}/hidraw/hidraw*") if device else []
    return "/dev/" + os.path.basename(found[0]) if found else None


def event_nodes(device):
    """/dev/input/event* of a HID device's sysfs directory."""
    return sorted("/dev/input/" + os.path.basename(path)
                  for path in glob.glob(f"{device}/input/input*/event*"))


def _udev_done(path):
    """udev has finished processing the node: its database entry exists.
    (Written at the end of rule processing, after the uaccess ACL.)"""
    try:
        number = os.stat(path).st_rdev
    except FileNotFoundError:
        return False
    return os.path.exists(f"/run/udev/data/c{os.major(number)}:{os.minor(number)}")


def wait_ready(uniq, timeout=2.0, settle=0.05):
    """Block until the hidraw node of the device with this HID_UNIQ is usable by
    us and udev is done with it. Returns the seconds it took, or None on timeout:
    carry on then too, a late start beats none."""
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        path = node(find(f"HID_UNIQ={uniq}"))
        if path and os.access(path, os.R_OK | os.W_OK) and _udev_done(path):
            time.sleep(settle)       # let inotify watchers see the ACL change
            return time.monotonic() - start
        time.sleep(0.005)
    return None
