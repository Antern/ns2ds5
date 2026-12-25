# SPDX-License-Identifier: MIT
"""Makes the reports of a pad as steady as those of a real DualSense.

Pace: a DualSense sends 250 reports a second over USB, some pads send 1000. We
send about 250, except that button changes never wait and are never dropped.
Gyro and accelerometer are averaged in between, so a turn keeps its full angle.

D-pad: a press lasts at least SHORTEST; longer ones are not touched and end
without delay. An 8BitDo Ultimate 2 was seen reporting taps of 2 to 14 ms, which
a game that looks once per frame misses, and presses that broke off after 5 ms
and came back 17 ms later, which it counts twice.
"""
import dataclasses

# A little under 4 ms, or a pad that itself sends every 4 ms would lose the
# reports that arrive slightly early.
INTERVAL = 0.0035
SHORTEST = 0.025         # longer than a frame at 60 fps
OPPOSITE = {"up": "down", "down": "up", "left": "right", "right": "left"}


def _mean(rows):
    return tuple(sum(column) / len(rows) for column in zip(*rows))


class Pacer:
    def __init__(self, interval=INTERVAL, shortest=SHORTEST):
        self.interval, self.shortest = interval, shortest
        self.reset()

    def reset(self):
        self.sent_at = float("-inf")
        self.sent = None                # the buttons as last sent
        self.state = None               # the pad's newest state
        self.fresh = False              # it has not been sent yet
        self.since = {}                 # d-pad direction -> when it went down
        self.gyro, self.accel = [], []

    def add(self, state, now):
        """Take a report of the pad. Returns the state to send now, or None."""
        self.state = dataclasses.replace(state, buttons=set(state.buttons))
        self.fresh = True
        self.gyro.append(state.gyro)
        self.accel.append(state.accel)
        for d in OPPOSITE:
            if d in state.buttons:
                self.since.setdefault(d, now)
        return self.due(now)

    def due(self, now):
        """What has to be sent by now, if anything. Called without a report too:
        a pad that only reports changes would leave a stick where it was just
        before, and a released direction has to end."""
        if not self.state:
            return None
        buttons = self._buttons(now)
        if buttons == self.sent and not (self.fresh and now - self.sent_at >= self.interval):
            return None
        out = dataclasses.replace(self.state, buttons=buttons)
        if self.gyro:
            out.gyro, out.accel = _mean(self.gyro), _mean(self.accel)
        self.sent_at, self.sent, self.fresh = now, buttons, False
        self.gyro, self.accel = [], []
        return out

    def wait_ms(self, now, longest):
        """How long the relay may sleep, in whole milliseconds."""
        if not self.fresh:
            return longest
        return max(1, min(longest, round((self.sent_at + self.interval - now) * 1000)))

    def _buttons(self, now):
        """The pad's buttons, with directions that were down too briefly."""
        down = self.state.buttons
        for d, since in list(self.since.items()):
            if d not in down and (now - since >= self.shortest or OPPOSITE[d] in down):
                del self.since[d]
        return down | set(self.since)
