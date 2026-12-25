# SPDX-License-Identifier: MIT
"""ns2ds5 command line.

  ns2ds5 config              interactive setup: pick the pad, map buttons, test
  ns2ds5 run                 relay in the foreground until Ctrl+C
  ns2ds5 wrap -- CMD...      relay while CMD runs (Steam: ns2ds5 wrap -- %command%)
  ns2ds5 check               what is in the way: permissions, pads, Steam
  ns2ds5 selftest            create the virtual pad and verify the kernel adopts it
  ns2ds5 monitor             show what a game reads from a running relay
  ns2ds5 rumble              send a test rumble through a running relay
"""
import argparse
import glob
import os
import subprocess
import sys
import time

from . import __version__

STATE_DIR = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"),
                         "ns2ds5")


def _logger(path=None):
    fh = None
    if path:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fh = open(path, "a", buffering=1)

    def log(msg):
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        print(line, file=sys.stderr, flush=True)
        if fh:
            fh.write(line + "\n")
    return log


def _parse_id(text):
    vid, pid = text.split(":")
    return int(vid, 16), int(pid, 16)


# -- run --------------------------------------------------------------------

def cmd_run(a):
    from .bridge import Bridge
    log = _logger(a.log)
    ready_fd = a.ready_fd

    def ready(info):
        if ready_fd is not None:
            os.write(ready_fd, f"{info[0]:04x}:{info[1]:04x}\n".encode())
            os.close(ready_fd)

    log(f"ns2ds5 {__version__}")
    return Bridge(edge=a.edge, want=a.device, log=log, ready=ready,
                  exit_on_disconnect=a.exit_on_disconnect,
                  config_path=a.config, control_path=a.control or None).run()


# -- config -----------------------------------------------------------------

def cmd_config(a):
    from . import tui
    return tui.run(path=a.control, start_relay=not a.no_start)


# -- wrap -------------------------------------------------------------------

# What the relay inherits from a Steam launch and must not keep: the overlay
# preload, the runtime's library path (wrong SDL), and Steam's SDL device
# filters (which hide exactly the pad we want to read).
_DROP_PREFIXES = ("LD_", "SDL_", "STEAM_COMPAT_", "PRESSURE_VESSEL_")


def _relay_env():
    return {k: v for k, v in os.environ.items() if not k.startswith(_DROP_PREFIXES)}


def _append_list(env, key, item):
    cur = env.get(key, "")
    env[key] = f"{cur},{item}" if cur else item


def cmd_wrap(a):
    if not a.cmd:
        sys.exit("ns2ds5 wrap: nothing to run (usage: ns2ds5 wrap -- %command%)")
    log = _logger(os.path.join(STATE_DIR, "ns2ds5.log"))
    rfd, wfd = os.pipe()
    argv = [sys.executable, "-I", os.path.abspath(sys.argv[0]), "run",
            "--log", os.path.join(STATE_DIR, "ns2ds5.log"), "--ready-fd", str(wfd)]
    if a.edge:
        argv.append("--edge")
    if a.device:
        argv += ["--device", f"{a.device[0]:04x}:{a.device[1]:04x}"]
    relay = subprocess.Popen(argv, env=_relay_env(), pass_fds=(wfd,),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.close(wfd)

    # Give the relay a moment to find the pad, but never block the game on it:
    # a missing pad must not cost a launch.
    source_id = None
    import select
    if select.select([rfd], [], [], a.wait)[0]:
        source_id = os.read(rfd, 64).decode().strip() or None
    os.close(rfd)

    env = dict(os.environ)
    if source_id:
        # Hide the physical pad from the game so it sees one controller, the
        # DualSense. Both spellings: SDL3 renamed the hint, games use either.
        vid, pid = source_id.split(":")
        for key in ("SDL_GAMECONTROLLER_IGNORE_DEVICES", "SDL_JOYSTICK_IGNORE_DEVICES"):
            _append_list(env, key, f"0x{vid}/0x{pid}")
        log(f"wrap: relaying {source_id}, launching game")
    else:
        log("wrap: no pad bridged yet, launching game anyway (relay keeps looking)")

    try:
        game = subprocess.Popen(a.cmd, env=env)
        while True:
            try:
                rc = game.wait()
                break
            except KeyboardInterrupt:
                continue
    finally:
        relay.terminate()
        try:
            relay.wait(5)
        except subprocess.TimeoutExpired:
            relay.kill()
        log(f"wrap: game exited ({rc if 'rc' in locals() else '?'}), relay stopped")
    return rc


# -- check ------------------------------------------------------------------

def _usb_pads():
    from .source import SKIP_VENDORS
    found = []
    for d in glob.glob("/sys/bus/usb/devices/*/idVendor"):
        base = os.path.dirname(d)
        try:
            vid = int(open(d).read(), 16)
            pid = int(open(os.path.join(base, "idProduct")).read(), 16)
            prod = open(os.path.join(base, "product")).read().strip() \
                if os.path.exists(os.path.join(base, "product")) else ""
        except (OSError, ValueError):
            continue
        if vid in (0x057E, 0x045E, 0x2DC8, 0x0F0D, 0x28DE) and vid not in SKIP_VENDORS:
            found.append((vid, pid, prod))
    return found


def cmd_check(a):
    ok = True

    def line(good, text):
        nonlocal ok
        ok &= bool(good)
        print(f"  {'ok ' if good else 'NO '} {text}")

    print(f"ns2ds5 {__version__}")
    line(os.path.exists("/dev/uhid"), "/dev/uhid exists (uhid module loaded)")
    line(os.access("/dev/uhid", os.R_OK | os.W_OK),
         "/dev/uhid is writable by you (else: sudo ./install.sh)")
    try:
        from . import sdl
        line(True, f"SDL {sdl.version()} loaded")
    except OSError as e:
        line(False, str(e))
        return 1
    usb = _usb_pads()
    for vid, pid, prod in usb:
        print(f"      USB: {vid:04x}:{pid:04x} {prod}")
    from . import source
    source.init()
    time.sleep(0.5)
    seen = sdl.gamepads()
    for jid, vid, pid, name in seen:
        print(f"      SDL: {vid:04x}:{pid:04x} {name}{'' if source.eligible(vid, pid) else ' (skipped)'}")
    usable = [g for g in seen if source.eligible(g[1], g[2])]
    line(usable, "a bridgeable gamepad is visible to SDL")
    if usb and not usable:
        steam = subprocess.run(["pgrep", "-x", "steam"], capture_output=True).returncode == 0
        print("      a pad is on USB but SDL cannot open it -- another program holds it."
              + (" Steam is running; it claims Switch pads while Steam Input"
                 " uses them." if steam else ""))
    sdl.lib.SDL_Quit()
    return 0 if ok else 1


# -- selftest ---------------------------------------------------------------

def _find_hid(uniq):
    """sysfs dir of the hid device whose HID_UNIQ is ours, and its driver."""
    for ue in glob.glob("/sys/bus/hid/devices/*/uevent"):
        text = open(ue).read()
        if f"HID_UNIQ={uniq}" in text:
            d = os.path.dirname(ue)
            drv = os.path.basename(os.path.realpath(os.path.join(d, "driver"))) \
                if os.path.exists(os.path.join(d, "driver")) else None
            return d, drv
    return None, None


def cmd_selftest(a):
    from . import dualsense, hidraw, uhid
    from .state import PadState
    mac = dualsense.mac_for("selftest")
    uniq = dualsense.mac_str(mac)
    gate = {}
    try:
        dev = uhid.Device(name=dualsense.NAME_EDGE if a.edge else dualsense.NAME,
                          vendor=dualsense.VENDOR,
                          product=dualsense.PRODUCT_EDGE if a.edge else dualsense.PRODUCT,
                          descriptor=dualsense.DESCRIPTOR, features=dualsense.features(mac),
                          phys="ns2ds5/selftest", uniq=uniq,
                          before_first_feature=lambda: gate.update(took=hidraw.wait_ready(uniq)))
    except uhid.UHIDError as e:
        print(f"FAIL: {e}")
        return 1
    fails = 0
    try:
        deadline = time.monotonic() + 3
        hid_dir = drv = None
        while time.monotonic() < deadline:
            list(dev.poll())                 # answer the driver's feature reads
            hid_dir, drv = _find_hid(uniq)
            if drv:
                break
            time.sleep(0.02)
        for _ in range(50):                  # let probe finish and nodes appear
            list(dev.poll())
            time.sleep(0.02)

        def check(good, text):
            nonlocal fails
            fails += not good
            print(f"  {'ok ' if good else 'FAIL'} {text}")

        check(gate.get("took") is not None,
              "hidraw node usable before the driver could create evdev nodes"
              + (f" ({gate['took'] * 1000:.0f} ms)" if gate.get("took") is not None else ""))
        check(drv == "playstation", f"kernel bound hid-playstation (driver: {drv})")
        names = []
        if hid_dir:
            for n in glob.glob(os.path.join(hid_dir, "input", "input*", "name")):
                names.append(open(n).read().strip())
        check(any("Motion Sensors" in n for n in names), "motion sensor input node created")
        check(any("Touchpad" in n for n in names), "touchpad input node created")
        hidraw = glob.glob(os.path.join(hid_dir or "/nonexistent", "hidraw", "hidraw*"))
        node = f"/dev/{os.path.basename(hidraw[0])}" if hidraw else None
        check(node, f"hidraw node exists ({node})")
        if node:
            readable = os.access(node, os.R_OK)
            check(readable, f"{node} readable by you (Proton opens this)")
            if readable:
                fd = os.open(node, os.O_RDONLY | os.O_NONBLOCK)
                try:
                    s = PadState(buttons={"west"}, lx=1.0, gyro=(10.0, 0, 0), timestamp_ns=123456789)
                    sent = dualsense.Packer(edge=a.edge).pack(s)
                    got = b""
                    for _ in range(50):
                        dev.send_input(sent)
                        list(dev.poll())
                        try:
                            got = os.read(fd, 64)
                            break
                        except BlockingIOError:
                            time.sleep(0.01)
                    check(got[:12] == sent[:12] and got[16:18] == sent[16:18],
                          "input report round-trips through hidraw (Square, stick, gyro)")
                finally:
                    os.close(fd)
    finally:
        dev.destroy()
    print("PASS" if not fails else f"{fails} check(s) failed")
    return 1 if fails else 0


# -- monitor / rumble ---------------------------------------------------------

def _relay_hidraw():
    """/dev/hidrawN of a running relay's virtual pad (matched by HID_PHYS)."""
    for ue in glob.glob("/sys/bus/hid/devices/*/uevent"):
        if "HID_PHYS=ns2ds5/" in open(ue).read():
            nodes = glob.glob(os.path.join(os.path.dirname(ue), "hidraw", "hidraw*"))
            if nodes:
                return f"/dev/{os.path.basename(nodes[0])}"
    return None


_FACE = {0x10: "Square", 0x20: "Cross", 0x40: "Circle", 0x80: "Triangle"}
_B9 = {0x01: "L1", 0x02: "R1", 0x04: "L2", 0x08: "R2", 0x10: "Create", 0x20: "Options",
       0x40: "L3", 0x80: "R3"}
_B10 = {0x01: "PS", 0x02: "Touchpad", 0x04: "Mute", 0x10: "FN1", 0x20: "FN2",
        0x40: "LPaddle", 0x80: "RPaddle"}
_HATS = ["Up", "Up+Right", "Right", "Down+Right", "Down", "Down+Left", "Left", "Up+Left"]


def decode(report):
    """What a game would read from one input report, as text."""
    import struct
    from . import dualsense
    names = [n for m, n in _FACE.items() if report[8] & m]
    if (report[8] & 0x0F) < 8:
        names.append(_HATS[report[8] & 0x0F])
    names += [n for m, n in _B9.items() if report[9] & m]
    names += [n for m, n in _B10.items() if report[10] & m]
    gs, acs = dualsense.scales()
    gyro = [struct.unpack_from("<h", report, 16 + 2 * i)[0] / gs[i] for i in range(3)]
    acc = [struct.unpack_from("<h", report, 22 + 2 * i)[0] / acs[i] for i in range(3)]
    return (f"L({report[1]:3},{report[2]:3}) R({report[3]:3},{report[4]:3}) "
            f"L2 {report[5]:3} R2 {report[6]:3}  gyro {gyro[0]:7.1f} {gyro[1]:7.1f} {gyro[2]:7.1f} deg/s"
            f"  accel {acc[0]:5.2f} {acc[1]:5.2f} {acc[2]:5.2f} g  [{' '.join(names)}]")


def cmd_monitor(a):
    node = _relay_hidraw()
    if not node:
        print("no relay running (start one with: ns2ds5 run)")
        return 1
    print(f"reading {node} -- what a game sees. Ctrl+C to stop.")
    fd = os.open(node, os.O_RDONLY)
    last_line, n, t0, shown = None, 0, time.monotonic(), 0.0
    end = time.monotonic() + a.seconds if a.seconds else None
    try:
        while end is None or time.monotonic() < end:
            r = os.read(fd, 64)
            if len(r) < 64 or r[0] != 0x01:
                continue
            n += 1
            now = time.monotonic()
            line = decode(r)
            # Print changes, but at most ~10 lines/s so gyro noise stays readable.
            if line != last_line and now - shown >= 0.1:
                print(f"{n / (now - t0):5.0f}/s  {line}", flush=True)
                last_line, shown = line, now
    except KeyboardInterrupt:
        pass
    finally:
        os.close(fd)
    return 0


def cmd_rumble(a):
    """Send the virtual pad a DualSense rumble report, as a game would."""
    node = _relay_hidraw()
    if not node:
        print("no relay running (start one with: ns2ds5 run)")
        return 1
    def out(strong, weak, flag0=0x01):
        r = bytearray(48)
        r[0], r[1], r[3], r[4] = 0x02, flag0, weak, strong
        return bytes(r)
    fd = os.open(node, os.O_WRONLY)
    try:
        for strong, weak, label in ((200, 0, "strong motor"), (0, 200, "weak motor"), (255, 255, "both")):
            print(f"rumble: {label}")
            os.write(fd, out(strong, weak))
            time.sleep(a.seconds)
        os.write(fd, out(0, 0, flag0=0))      # Steam-style stop: no flags, zero motors
        print("rumble: stop")
    finally:
        os.close(fd)
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="ns2ds5", description="Any SDL gamepad as a virtual DualSense.")
    p.add_argument("--version", action="version", version=f"ns2ds5 {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    from .config import CONFIG_PATH
    from .control import DEFAULT_PATH

    def common(sp):
        sp.add_argument("--edge", action="store_true",
                        help="present a DualSense Edge (back buttons: GL/GR become paddles)")
        sp.add_argument("--device", type=_parse_id, metavar="VID:PID",
                        help="bridge this pad only (default: first non-Sony gamepad)")

    r = sub.add_parser("run", help="relay in the foreground")
    common(r)
    r.add_argument("--log", help="also append the log to this file")
    r.add_argument("--exit-on-disconnect", action="store_true",
                   help="exit when the pad is unplugged, fail if none can be opened (service mode)")
    r.add_argument("--config", default=CONFIG_PATH, help=f"profiles file (default {CONFIG_PATH})")
    r.add_argument("--control", default=DEFAULT_PATH,
                   help="control socket for `ns2ds5 config`; empty to disable")
    r.add_argument("--ready-fd", type=int, help=argparse.SUPPRESS)
    r.set_defaults(func=cmd_run)

    g = sub.add_parser("config", help="interactive setup: pick the pad, map buttons, test")
    g.add_argument("--control", default=DEFAULT_PATH, help="relay control socket")
    g.add_argument("--no-start", action="store_true", help="do not start a relay if none is running")
    g.set_defaults(func=cmd_config)

    w = sub.add_parser("wrap", help="relay while a command runs (Steam launch option)")
    common(w)
    w.add_argument("--wait", type=float, default=3.0, help="seconds to wait for the pad (default 3)")
    w.add_argument("cmd", nargs=argparse.REMAINDER)
    w.set_defaults(func=cmd_wrap)

    c = sub.add_parser("check", help="diagnose permissions and pads")
    c.set_defaults(func=cmd_check)

    s = sub.add_parser("selftest", help="verify the kernel adopts the virtual DualSense")
    s.add_argument("--edge", action="store_true")
    s.set_defaults(func=cmd_selftest)

    m = sub.add_parser("monitor", help="show what a game reads from the virtual pad")
    m.add_argument("--seconds", type=float, default=0, help="stop after this long (default: Ctrl+C)")
    m.set_defaults(func=cmd_monitor)

    u = sub.add_parser("rumble", help="send a test rumble through the virtual pad")
    u.add_argument("--seconds", type=float, default=1.0, help="per step (default 1)")
    u.set_defaults(func=cmd_rumble)

    a = p.parse_args(argv)
    if getattr(a, "cmd", None) and a.cmd[:1] == ["--"]:
        a.cmd = a.cmd[1:]
    return a.func(a)
