"""Pushing through a free side edge of the desktop to change Space.

The left and right edges of the desktop that lead to no machine are walls macOS clamps the
pointer to. A push against one builds pressure the way a crossing push does, against the same
`resistance_px` and with the same decay, ticking at each quarter, and at breakthrough the bridge
presses Control and the arrow toward that edge, macOS's own shortcut for the Space beside this one.
A window dragged along goes with it. Pure: no Quartz, so the tests need none.
"""

from crossing import DECAY_PX_PER_SECOND, EDGE_TOLERANCE

# A Space takes about this long to slide in; a push carried on through it starts again after.
SETTLE_S = 0.45


class Step:
    """What one event did: `pressure` from 0 to 1, `tick` when a new quarter was reached,
    `switch` ("left" or "right") at breakthrough."""

    __slots__ = ("pressure", "tick", "switch")

    def __init__(self, pressure=0.0, tick=False, switch=None):
        self.pressure, self.tick, self.switch = pressure, tick, switch


NOTHING = Step()


class SpacePush:
    def __init__(self, resistance_px):
        self.resistance_px = resistance_px
        self._settle_until = 0.0
        self.reset()

    def reset(self):
        self.pressure = 0.0
        self._edge = None
        self._quarter = 0
        self._last_at = None

    def feed(self, x, dx, bounds, now):
        if self.resistance_px <= 0 or now < self._settle_until:
            self.reset()
            return NOTHING
        left, _top, right, _bottom = bounds
        if x <= left + EDGE_TOLERANCE:
            edge, outward = "left", -dx
        elif x >= right - 1 - EDGE_TOLERANCE:
            edge, outward = "right", dx
        else:
            self.reset()
            return NOTHING
        if edge != self._edge:
            self.reset()
            self._edge = edge
        if self._last_at is not None:
            self.pressure = max(0.0, self.pressure - DECAY_PX_PER_SECOND * max(0.0, now - self._last_at))
        self._last_at = now
        self.pressure = max(0.0, self.pressure + outward)
        if outward > 0 and self.pressure >= self.resistance_px:
            self.reset()
            self._settle_until = now + SETTLE_S
            return Step(pressure=1.0, switch=edge)
        quarter = min(3, int(4 * self.pressure / self.resistance_px))
        tick = quarter > self._quarter
        self._quarter = max(self._quarter, quarter)
        return Step(pressure=min(1.0, self.pressure / self.resistance_px), tick=tick)
