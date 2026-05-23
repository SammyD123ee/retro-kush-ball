"""
batting.py  –  Batter: stance, swing timing, contact detection, hit-ball physics,
               and runner animation to first base.

Coordinates match field.py / pitching.py (+x→1B, -x→3B, +y→home, -y→outfield).

Usage: batter.arm() when pitch goes IN_FLIGHT; batter.swing() on B keydown;
batter.update(dt_ms, pitcher.ball_pos) each frame; batter.reset() with pitcher;
batter.dismiss_runner() when the next pitch begins.
"""

from __future__ import annotations

import math
from enum import Enum, auto
from typing import Optional, Tuple

import pygame

from play_ball import BattedBall

Vec2 = pygame.math.Vector2

# ── Tuning constants ──────────────────────────────────────────────────────────

SWING_WINDOW_MS = 150     # ms  — total duration of the live swing window
CONTACT_RADIUS  = 22      # px  — ball must be within this of the contact zone
HIT_SPEED       = 0.42    # px/ms — initial speed of a batted ball
HIT_DECEL       = 0.9985  # drag multiplier per ms (ball ~stops after ~280 px)
_STOP_SPEED     = 0.020   # px/ms — velocity threshold to freeze the ball
_RUN_MS         = 2000.0  # ms for the runner to travel from box to first base

# Fair-territory angle bounds (math convention: 0°=+x, 90°=screen-up).
# These are the exact directions of the 1B and 3B foul lines from home plate:
#   1B foul line: home(400,465)→first(505,360) = (+d,-d) → angle  45°
#   3B foul line: home(400,465)→third(295,360) = (-d,-d) → angle 135°
_FAIR_ANGLE_MIN = 45.0    # 1B foul line
_FAIR_ANGLE_MAX = 135.0   # 3B foul line
_FAIR_TOLERANCE = 0.5     # degrees — balls on or just inside the line → FAIR

# ── State enums ───────────────────────────────────────────────────────────────

class SwingState(Enum):
    IDLE     = auto()   # between pitches; no swing possible
    READY    = auto()   # pitch in flight; B key will open swing window
    SWINGING = auto()   # swing window open (0 – SWING_WINDOW_MS ms)
    DONE     = auto()   # result recorded; waiting for reset

class SwingResult(Enum):
    NONE   = auto()
    HIT    = auto()
    STRIKE = auto()
    FOUL   = auto()

class SwingType(Enum):
    CONTACT = auto()   # wide window (190 ms), singles-heavy
    REGULAR = auto()   # baseline window (130 ms)
    POWER   = auto()   # tight window (85 ms), power-heavy

# Timing window (ms) per swing type
_SWING_WINDOW: dict[SwingType, float] = {
    SwingType.CONTACT: 190.0,
    SwingType.REGULAR: 130.0,
    SwingType.POWER:    85.0,
}

# ── Batter ────────────────────────────────────────────────────────────────────

class Batter:
    """
    Batting stance, swing timing, contact detection, batted-ball physics,
    and runner animation from home plate to first base.

    Parameters
    ----------
    plate_pos      : (x, y) screen centre of home plate — must equal Pitcher.plate_pos.
    first_base_pos : (x, y) screen position of first base (renderer.first).
    handedness     : "R" (default) — batter stands in the left / 3B-side box.
    """

    # Box geometry mirrors field.py _draw_batters_box
    _BOX_GAP = 12
    _BOX_W   = 22
    _BOX_H   = 34

    def __init__(self,
                 plate_pos:      Tuple[int, int],
                 first_base_pos: Tuple[int, int],
                 handedness:     str = "R") -> None:
        self.plate_pos   = Vec2(plate_pos)
        self._first_base = Vec2(first_base_pos)
        self.handedness  = handedness

        self.state:  SwingState  = SwingState.IDLE
        self.result: SwingResult = SwingResult.NONE

        self._swing_type:      SwingType       = SwingType.REGULAR
        self._swing_window_ms: float           = _SWING_WINDOW[SwingType.REGULAR]
        self._swing_ms:        float           = 0.0
        self._contact_frac:    Optional[float] = None

        self._hit_pos:     Optional[Vec2]        = None
        self._hit_vel:     Optional[Vec2]        = None
        self.ball_in_play: Optional[BattedBall]  = None

    # ── Derived geometry ──────────────────────────────────────────────────────

    @property
    def box_pos(self) -> Tuple[int, int]:
        """Centre of the batter's box on the correct side of the plate."""
        sign = -1 if self.handedness == "R" else 1
        cx   = self.plate_pos.x + sign * (self._BOX_GAP + self._BOX_W // 2)
        cy   = self.plate_pos.y - self._BOX_H // 4
        return (round(cx), round(cy))

    @property
    def contact_zone(self) -> Vec2:
        """Point where the bat sweeps — just in front of the plate centre."""
        return Vec2(self.plate_pos.x, self.plate_pos.y - 8)

    # ── Read-only state ───────────────────────────────────────────────────────

    @property
    def swing_progress(self) -> float:
        return min(1.0, self._swing_ms / self._swing_window_ms)

    @property
    def swing_type(self) -> SwingType:
        """The swing type used for the current (or most recent) swing."""
        return self._swing_type

    @property
    def hit_ball_pos(self) -> Optional[Tuple[int, int]]:
        if self._hit_pos is None:
            return None
        return (round(self._hit_pos.x), round(self._hit_pos.y))

    # ── Public API ────────────────────────────────────────────────────────────

    def arm(self) -> None:
        """Mark batter ready to swing.  Call once when pitch enters IN_FLIGHT."""
        if self.state == SwingState.IDLE:
            self.state = SwingState.READY

    def swing(self, swing_type: SwingType = SwingType.REGULAR) -> None:
        """Open the swing window for the given swing type.  No-op unless READY."""
        if self.state == SwingState.READY:
            self._swing_type      = swing_type
            self._swing_window_ms = _SWING_WINDOW[swing_type]
            self.state            = SwingState.SWINGING
            self._swing_ms        = 0.0

    def dismiss_runner(self) -> None:
        pass

    def update(self, dt_ms: float, ball_pos: Optional[Tuple[int, int]]) -> None:
        """Advance the batter + runner simulation one frame."""

        # ── Swing state machine ───────────────────────────────────────────────
        if self.state == SwingState.SWINGING:
            self._swing_ms += dt_ms

            if self._contact_frac is None and ball_pos is not None:
                if Vec2(ball_pos).distance_to(self.contact_zone) <= CONTACT_RADIUS:
                    self._contact_frac = self._swing_ms / SWING_WINDOW_MS
                    self._resolve_contact(Vec2(ball_pos))
                    return

            if self._swing_ms >= self._swing_window_ms:
                self.result = SwingResult.STRIKE
                self.state  = SwingState.DONE

        # ── Batted ball with exponential drag ─────────────────────────────────
        if self._hit_pos is not None and self._hit_vel is not None:
            self._hit_pos += self._hit_vel * dt_ms
            self._hit_vel *= HIT_DECEL ** dt_ms
            if self._hit_vel.length() < _STOP_SPEED:
                self._hit_vel = None

    def reset(self) -> None:
        self.state         = SwingState.IDLE
        self.result        = SwingResult.NONE
        self._swing_ms     = 0.0
        self._contact_frac = None
        self._hit_pos      = None
        self._hit_vel      = None
        print(f"[BALL] Batter.reset: {self.ball_in_play!r} -> None")
        self.ball_in_play  = None

    # ── Internal ──────────────────────────────────────────────────────────────

    def _resolve_contact(self, ball: Vec2) -> None:
        """
        Compute HIT vs FOUL and launch the batted ball.

        Direction formula: Vec2(cos a, −sin a), so 0°=+x, 90°=screen-up(−y).

        Foul-line geometry (verified from field.py coordinates):
            1B foul line: home→first = (+d,−d) → 45°
            3B foul line: home→third = (−d,−d) → 135°
            Fair territory = 45° ≤ angle ≤ 135°  (90° wedge toward outfield)

        angle = 155° − 130° × t          (symmetric: t=0.5 → 90° = straight CF)

            t = 0.00  →  155°   foul-left   (past 3B line)
            t = 0.15  →  135°   on the 3B / LF foul line  ← fair boundary
            t = 0.50  →   90°   straight to CF
            t = 0.85  →   45°   on the 1B / RF foul line  ← fair boundary
            t = 1.00  →   25°   foul-right  (past 1B line)

        Fair window ≈ 69 % of the swing window (t ∈ [0.154, 0.846]).
        """
        t         = self._contact_frac
        angle_deg = 155.0 - 130.0 * t
        angle_rad = math.radians(angle_deg)
        direction = Vec2(math.cos(angle_rad), -math.sin(angle_rad))

        # Coordinate system: Vec2(cos a, −sin a) → 0°=+x, 90°=screen-up (−y). ✓
        # Boundary uses tolerance so balls right on the foul line are called FAIR.
        is_foul = not (
            _FAIR_ANGLE_MIN - _FAIR_TOLERANCE
            <= angle_deg <=
            _FAIR_ANGLE_MAX + _FAIR_TOLERANCE
        )
        self.result = SwingResult.FOUL if is_foul else SwingResult.HIT
        self.state  = SwingState.DONE

        # Launch from plate_pos (same origin as the drawn foul lines) so that the
        # visual trajectory and the angular fair/foul classification always agree.
        # contact_zone is 8 px above plate; starting from there creates a parallel
        # offset that makes classified-FOUL balls appear fair for ~300 px of flight.
        self._hit_pos = Vec2(self.plate_pos)
        self._hit_vel = direction * HIT_SPEED

        if self.result == SwingResult.HIT:
            print(f"[BALL] _resolve_contact: {self.ball_in_play!r} -> <new BattedBall>")
            self.ball_in_play = BattedBall()
            self.ball_in_play.launch(
                self._swing_type.name, t, angle_deg,
                (round(self.plate_pos.x), round(self.plate_pos.y)),
            )
