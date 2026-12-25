# SPDX-License-Identifier: MIT
"""The relay. Everything else in this package serves this loop:

    source.py      the physical pad, read through SDL       -> PadState
    pacer.py       evens out the pace of the reports
    dualsense.py   PadState, through the pad's Profile      -> DualSense report
    uhid.py        the virtual DualSense that games read
    ... and rumble from the game back to the physical pad.

It sleeps until SDL has something. What games send, and the config tool
(remote.py), are looked at in between; that is rare traffic.

The virtual DualSense outlives the pad: unplugging, switching pads and changing
the mapping keep it, so a game never loses its controller. Only switching
between DualSense and DualSense Edge replaces it, because games tell them apart.
"""
import signal
import time

from . import config, control, dualsense, sdl
from .pacer import Pacer
from .remote import Remote
from .source import Source, eligible, init
from .state import PadState

WAIT_MS = 4           # longest sleep; also bounds how late a rumble change is applied
RETRY = 1.0           # seconds between attempts to open a pad
RATE_EVERY = 30.0     # seconds between report rates in the log
# As a service (exit_on_disconnect), leave when
UNPLUG_GRACE = 3.0    # the pad has been gone this long
NO_PAD_TIMEOUT = 5.0  # SDL has not seen a gamepad at all
FIND_TIMEOUT = 15.0   # it sees one, but it cannot be opened


class Bridge:
    def __init__(self, *, edge=False, want=None, log=print, ready=None, exit_on_disconnect=False,
                 config_path=config.CONFIG_PATH, control_path=control.DEFAULT_PATH):
        self.log = log
        self.ready = ready                # called with the pad's info when the first one is relayed
        self.force_edge = edge            # wins over the profile
        self.exit_on_disconnect = exit_on_disconnect
        self.cfg = config.load(config_path, warn=log)
        self.src = Source(want=want or self.cfg.want(), log=log)
        self.profile = config.Profile()
        self.packer = dualsense.Packer()
        self.pacer = Pacer()
        self.dev = None                   # the virtual DualSense, once there was a pad
        self.state = PadState()           # the pad's latest, for the config tool
        self.rumble = (0, 0)
        self.seen_outputs = set()
        self.running = True
        self.exit_code = 0
        self.next_try = 0.0
        self.pad_seen = self.rate_since = time.monotonic()
        self.reports = 0
        self.remote = Remote(self, control_path)

    def stop(self, *_):
        self.running = False

    def run(self):
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, self.stop)
        init()
        self.remote.listen()
        try:
            while self.running and not self._nothing_to_do():
                if not self.src.pad:
                    self._try_pad()
                for ev in sdl.events(self.pacer.wait_ms(time.monotonic(), WAIT_MS)):
                    self.remote.on_event(ev)
                    self._on_event(ev)
                if self.dev:
                    self._send(self.pacer.due(time.monotonic()))
                    self._read_outputs()
                    self._log_rate()
                self.remote.poll()
        finally:
            self.remote.close()
            self.src.close()
            if self.dev:
                self.dev.destroy()
            sdl.lib.SDL_Quit()
            self.log("stopped")
        return self.exit_code

    # -- pad to game --------------------------------------------------------

    def _on_event(self, ev):
        if ev.type == sdl.EV_GAMEPAD_ADDED:
            self.next_try = 0.0
        elif ev.which != self.src.id:
            pass
        elif ev.type == sdl.EV_GAMEPAD_UPDATE_COMPLETE:      # one per report of the pad
            self.state = self.src.read(ev.timestamp_ns)
            self._send(self.pacer.add(self.state, time.monotonic()))
        elif ev.type == sdl.EV_GAMEPAD_REMOVED:
            self.log("source disconnected")
            self._close_pad()

    def _send(self, state):
        if state and self.dev:
            self.dev.send_input(self.packer.pack(state))
            self.reports += 1

    def _log_rate(self):
        elapsed = time.monotonic() - self.rate_since
        if elapsed >= RATE_EVERY:
            self.log(f"{self.reports / elapsed:.0f} reports/s")
            self.reports, self.rate_since = 0, time.monotonic()

    # -- game to pad --------------------------------------------------------

    def _read_outputs(self):
        known = len(self.dev.unknown)
        for report in self.dev.poll():
            self._log_output(report)
            level = dualsense.rumble_from_output(report)
            if level is not None and level != self.rumble:
                self.rumble = level
                self.src.rumble(*level)
                self.log(f"rumble strong={level[0]} weak={level[1]}")
        if len(self.dev.unknown) != known:
            self.log("asked for feature reports we do not have: "
                     + " ".join(f"0x{n:02x}" for n in sorted(self.dev.unknown)))

    def _log_output(self, report):
        """Log each new kind of output report once (id, length, validity
        flags), so a game whose rumble does nothing shows what it sends."""
        kind = (len(report), report[:3], report[39:40])
        if kind not in self.seen_outputs and len(self.seen_outputs) < 32:
            self.seen_outputs.add(kind)
            self.log(f"output report: {report[:48].hex(' ')}")

    # -- which pad, which mapping -------------------------------------------

    def _try_pad(self):
        if time.monotonic() >= self.next_try:
            self.next_try = time.monotonic() + RETRY
            self.open_pad()

    def open_pad(self, only_id=None):
        if not self.src.open(only_id):
            return False
        self.use_profile(self.cfg.profile(*self.src.info[:2]))
        return True

    def _close_pad(self):
        """Let go of the pad, and of everything held down on it."""
        self.src.close()
        self.pacer.reset()
        self.state, self.rumble = PadState(), (0, 0)
        self._send(self.state)

    def switch_pad(self, jid):
        """Relay another pad. If it does not open, go back to the present one."""
        old = self.src.id
        self._close_pad()
        if self.open_pad(jid):
            self.src.want = self.src.info[:2]
            return True
        self.open_pad(old)
        return False

    def use_profile(self, profile):
        """Apply a mapping. Creates the virtual pad if there is none of the right
        kind; returns True if that replaced another one."""
        if self.force_edge:
            profile.target = "edge"
        replace = self.dev is not None and profile.edge != self.profile.edge
        self.profile = profile
        self.packer.set_profile(profile)
        if replace:
            self.log(f"target changes to {'Edge' if profile.edge else 'DualSense'}: re-creating")
            self.dev.destroy()
            self.dev = None
        if not self.dev:
            self._create_device()
        return replace

    def _create_device(self):
        vid, pid, _, serial = self.src.info
        edge = self.profile.edge
        self.dev = dualsense.create(f"{vid:04x}:{pid:04x}:{serial}:{int(edge)}",
                                    f"ns2ds5/{vid:04x}:{pid:04x}", edge=edge, on_ready=self._log_ready)
        self.log(f"target: virtual DualSense{' Edge' if edge else ''} {self.dev.uniq}")
        if self.ready:
            self.ready(self.src.info)
            self.ready = None

    def _log_ready(self, seconds):
        self.log("hidraw node not usable in time; continuing" if seconds is None else
                 f"hidraw ready after {seconds * 1000:.0f} ms")

    # -- as a service -------------------------------------------------------

    def _nothing_to_do(self):
        """udev starts the service for any joystick-class device, so it has to
        leave by itself: when the pad is unplugged, or none turns up."""
        now = time.monotonic()
        if self.src.pad or self.remote.clients or not self.exit_on_disconnect:
            self.pad_seen = now
            return False
        gone = now - self.pad_seen
        if self.dev:
            if gone < UNPLUG_GRACE:
                return False
            self.log("pad unplugged, exiting")
            return True
        if gone < NO_PAD_TIMEOUT:
            return False
        if not any(eligible(vid, pid, self.src.want) for _, vid, pid, _ in sdl.gamepads()):
            self.log("no supported gamepad found, exiting (a pad that is plugged in but "
                     "missing here is held by another program, e.g. Steam)")
            return True
        if gone < FIND_TIMEOUT:
            return False
        self.log("a pad is visible but cannot be opened -- another program holds it "
                 "(Steam: see docs/reference.md, 'One owner per USB pad')")
        self.exit_code = 3
        return True
