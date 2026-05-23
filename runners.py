"""runners.py – Animated baserunner sprites for hit/walk resolution."""
from __future__ import annotations
from typing import Dict, List, Tuple

import pygame

Vec2 = pygame.math.Vector2

_RUNNER_SPEED = 180.0  # px/sec


class Runner:
    """One animated baserunner following basepath waypoints."""

    def __init__(self, from_base: int, to_base: int,
                 base_positions: Dict[int, Tuple[int, int]]) -> None:
        self.from_base    = from_base
        self.to_base      = to_base
        self.pos          = Vec2(base_positions[from_base])
        self.speed_px_sec = _RUNNER_SPEED
        self.arrived      = False
        self.waypoints: List[Tuple[int, int]] = [
            base_positions[i] for i in range(from_base + 1, to_base + 1)
        ]

    def current_base_pos(self, base_positions: Dict[int, Tuple[int, int]]) -> Tuple[int, int]:
        """Return the screen coords of this runner's destination base."""
        return base_positions[self.to_base]

    def update(self, dt_ms: float, base_positions: Dict[int, Tuple[int, int]]) -> None:
        if self.arrived or not self.waypoints:
            self.arrived = True
            return
        target = Vec2(self.waypoints[0])
        to     = target - self.pos
        dist   = to.length()
        step   = self.speed_px_sec * dt_ms / 1000.0
        if dist <= step:
            self.pos = Vec2(target)
            self.waypoints.pop(0)
            if not self.waypoints:
                self.arrived = True
        else:
            self.pos += to.normalize() * step


def runners_for_hit(hit_type: str, gs_bases: List[bool],
                    base_positions: Dict[int, Tuple[int, int]]) -> List[Runner]:
    """
    Return Runner instances for every baserunner that moves on this play.

    gs_bases is [on_1B, on_2B, on_3B].
    base_positions maps 0=home, 1=1B, 2=2B, 3=3B, 4=scored (same screen pos as home).
    """
    if hit_type == "OUT":
        return []

    runners: List[Runner] = []

    if hit_type == "WALK":
        # Mirrors game_state.record_walk() force-advance logic exactly.
        runners.append(Runner(0, 1, base_positions))
        if gs_bases[0]:
            runners.append(Runner(1, 2, base_positions))
            if gs_bases[1]:
                runners.append(Runner(2, 3, base_positions))
                if gs_bases[2]:
                    runners.append(Runner(3, 4, base_positions))
        return runners

    advances = {"SINGLE": 1, "DOUBLE": 2, "TRIPLE": 3, "HOMERUN": 4}
    n = advances.get(hit_type, 1)

    # Batter starts at home (base 0), caps at 4 (scored)
    runners.append(Runner(0, min(n, 4), base_positions))

    # Existing baserunners advance n bases, cap at 4 (scored)
    for i, occupied in enumerate(gs_bases):
        if occupied:
            from_b = i + 1          # 1-indexed: 1=1B, 2=2B, 3=3B
            to_b   = min(from_b + n, 4)
            runners.append(Runner(from_b, to_b, base_positions))

    return runners
