"""sim.py – Instant probability-based at-bat and game simulation."""

from __future__ import annotations

import random
from typing import Dict, List, Tuple

from game_state import GameState, Phase

# ── Probability table (mirrors overall game averages) ─────────────────────────

_OUTCOMES = ["STRIKEOUT", "WALK", "SINGLE", "DOUBLE", "TRIPLE", "HOMERUN", "OUT"]
_WEIGHTS  = [ 0.22,        0.09,   0.32,     0.09,     0.03,     0.01,      0.24]

_LOG_CODE: Dict[str, str] = {
    "STRIKEOUT": "K",
    "WALK":      "BB",
    "SINGLE":    "1B",
    "DOUBLE":    "2B",
    "TRIPLE":    "3B",
    "HOMERUN":   "HR",
    "OUT":       "OUT",
}


def simulate_at_bat(gs: GameState) -> Tuple[str, int, str]:
    """
    Simulate one at-bat.  Mutates gs directly.

    Returns (outcome_str, runs_scored, log_entry_str).
    log_entry_str is a short code like "K", "1B", "HR (2 R)", etc.
    """
    outcome = random.choices(_OUTCOMES, _WEIGHTS)[0]
    pre     = gs.away_score + gs.home_score

    if outcome in ("STRIKEOUT", "OUT"):
        gs.record_out()
    elif outcome == "WALK":
        gs.record_walk()
    else:
        gs.record_hit(outcome)

    runs = (gs.away_score + gs.home_score) - pre
    code = _LOG_CODE[outcome]
    log  = code if runs == 0 else f"{code} ({runs} R)"
    return outcome, runs, log


def simulate_half_inning(gs: GameState) -> List[str]:
    """
    Run at-bats until 3 outs end the half (gs.phase leaves PLAYING).
    Mutates gs.  Returns ordered list of log_entry_strs.
    """
    logs: List[str] = []
    while gs.phase == Phase.PLAYING:
        _, _, log = simulate_at_bat(gs)
        logs.append(log)
    return logs


def simulate_remaining_game(gs: GameState) -> Dict[str, List[str]]:
    """
    Simulate every remaining half-inning until GAME_OVER.
    Mutates gs.  Returns {"TOP 1": [...], "BOT 1": [...], ...}.
    """
    result: Dict[str, List[str]] = {}
    while gs.phase != Phase.GAME_OVER:
        label        = ("TOP" if gs.is_top_half else "BOT") + f" {gs.inning}"
        logs         = simulate_half_inning(gs)
        result[label] = logs
        if gs.phase == Phase.HALF_OVER:
            gs.phase = Phase.PLAYING   # advance to next half
    return result
