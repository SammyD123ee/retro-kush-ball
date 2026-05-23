"""game_state.py – Outs, innings, score, and bases."""

from __future__ import annotations
from enum import Enum, auto


class Phase(Enum):
    PLAYING   = auto()
    HALF_OVER = auto()
    GAME_OVER = auto()


class GameState:
    MAX_INNINGS = 3

    def __init__(self) -> None:
        self.home_score:  int        = 0
        self.away_score:  int        = 0
        self.inning:      int        = 1
        self.is_top_half: bool       = True   # True = away batting
        self.outs:        int        = 0
        self.bases:       list[bool] = [False, False, False]
        self.phase:       Phase      = Phase.PLAYING

    # ── Public API ────────────────────────────────────────────────────────────

    def current_batting_team(self) -> str:
        return "AWAY" if self.is_top_half else "HOME"

    def add_run(self, n: int = 1) -> None:
        if self.is_top_half:
            self.away_score += n
        else:
            self.home_score += n

    def record_out(self) -> None:
        if self.phase != Phase.PLAYING:
            return
        self.outs += 1
        if self.outs >= 3:
            self._end_half()

    def record_walk(self) -> None:
        if self.phase != Phase.PLAYING:
            return
        # Push runners; score if bases were loaded
        if self.bases[0] and self.bases[1] and self.bases[2]:
            self.add_run(1)
            self._check_walkoff()
            if self.phase != Phase.PLAYING:
                return
        if self.bases[0] and self.bases[1]:
            self.bases[2] = True
        if self.bases[0]:
            self.bases[1] = True
        self.bases[0] = True

    def record_hit(self, hit_type: str) -> None:
        if self.phase != Phase.PLAYING:
            return
        advances = {"SINGLE": 1, "DOUBLE": 2, "TRIPLE": 3, "HOMERUN": 4}
        n = advances.get(hit_type, 1)
        runs = 0
        new_bases = [False, False, False]
        for i, occupied in enumerate(self.bases):
            if occupied:
                dest = i + n          # 0-indexed base + advance
                if dest >= 3:         # reached or passed home
                    runs += 1
                else:
                    new_bases[dest] = True
        if hit_type == "HOMERUN":
            runs += 1                 # batter scores too
        else:
            dest = n - 1              # batter's landing base (0=1B,1=2B,2=3B)
            if dest <= 2:
                new_bases[dest] = True
        self.bases = new_bases
        self.add_run(runs)
        if runs > 0:
            self._check_walkoff()

    # ── Internal ──────────────────────────────────────────────────────────────

    def _check_walkoff(self) -> None:
        if (not self.is_top_half
                and self.inning >= self.MAX_INNINGS
                and self.home_score > self.away_score):
            self.phase = Phase.GAME_OVER

    def _end_half(self) -> None:
        self.outs  = 0
        self.bases = [False, False, False]
        if not self.is_top_half:
            # Bottom half just ended → advance inning, then decide game/continue
            self.inning += 1
            self.is_top_half = True
            if self.inning > self.MAX_INNINGS and self.home_score != self.away_score:
                self.phase = Phase.GAME_OVER
            else:
                self.phase = Phase.HALF_OVER
        else:
            # Top half just ended → skip bottom if home already leads
            self.is_top_half = False
            if self.inning >= self.MAX_INNINGS and self.home_score > self.away_score:
                self.phase = Phase.GAME_OVER
            else:
                self.phase = Phase.HALF_OVER
