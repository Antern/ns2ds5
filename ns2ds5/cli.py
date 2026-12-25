# SPDX-License-Identifier: MIT
"""The ns2ds5 command: what can be typed, and where each command lives.
Modules are loaded by the command that needs them; most need no SDL."""
import argparse
import os
import sys
import time

from . import __version__, config, control


def _logger(path=None):
    """Prints lines with the time, and appends them to a file if one is given."""
    if path:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    file = open(path, "a", buffering=1) if path else None

    def log(msg):
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        print(line, file=sys.stderr, flush=True)
        if file:
            print(line, file=file)
    return log


def cmd_run(a):
    from .bridge import Bridge
    from .uhid import UHIDError
    log = _logger(a.log)

    def ready(info):
        if a.ready_fd is not None:
            try:
                os.write(a.ready_fd, config.pad_key(*info[:2]).encode())
            except BrokenPipeError:
                pass                 # wrap has stopped waiting; relay anyway
            os.close(a.ready_fd)

    log(f"ns2ds5 {__version__}")
    try:
        return Bridge(edge=a.edge, want=a.device, log=log, ready=ready,
                      exit_on_disconnect=a.exit_on_disconnect,
                      config_path=a.config, control_path=a.control).run()
    except UHIDError as e:
        log(f"cannot create the virtual pad: {e}")
        return 1


def cmd_config(a):
    from . import tui
    return tui.run(path=a.control, start_relay=not a.no_start)


def cmd_wrap(a):
    from . import wrap
    command = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not command:
        sys.exit("ns2ds5 wrap: nothing to run (usage: ns2ds5 wrap -- %command%)")
    options = ["--edge"] if a.edge else []
    if a.device:
        options += ["--device", config.pad_key(*a.device)]
    return wrap.run(command, options, a.wait, _logger(wrap.LOG))


def cmd_check(a):
    from . import diagnose
    return diagnose.check()


def cmd_selftest(a):
    from . import diagnose
    return diagnose.selftest(a.edge)


def cmd_monitor(a):
    from . import diagnose
    return diagnose.monitor(a.seconds)


def cmd_rumble(a):
    from . import diagnose
    return diagnose.rumble(a.seconds)


def _parser():
    p = argparse.ArgumentParser(prog="ns2ds5", description="Any SDL gamepad as a virtual DualSense.")
    p.add_argument("--version", action="version", version=f"ns2ds5 {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def command(name, func, text):
        c = sub.add_parser(name, help=text)
        c.set_defaults(func=func)
        return c

    def relay_options(c):
        c.add_argument("--edge", action="store_true",
                       help="present a DualSense Edge (back buttons: GL/GR become paddles)")
        c.add_argument("--device", type=config.parse_pad_key, metavar="VID:PID",
                       help="bridge this pad only (default: first non-Sony gamepad)")

    c = command("config", cmd_config, "interactive setup: pick the pad, map buttons, test")
    c.add_argument("--control", default=control.DEFAULT_PATH, help="relay control socket")
    c.add_argument("--no-start", action="store_true", help="do not start a relay if none is running")

    c = command("run", cmd_run, "relay in the foreground until Ctrl+C")
    relay_options(c)
    c.add_argument("--log", help="also append the log to this file")
    c.add_argument("--exit-on-disconnect", action="store_true",
                   help="exit when the pad is unplugged, fail if none can be opened (service mode)")
    c.add_argument("--config", default=config.CONFIG_PATH,
                   help=f"profiles file (default {config.CONFIG_PATH})")
    c.add_argument("--control", default=control.DEFAULT_PATH,
                   help="control socket for `ns2ds5 config`; empty to disable")
    c.add_argument("--ready-fd", type=int, help=argparse.SUPPRESS)

    c = command("wrap", cmd_wrap, "relay while a command runs (Steam launch option)")
    relay_options(c)
    c.add_argument("--wait", type=float, default=3.0, help="seconds to wait for the pad (default 3)")
    c.add_argument("cmd", nargs=argparse.REMAINDER)

    command("check", cmd_check, "diagnose permissions and pads")

    c = command("selftest", cmd_selftest, "verify the kernel adopts the virtual DualSense")
    c.add_argument("--edge", action="store_true")

    c = command("monitor", cmd_monitor, "show what a game reads from the virtual pad")
    c.add_argument("--seconds", type=float, default=0, help="stop after this long (default: Ctrl+C)")

    c = command("rumble", cmd_rumble, "send a test rumble through the virtual pad")
    c.add_argument("--seconds", type=float, default=1.0, help="per step (default 1)")
    return p


def main(argv=None):
    a = _parser().parse_args(argv)
    return a.func(a)
