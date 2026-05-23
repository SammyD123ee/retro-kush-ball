"""
count.py  –  At-bat ball/strike count tracker.

Rules implemented:
    • 4 balls  → WALK
    • 3 strikes → STRIKEOUT
    • Foul ball with < 2 strikes  → counts as strike
    • Foul ball with 2 strikes    → no change (cannot strike out on a foul)
    • Fair contact                → IN_PLAY

Usage:
    at_bat = AtBat()
    at_bat.add_ball()          # called pitch outside zone
    at_bat.add_strike()        # swinging miss or called strike
    at_bat.add_foul()          # foul ball (2-strike foul is a no-op)
    at_bat.register_in_play()  # fair contact
    at_bat.reset()             # start fresh
    at_bat.display_string()    # → "2-1"
"""

from __future__ import annotations

from enum import Enum, auto


class AtBatState(Enum):
    ACTIVE    = auto()   # at-bat in progress
    STRIKEOUT = auto()   # 3 strikes recorded
    WALK      = auto()   # 4 balls recorded
    IN_PLAY   = auto()   # fair contact made


class AtBat:
    """
    Tracks balls, strikes, and the outcome state for a single at-bat.

    All mutating methods are no-ops once the at-bat has ended
    (state != ACTIVE), so callers do not need to guard against
    double-counting.
    """

    def __init__(self) -> None:
        self.balls:   int         = 0
        self.strikes: int         = 0
        self.state:   AtBatState  = AtBatState.ACTIVE

    # ── Public API ────────────────────────────────────────────────────────────

    def add_ball(self) -> None:
        """Increment the ball count; 4 balls → WALK."""
        if self.state != AtBatState.ACTIVE:
            return
        self.balls += 1
        if self.balls >= 4:
            print(f"[STATE] {self.state.name} -> WALK  (add_ball)")
            self.state = AtBatState.WALK

    def add_strike(self) -> None:
        """Increment the strike count; 3 strikes → STRIKEOUT."""
        if self.state != AtBatState.ACTIVE:
            return
        self.strikes += 1
        if self.strikes >= 3:
            print(f"[STATE] {self.state.name} -> STRIKEOUT  (add_strike)")
            self.state = AtBatState.STRIKEOUT

    def add_foul(self) -> None:
        """
        Record a foul ball.

        Counts as a strike only when fewer than 2 strikes are recorded —
        a batter cannot strike out on a foul ball.
        """
        if self.state != AtBatState.ACTIVE:
            return
        if self.strikes < 2:
            self.add_strike()

    def register_in_play(self) -> None:
        """Mark fair contact; transitions state to IN_PLAY."""
        if self.state == AtBatState.ACTIVE:
            print(f"[STATE] {self.state.name} -> IN_PLAY  (register_in_play)")
            self.state = AtBatState.IN_PLAY

    def reset(self) -> None:
        """Return to 0-0 ACTIVE for the next at-bat."""
        print(f"[STATE] {self.state.name} -> ACTIVE  (reset)")
        self.balls   = 0
        self.strikes = 0
        self.state   = AtBatState.ACTIVE

    def display_string(self) -> str:
        """Returns 'balls-strikes', e.g. '2-1'."""
        return f"{self.balls}-{self.strikes}"
