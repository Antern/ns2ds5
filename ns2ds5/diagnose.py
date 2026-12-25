# SPDX-License-Identifier: MIT
"""Commands for finding out what is wrong: check, selftest, monitor, rumble."""
import glob
import os
import subprocess
import time

from . import __version__, dualsense, hidraw, uhid
from .config import TARGET_LABELS, Profile, pad_key
from .state import PadState

# USB makers of pads worth mentioning when SDL does not list one:
# Nintendo, Microsoft, 8BitDo, Hori, Valve.
PAD_MAKERS = (0x057E, 0x045E, 0x2DC8, 0x0F0D, 0x28DE)


class Report:
    """Prints one line per check and counts the failures."""

    def __init__(self):
        self.failed = 0

    def __call__(self, good, text):
        self.failed += not good
        print(f"  {'ok  ' if good else 'FAIL'} {text}")


# -- check: is everything in place? -------------------------------------------

def _usb_pads():
    """[(vid, pid, name)] of pads plugged in, whether SDL can use them or not."""
    def read(device, name):
        try:
            with open(f"{device}/{name}") as f:
                return f.read().strip()
        except OSError:
            return ""
    found = []
    for device in glob.glob("/sys/bus/usb/devices/*"):
        vid, pid = read(device, "idVendor"), read(device, "idProduct")
        if vid and pid and int(vid, 16) in PAD_MAKERS:
            found.append((int(vid, 16), int(pid, 16), read(device, "product")))
    return found


def check():
    report = Report()
    print(f"ns2ds5 {__version__}")
    report(os.path.exists(uhid.PATH), f"{uhid.PATH} exists (uhid module loaded)")
    report(os.access(uhid.PATH, os.R_OK | os.W_OK),
           f"{uhid.PATH} is writable by you (else: sudo ./install.sh)")
    try:
        from . import sdl, source
    except OSError as e:
        report(False, str(e))
        return 1
    report(True, f"SDL {sdl.version()} loaded")
    usb = _usb_pads()
    for vid, pid, name in usb:
        print(f"       USB: {pad_key(vid, pid)} {name}")
    source.init()
    time.sleep(0.5)
    usable = False
    for _, vid, pid, name in sdl.gamepads():
        good = source.eligible(vid, pid)
        usable = usable or good
        print(f"       SDL: {pad_key(vid, pid)} {name}{'' if good else ' (skipped)'}")
    sdl.lib.SDL_Quit()
    report(usable, "a bridgeable gamepad is visible to SDL")
    if usb and not usable:
        print("       a pad is on USB but SDL cannot open it -- another program holds it.")
        if subprocess.run(["pgrep", "-x", "steam"], capture_output=True).returncode == 0:
            print("       Steam is running; it claims Switch pads while Steam Input uses them.")
    return 1 if report.failed else 0


# -- selftest: does the kernel take our pad for a DualSense? ------------------

def selftest(edge=False):
    took = []
    try:
        dev = dualsense.create("selftest", "ns2ds5/selftest", edge=edge, on_ready=took.append)
    except uhid.UHIDError as e:
        print(f"FAIL: {e}")
        return 1
    report = Report()
    try:
        _serve(dev, 5, until=lambda: took)       # the driver starts to probe it
        _serve(dev, 1)                           # and creates the other nodes
        _check_device(report, hidraw.find(f"HID_UNIQ={dev.uniq}"), took)
        _check_round_trip(report, dev, edge)
    finally:
        dev.destroy()
    print(f"{report.failed} check(s) failed" if report.failed else "PASS")
    return 1 if report.failed else 0


def _serve(dev, seconds, until=lambda: False):
    """Answer the kernel's requests for a while."""
    end = time.monotonic() + seconds
    while time.monotonic() < end and not until():
        for _ in dev.poll():
            pass
        time.sleep(0.01)


def _check_device(report, device, took):
    seconds = took[0] if took else None
    report(seconds is not None, "hidraw node usable before the driver could create evdev nodes"
           + (f" ({seconds * 1000:.0f} ms)" if seconds is not None else ""))
    driver = os.path.basename(os.path.realpath(f"{device}/driver"))
    report(driver == "playstation", f"kernel bound hid-playstation (driver: {driver})")
    names = []
    for path in glob.glob(f"{device}/input/input*/name"):
        with open(path) as f:
            names.append(f.read())
    report(any("Motion Sensors" in n for n in names), "motion sensor input node created")
    report(any("Touchpad" in n for n in names), "touchpad input node created")


def _check_round_trip(report, dev, edge):
    """Read a report back as Proton would."""
    node = hidraw.node(hidraw.find(f"HID_UNIQ={dev.uniq}"))
    report(node and os.access(node, os.R_OK), f"hidraw node is readable by you ({node})")
    if not node or not os.access(node, os.R_OK):
        return
    state = PadState(buttons={"west"}, lx=1.0, gyro=(10.0, 0, 0), timestamp_ns=123456789)
    sent = dualsense.Packer(Profile(target="edge" if edge else "dualsense")).pack(state)
    fd = os.open(node, os.O_RDONLY | os.O_NONBLOCK)
    try:
        dev.send_input(sent)
        _serve(dev, 0.1)
        got = os.read(fd, 64)
    except BlockingIOError:
        got = b""
    finally:
        os.close(fd)
    report(got == sent, "input report round-trips through hidraw (Square, stick, gyro)")


# -- monitor and rumble: a game's side of a running relay ---------------------

def _relay_node():
    node = hidraw.node(hidraw.find(hidraw.OURS))
    if not node:
        print("no relay running (start one with: ns2ds5 run)")
    return node


def _describe(r):
    lx, ly, rx, ry, l2, r2 = r["axes"]
    return (f"L({lx:5.2f},{ly:5.2f}) R({rx:5.2f},{ry:5.2f}) L2 {l2:4.2f} R2 {r2:4.2f}"
            "  gyro {:7.1f} {:7.1f} {:7.1f} deg/s".format(*r["gyro"])
            + "  accel {:5.2f} {:5.2f} {:5.2f} g".format(*r["accel"])
            + f"  [{', '.join(TARGET_LABELS[c] for c in r['controls'])}]")


def monitor(seconds=0):
    """Print what a game reads, until Ctrl+C or for some seconds."""
    node = _relay_node()
    if not node:
        return 1
    print(f"reading {node} -- what a game sees. Ctrl+C to stop.")
    start = shown = time.monotonic()
    count, last = 0, None
    with open(node, "rb", buffering=0) as f:
        try:
            while not seconds or time.monotonic() - start < seconds:
                report = dualsense.unpack(f.read(dualsense.REPORT_LEN))
                if not report:
                    continue
                count += 1
                now, line = time.monotonic(), _describe(report)
                # Print changes, but at most ~10 lines/s so gyro noise stays readable.
                if line != last and now - shown >= 0.1:
                    print(f"{count / (now - start):5.0f}/s  {line}", flush=True)
                    last, shown = line, now
        except KeyboardInterrupt:
            pass
    return 0


def rumble(seconds=1.0):
    """Run each motor in turn, then both, as a game would ask for it."""
    node = _relay_node()
    if not node:
        return 1
    with open(node, "wb", buffering=0) as f:
        try:
            for label, levels in (("strong motor", (200, 0)), ("weak motor", (0, 200)), ("both", (255, 255))):
                print(f"rumble: {label}")
                f.write(dualsense.rumble_report(*levels))
                time.sleep(seconds)
        finally:
            f.write(dualsense.rumble_report(0, 0))
            print("rumble: stop")
    return 0
