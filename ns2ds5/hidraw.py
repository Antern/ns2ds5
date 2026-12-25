# SPDX-License-Identifier: MIT
"""Finding our virtual pad's hidraw node, and waiting until it is usable.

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


def node_for(uniq):
    """/dev/hidrawN of the hid device whose HID_UNIQ is uniq, or None."""
    for ue in glob.glob("/sys/bus/hid/devices/*/uevent"):
        try:
            if f"HID_UNIQ={uniq}\n" not in open(ue).read():
                continue
        except OSError:
            continue
        nodes = glob.glob(os.path.join(os.path.dirname(ue), "hidraw", "hidraw*"))
        if nodes:
            return f"/dev/{os.path.basename(nodes[0])}"
    return None


def _udev_done(node):
    """udev has finished processing the node: its database entry exists.
    (Written at the end of rule processing, after the uaccess ACL.)"""
    try:
        st = os.stat(node)
    except OSError:
        return False
    return os.path.exists(f"/run/udev/data/c{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}")


def wait_ready(uniq, timeout=2.0, settle=0.05, log=None):
    """Block until our hidraw node is readable and writable by us and udev is
    done with it, or until timeout. Returns how long it took (seconds) or None
    on timeout -- the caller carries on either way; a late start beats none."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        node = node_for(uniq)
        if node and os.access(node, os.R_OK | os.W_OK) and _udev_done(node):
            time.sleep(settle)       # let inotify watchers see the ACL change
            return time.monotonic() - t0
        time.sleep(0.005)
    if log:
        log(f"hidraw node for {uniq} not usable after {timeout:.0f}s; continuing")
    return None
