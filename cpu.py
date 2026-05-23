"""
cpu.py  –  CPU pitcher and batter AI.

Both classes start with enabled = False and are no-ops until enabled.
CPUPitcher.update() returns True the frame it calls begin_windup() —
caller should then invoke batter.dismiss_runner().
"""

from __future__ import annotations
import random

from pitching import Pitcher, PitchState
from batting  import Batter,  SwingState

_PITCH_POOL = ("FASTBALL", "CURVE", "CHANGEUP")


class CPUPitcher:
    """Picks a random pitch type and calls begin_windup() after a delay."""

    def __init__(self, pitcher: Pitcher) -> None:
        self._pitcher   = pitcher
        self.enabled    = False
        self._delay_ms  = 0.0
        self._triggered = False   # True after windup called; reset when pitch is live

    def reset(self) -> None:
        """Call at the start of each at-bat."""
        self._delay_ms  = 1200.0
        self._triggered = False

    def update(self, dt_ms: float) -> bool:
        """Advance one frame. Returns True the frame begin_windup() fires."""
        if not self.enabled:
            return False
        p = self._pitcher
        if p.state != PitchState.IDLE:
            self._triggered = False   # arm for the next IDLE window
            return False
        if self._triggered:
            return False
        self._delay_ms -= dt_ms
        if self._delay_ms <= 0:
            self._triggered = True
            p.select_pitch(random.choice(_PITCH_POOL))
            p.begin_windup()
            self._delay_ms = 1200.0   # delay before the next pitch
            return True
        return False


class CPUBatter:
    """
    Swings at ~60 % of pitches; timing is randomised so batting.py
    produces a natural mix of hits, fouls, and whiffs.
    """

    _SWING_CHANCE = 0.50
    _SWING_EARLY  = 80.0    # ms into flight — earliest swing trigger
    _SWING_LATE   = 450.0   # ms into flight — latest  swing trigger

    def __init__(self, batter: Batter, pitcher: Pitcher) -> None:
        self._batter     = batter
        self._pitcher    = pitcher
        self.enabled     = False
        self._armed      = False
        self._will_swing = False
        self._swing_at   = 0.0
        self._elapsed    = 0.0

    def reset(self) -> None:
        """Call at the start of each at-bat."""
        self._armed      = False
        self._will_swing = False
        self._swing_at   = 0.0
        self._elapsed    = 0.0

    def update(self, dt_ms: float) -> None:
        if not self.enabled:
            return
        p, b = self._pitcher, self._batter
        if p.state == PitchState.IN_FLIGHT:
            if not self._armed:
                self._armed      = True
                self._elapsed    = 0.0
                self._will_swing = random.random() < self._SWING_CHANCE
                if self._will_swing:
                    self._swing_at = random.uniform(self._SWING_EARLY,
                                                    self._SWING_LATE)
            if self._will_swing and b.state == SwingState.READY:
                self._elapsed += dt_ms
                if self._elapsed >= self._swing_at:
                    b.swing()
        elif p.state == PitchState.IDLE:
            self._armed = False
