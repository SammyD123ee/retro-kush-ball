"""
pitching.py  –  Pitch selection, wind-up state machine, and ball trajectory.

Coordinate conventions (match field.py)
----------------------------------------
    +x  →  toward first base  (screen-right)
    -x  →  toward third base  (screen-left)
    +y  →  toward home plate  (screen-down)
    -y  →  toward outfield    (screen-up)

Usage sketch
------------
    pitcher = Pitcher(mound_pos=(400, 360), plate_pos=(400, 465))

    # Input handling
    pitcher.select_pitch("CURVE")
    pitcher.begin_windup()

    # Per-frame update (dt in milliseconds)
    pitcher.update(dt_ms)

    # Caller triggers release (e.g. when power meter fills or on key press)
    if pitcher.state == PitchState.WINDUP and pitcher.windup_progress >= 1.0:
        pitcher.release()

    # Rendering (caller's responsibility)
    if pitcher.ball_pos:
        pygame.draw.circle(screen, pitcher.pitch_def.color, pitcher.ball_pos, 4)
    for i, pt in enumerate(pitcher.trail):
        alpha = int(255 * i / Pitcher.TRAIL_LEN)
        pygame.draw.circle(screen, pitcher.pitch_def.color, pt, 2)

    if pitcher.state == PitchState.ARRIVED:
        pitcher.reset()
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field as _dc_field
from enum import Enum, auto
from typing import List, Optional, Sequence, Tuple

import pygame

# ── Convenience alias ─────────────────────────────────────────────────────────

Vec2 = pygame.math.Vector2

# ── Pitch definitions ─────────────────────────────────────────────────────────

@dataclass(frozen=True)
class PitchDef:
    """
    Immutable descriptor for one pitch type.

    break_x      – peak lateral deviation in pixels.
                   Positive = toward first base (+x).
                   Negative = toward third base (-x).

    break_timing – where along the flight the deflection is concentrated.
                   0.0 = evenly spread (slider feel).
                   1.0 = all in the final third (sharp late break).
    """
    name:         str
    speed_mph:    int
    break_x:      int
    break_timing: float
    color:        Tuple[int, int, int]   # ball and trail tint


PITCHES: dict[str, PitchDef] = {
    # Near-straight, arrives fast.
    "FASTBALL": PitchDef(
        name         = "FASTBALL",
        speed_mph    = 90,   # was 95 — reduced 5 %
        break_x      = 4,      # tiny natural drift toward 1B
        break_timing = 0.30,
        color        = (255, 240, 190),
    ),
    # Slower, large late break toward 3B (away from a RHB).
    "CURVE": PitchDef(
        name         = "CURVE",
        speed_mph    = 74,   # was 78 — reduced 5 %
        break_x      = -30,    # negative = toward 3B
        break_timing = 0.85,   # all the break in the last quarter
        color        = (160, 200, 255),
    ),
    # Same arm speed as fastball, fades toward 1B, drops late.
    "CHANGEUP": PitchDef(
        name         = "CHANGEUP",
        speed_mph    = 79,   # was 83 — reduced 5 %
        break_x      = 18,     # gradual fade toward 1B
        break_timing = 0.50,
        color        = (180, 255, 180),
    ),
}

# ── State machine ─────────────────────────────────────────────────────────────

class PitchState(Enum):
    IDLE      = auto()   # waiting; pitch type can be changed freely
    WINDUP    = auto()   # wind-up animation running; release imminent
    IN_FLIGHT = auto()   # ball travelling toward home plate
    ARRIVED   = auto()   # ball crossed home plate; caller should call reset()

# ── Constants ─────────────────────────────────────────────────────────────────

_ZONE_HALF_W    = 22    # px – roughly half the width of home plate
_WINDUP_MS      = 600   # milliseconds for a complete wind-up

# Calibration: 95 mph over the 105 px mound-to-plate gap takes ~380 ms.
# Slower pitches scale linearly from that baseline.
_BASE_MPH       = 95
_BASE_FLIGHT_MS = 380.0

# ── Pitcher ───────────────────────────────────────────────────────────────────

class Pitcher:
    """
    Manages pitch selection, wind-up, ball release, and in-flight trajectory.

    Parameters
    ----------
    mound_pos   : (x, y) screen-pixel centre of the pitching rubber.
    plate_pos   : (x, y) screen-pixel centre of home plate.
    accuracy    : 0–100; lower values scatter pitches outside the strike zone.
    handedness  : "R" or "L"; affects the x-offset of the release point.
    """

    TRAIL_LEN = 14   # number of past positions kept for motion-blur trail

    def __init__(
        self,
        mound_pos:  Tuple[int, int],
        plate_pos:  Tuple[int, int],
        accuracy:   int = 70,
        handedness: str = "R",
    ) -> None:
        self.mound_pos  = Vec2(mound_pos)
        self.plate_pos  = Vec2(plate_pos)
        self.accuracy   = max(0, min(100, accuracy))
        self.handedness = handedness

        self.state:           PitchState             = PitchState.IDLE
        self.selected:        str                    = "FASTBALL"
        self._windup_ms:      float                  = 0.0
        self._flight_ms:      float                  = 0.0
        self._flight_total:   float                  = 0.0
        self._bezier:         Optional[_CubicBezier] = None
        self._trail:          List[Tuple[int, int]]  = []
        # x-offset (px) from plate centre where this pitch crosses the plate.
        # Set in release(); used by the umpire in main.py for called strikes/balls.
        self.crossing_x:      float                  = 0.0
        # When True, auto-release in update() is treated as a wild pitch.
        # Set by main.py to True for user pitching, False/default for CPU.
        self.user_pitching:   bool                   = False

    # ── Properties ───────────────────────────────────────────────────────────

    @property
    def pitch_def(self) -> PitchDef:
        """The currently selected PitchDef."""
        return PITCHES[self.selected]

    @property
    def windup_progress(self) -> float:
        """0.0 → 1.0 as the wind-up animation runs to completion."""
        return min(1.0, self._windup_ms / _WINDUP_MS)

    @property
    def flight_progress(self) -> float:
        """0.0 → 1.0 as the ball travels from release point to home plate."""
        if self._flight_total == 0.0:
            return 0.0
        return min(1.0, self._flight_ms / self._flight_total)

    @property
    def ball_pos(self) -> Optional[Tuple[int, int]]:
        """
        Current screen-pixel position of the ball.
        Returns None when no pitch is active (IDLE or WINDUP before release).
        """
        if self._bezier is None or self.state not in (
            PitchState.IN_FLIGHT, PitchState.ARRIVED
        ):
            return None
        raw = self._bezier.point(self.flight_progress)
        return (round(raw.x), round(raw.y))

    @property
    def trail(self) -> List[Tuple[int, int]]:
        """Recent ball positions for drawing a motion trail, oldest first."""
        return list(self._trail)

    @property
    def predicted_path(self) -> List[Tuple[int, int]]:
        """
        32 evenly-spaced points along the full Bézier curve.
        Available as soon as IN_FLIGHT begins; useful for drawing a ghost arc.
        Returns an empty list when no pitch is active.
        """
        if self._bezier is None:
            return []
        return [(round(v.x), round(v.y)) for v in self._bezier.sample(32)]

    # ── Public API ────────────────────────────────────────────────────────────

    def select_pitch(self, name: str) -> None:
        """
        Choose the next pitch type by name ("FASTBALL", "CURVE", "CHANGEUP").
        Ignored if a pitch is already in motion.
        """
        if self.state == PitchState.IDLE and name in PITCHES:
            self.selected = name

    def begin_windup(self) -> None:
        """Start the wind-up animation.  No-op unless state is IDLE."""
        if self.state != PitchState.IDLE:
            return
        self.state       = PitchState.WINDUP
        self._windup_ms  = 0.0
        self._trail.clear()

    def release(self, accurate: Optional[bool] = None) -> None:
        """
        Launch the ball from the pitcher's hand toward the computed target.

        accurate=True  → user released in the green zone  (±6 px noise, ~80% strike)
        accurate=False → user released outside / auto-release (±40 px noise, ~22% strike)
        accurate=None  → CPU pitch; uses the original ±16.4 px formula.

        No-op outside of WINDUP state.
        """
        if self.state != PitchState.WINDUP:
            return

        pd             = self.pitch_def
        release_pt     = self._calc_release_point()
        target_pt      = self._calc_target(accurate)

        self._bezier       = _CubicBezier.for_pitch(release_pt, target_pt, pd)
        self._flight_total = _mph_to_ms(pd.speed_mph,
                                        self.mound_pos.distance_to(self.plate_pos))
        self._flight_ms    = 0.0
        self.crossing_x    = target_pt.x - self.plate_pos.x   # umpire uses this
        self.state         = PitchState.IN_FLIGHT

    def update(self, dt_ms: float) -> None:
        """
        Advance the simulation by *dt_ms* milliseconds.
        Call once per frame.  Automatically triggers release when the wind-up
        animation finishes; transitions to ARRIVED when the ball reaches the plate.
        """
        if self.state == PitchState.WINDUP:
            self._windup_ms += dt_ms
            if self._windup_ms >= _WINDUP_MS:
                # Carry leftover time into the flight so a massive dt_ms
                # (e.g. in tests or slow frames) doesn't stall mid-transition.
                overflow = self._windup_ms - _WINDUP_MS
                # Auto-release: wild for user pitching, CPU formula otherwise.
                self.release(accurate=False if self.user_pitching else None)
                self._flight_ms += overflow

        if self.state == PitchState.IN_FLIGHT:   # not elif — may fall through from WINDUP
            self._flight_ms += dt_ms

            pos = self.ball_pos
            if pos:
                self._trail.append(pos)
                if len(self._trail) > self.TRAIL_LEN:
                    self._trail.pop(0)

            if self._flight_ms >= self._flight_total:
                self.state = PitchState.ARRIVED

    def reset(self) -> None:
        """Return to IDLE, clearing all in-flight state.  Ready for next pitch."""
        self.state         = PitchState.IDLE
        self._windup_ms    = 0.0
        self._flight_ms    = 0.0
        self._flight_total = 0.0
        self._bezier       = None
        self._trail.clear()
        self.crossing_x    = 0.0

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _calc_release_point(self) -> Vec2:
        """
        The ball leaves the hand slightly in front of the rubber and offset
        laterally by handedness:
            R-handed  →  release from the first-base side  (+x)
            L-handed  →  release from the third-base side  (-x)
        """
        flight_dir = (self.plate_pos - self.mound_pos)
        if flight_dir.length() > 0:
            flight_dir = flight_dir.normalize()
        else:
            flight_dir = Vec2(0, 1)

        # Perpendicular pointing toward first base (+x when flight is purely +y)
        first_base_side = Vec2(flight_dir.y, -flight_dir.x)

        sign       = 1.0 if self.handedness == "R" else -1.0
        x_offset   = first_base_side * (8.0 * sign)
        fwd_offset = flight_dir * 10.0   # 10 px in front of the rubber

        return self.mound_pos + x_offset + fwd_offset

    def _calc_target(self, accurate: Optional[bool] = None) -> Vec2:
        """
        Pick a landing spot near the strike zone.

        Horizontal noise depends on accurate:
            True  → ±6 px  (green-zone release, ~80% strike rate)
            False → ±40 px (wild release / auto-release, ~22% strike rate)
            None  → ±16.4 px (CPU default, ~55% strike rate)

        Vertical placement uses a small Gaussian for height variation.
        """
        pd     = self.pitch_def
        spread = (100 - self.accuracy) * 0.35   # extra vertical scatter in pixels

        # Pitch-type lateral bias (where each pitch "naturally" ends up)
        x_bias: dict[str, float] = {
            "FASTBALL":  0.0,
            "CURVE":    -8.0,   # away from RHB → third-base side
            "CHANGEUP":  6.0,   # fades toward first-base side
        }
        bias_x = x_bias.get(self.selected, 0.0)

        if accurate is True:
            noise_x = random.uniform(-6.0, 6.0)     # green zone: ~80% strike rate
        elif accurate is False:
            noise_x = random.uniform(-40.0, 40.0)   # wild: ~22% strike rate
        else:
            noise_x = random.uniform(-16.4, 16.4)   # CPU default: ~55% strike rate
        noise_y = random.gauss(0.0, 4.0 + spread * 0.15)  # small vertical Gaussian

        return Vec2(
            self.plate_pos.x + bias_x + noise_x,
            self.plate_pos.y + noise_y,
        )


# ── Cubic Bézier trajectory ───────────────────────────────────────────────────

class _CubicBezier:
    """
    Cubic Bézier  P(t) = (1-t)³P0 + 3(1-t)²t·P1 + 3(1-t)t²·P2 + t³·P3.

    The curve goes from the release point (P0) to the target (P3).  P1 and P2
    are control points offset perpendicular to the straight-line path to
    produce the pitch's break.

    Break is distributed across P1 and P2 via *break_timing*:
        timing → 0  →  equal displacement at 1/3 and 2/3 (gradual fade)
        timing → 1  →  almost all displacement at P2    (sharp late snap)
    """

    __slots__ = ("p0", "p1", "p2", "p3")

    def __init__(self, p0: Vec2, p1: Vec2, p2: Vec2, p3: Vec2) -> None:
        self.p0 = p0
        self.p1 = p1
        self.p2 = p2
        self.p3 = p3

    @classmethod
    def for_pitch(cls, release: Vec2, target: Vec2,
                  pd: PitchDef) -> "_CubicBezier":
        """Build the four control points for *pd* from *release* to *target*."""

        along = target - release
        dist  = along.length()
        if dist < 1.0:
            along_hat = Vec2(0.0, 1.0)
        else:
            along_hat = along / dist

        # Perpendicular toward first base (+x when flight is straight down)
        perp = Vec2(along_hat.y, -along_hat.x)

        # P1 at 33% of the straight path — carries the "early" portion of break
        early_break = pd.break_x * (1.0 - pd.break_timing) * 0.5
        p1 = release + along_hat * dist * 0.33 + perp * early_break

        # P2 at 67% of the straight path — carries the "late" portion of break
        late_break = pd.break_x * pd.break_timing
        p2 = release + along_hat * dist * 0.67 + perp * late_break

        return cls(release, p1, p2, target)

    def point(self, t: float) -> Vec2:
        """Evaluate the curve at parameter *t* ∈ [0, 1]."""
        u = 1.0 - t
        return (
              self.p0 * (u * u * u)
            + self.p1 * (3.0 * u * u * t)
            + self.p2 * (3.0 * u * t * t)
            + self.p3 * (t * t * t)
        )

    def sample(self, n: int = 32) -> List[Vec2]:
        """Return *n* evenly-spaced points along the curve (inclusive of ends)."""
        return [self.point(i / max(n - 1, 1)) for i in range(n)]


# ── Speed → duration ──────────────────────────────────────────────────────────

def _mph_to_ms(speed_mph: int, pixel_dist: float) -> float:
    """
    Convert pitch speed to a flight duration in milliseconds.

    Calibration anchor: 95 mph over the nominal 105 px gap takes 380 ms,
    which feels responsive but still gives the batter time to react.
    Slower pitches scale linearly (same pixel distance, lower mph → longer time).
    """
    nominal_dist = 105.0
    duration_at_base = _BASE_FLIGHT_MS * (pixel_dist / nominal_dist)
    return duration_at_base * (_BASE_MPH / speed_mph)
