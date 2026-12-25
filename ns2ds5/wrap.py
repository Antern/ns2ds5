# SPDX-License-Identifier: MIT
"""`ns2ds5 wrap -- COMMAND`: relay only while one game runs. For Steam launch
options, as an alternative to the service: ns2ds5 wrap -- %command%"""
import os
import select
import subprocess
import sys

LOG = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"),
                   "ns2ds5", "ns2ds5.log")

# What the relay inherits from a Steam launch and must not keep: the overlay
# preload, the runtime's library path (wrong SDL), and Steam's SDL device
# filters (which hide exactly the pad we want to read).
DROP = ("LD_", "SDL_", "STEAM_COMPAT_", "PRESSURE_VESSEL_")
# How to hide a pad from a game. SDL3 renamed the first; games use either.
IGNORE = ("SDL_GAMECONTROLLER_IGNORE_DEVICES", "SDL_JOYSTICK_IGNORE_DEVICES")


def _start_relay(options, wait):
    """Returns the relay's process, and the pad it found as "vid:pid" or "". The
    wait is limited: a missing pad must not cost a launch."""
    read_end, write_end = os.pipe()
    relay = subprocess.Popen(
        [sys.executable, "-I", os.path.abspath(sys.argv[0]), "run", *options,
         "--log", LOG, "--ready-fd", str(write_end)],
        env={k: v for k, v in os.environ.items() if not k.startswith(DROP)},
        pass_fds=[write_end], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.close(write_end)
    ready = select.select([read_end], [], [], wait)[0]
    pad = os.read(read_end, 64).decode().strip() if ready else ""
    os.close(read_end)
    return relay, pad


def _game_env(pad):
    """The game must see one controller, the DualSense, so hide the real pad."""
    env = dict(os.environ)
    if pad:
        vid, pid = pad.split(":")
        for key in IGNORE:
            env[key] = ",".join(filter(None, (env.get(key), f"0x{vid}/0x{pid}")))
    return env


def _wait(process):
    """Ctrl+C is for the game to handle; we leave after it."""
    while True:
        try:
            return process.wait()
        except KeyboardInterrupt:
            pass


def run(command, options, wait, log):
    """Returns the game's exit code. options: arguments for `ns2ds5 run`."""
    relay, pad = _start_relay(options, wait)
    log(f"wrap: relaying {pad}, launching game" if pad else
        "wrap: no pad bridged yet, launching game anyway (relay keeps looking)")
    try:
        code = _wait(subprocess.Popen(command, env=_game_env(pad)))
        log(f"wrap: game exited ({code})")
        return code
    finally:
        relay.terminate()
        try:
            relay.wait(5)
        except subprocess.TimeoutExpired:
            relay.kill()
