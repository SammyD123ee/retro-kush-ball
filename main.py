"""
main.py  –  Retro Baseball entry-point.

Controls
--------
  F          select Fastball
  C          select Curve
  X          select Changeup
  SPACE      wind up and pitch (hold or tap)
  B          swing bat
  ← / →      cycle field-position highlight
  Q / ESC    quit
"""

import math
import random
import sys
from enum import Enum, auto

import pygame

from settings import CAPTION, FPS, SCREEN_H, SCREEN_W
from field import FieldRenderer, POSITIONS, _load_font
from pitching import Pitcher, PitchState
from batting import Batter, SwingState, SwingResult, SwingType
from count import AtBat, AtBatState
from cpu import CPUPitcher, CPUBatter
from game_state import GameState, Phase
from sim        import simulate_half_inning, simulate_remaining_game
from play_ball  import Fielder, responsible_fielder
from runners    import runners_for_hit


class Side(Enum):
    USER_BATTING  = auto()
    USER_PITCHING = auto()


def _hud_font(size: int) -> pygame.font.Font:
    for name in ("Arial", "Helvetica", "DejaVu Sans", "Verdana", "Tahoma"):
        try:
            f = pygame.font.SysFont(name, size)
            if f.size("A")[1] >= size - 4:
                return f
        except Exception:
            pass
    return pygame.font.SysFont(None, size * 2)


_PITCH_KEYS: dict[int, str] = {
    pygame.K_f: "FASTBALL",
    pygame.K_c: "CURVE",
    pygame.K_x: "CHANGEUP",
}

_BADGE_COL: dict[str, tuple] = {
    "FASTBALL": (255, 240, 190),
    "CURVE":    (160, 200, 255),
    "CHANGEUP": (180, 255, 180),
}

_UMPIRE_COL: dict[str, tuple] = {
    "BALL":   (100, 200, 255),
    "STRIKE": (255,  70,  70),
}

_STRIKE_ZONE_HALF = 9

# Hit-type distribution per swing type (inside strike zone only).
_HIT_TABLES: dict[str, tuple] = {
    "CONTACT": (["OUT", "SINGLE", "DOUBLE", "TRIPLE", "HOMERUN"],
                [0.14,   0.78,    0.06,     0.02,     0.00]),
    "REGULAR": (["OUT", "SINGLE", "DOUBLE", "TRIPLE", "HOMERUN"],
                [0.22,   0.58,    0.14,     0.04,     0.02]),
    "POWER":   (["OUT", "SINGLE", "DOUBLE", "TRIPLE", "HOMERUN"],
                [0.30,   0.32,    0.18,     0.10,     0.10]),
}

_HIT_FLASH_COL: dict[str, tuple] = {
    "OUT":        (255,  70,  70),
    "SINGLE":     ( 80, 255, 100),
    "DOUBLE":     ( 80, 220, 255),
    "GRD_DOUBLE": ( 80, 220, 255),
    "TRIPLE":     (255, 200,  40),
    "HOMERUN":    (255, 216,   0),
}

# PCI cursor dimensions (w, h) per swing type; drawn rect = good-contact zone.
_PCI_SIZES: dict[str, tuple] = {
    "CONTACT": (36, 28),
    "REGULAR": (24, 20),
    "POWER":   (14, 12),
}
_PCI_GOOD_TOL = 15    # px buffer beyond drawn cursor that still counts as weak contact
_PCI_SPEED    = 250.0  # px/s cursor movement speed
_PCI_CLAMP    = 60     # max px offset from plate centre in each direction


def _side_from_gs(gs: GameState) -> Side:
    return Side.USER_PITCHING if gs.is_top_half else Side.USER_BATTING


def main() -> None:
    pygame.init()
    screen = pygame.display.set_mode((SCREEN_W, SCREEN_H))
    pygame.display.set_caption(CAPTION)
    clock = pygame.time.Clock()

    renderer  = FieldRenderer(SCREEN_W, SCREEN_H)
    mound_pos = renderer.screen_pos(next(p for p in POSITIONS if p.abbr == "P"))
    plate_pos = renderer.home
    _base_positions = {
        0: plate_pos,
        1: renderer.first,
        2: renderer.second,
        3: renderer.third,
        4: plate_pos,   # scored: runner animates to home plate, then removed
    }
    pitcher   = Pitcher(mound_pos, plate_pos, accuracy=75)
    batter    = Batter(plate_pos, renderer.first)

    _pos_map = {p.abbr: renderer.screen_pos(p) for p in POSITIONS}
    fielders  = {abbr: Fielder(abbr, pos) for abbr, pos in _pos_map.items()}
    _mound_x  = float(mound_pos[0])
    _mound_y  = float(mound_pos[1])
    _fence_r  = renderer.d * 2.90

    cycle    = [None] + [p.abbr for p in POSITIONS]
    hl_index = 0

    at_bat        = AtBat()
    umpire_call   = None
    reset_pending = False
    hit_outcome     = None   # "OUT"|"SINGLE"|"DOUBLE"|"TRIPLE"|"HOMERUN"|None
    _locked_fielder       = None   # locked at contact; prevents mid-pursuit zone switches
    _runners_in_motion:   list = []
    _pending_bip_clear    = False
    _awaiting_play_result = False
    _play_resolve_ms      = 0.0
    _bip_clear_next_frame = False

    # Run-scored flash (independent timer, persists across inter-pitch reset)
    run_flash_ms = 0.0
    run_flash_n  = 0

    gs   = GameState()
    side = _side_from_gs(gs)

    cpu_pitcher = CPUPitcher(pitcher)
    cpu_batter  = CPUBatter(batter, pitcher)

    def _apply_side() -> None:
        cpu_pitcher.enabled    = (side == Side.USER_BATTING)
        cpu_batter.enabled     = (side == Side.USER_PITCHING)
        pitcher.user_pitching  = (side == Side.USER_PITCHING)
        cpu_pitcher.reset()
        cpu_batter.reset()

    _apply_side()

    side_msg          = None
    waiting_for_ready = (side == Side.USER_BATTING)
    auto_ready_ms     = 8000.0

    font_big   = _hud_font(18)
    font_small = _hud_font(14)
    font_count = _hud_font(22)

    paused        = False
    menu_cursor   = 0          # 0–3: Resume / Sim Half / Sim Game / Quit
    menu_submode  = "NORMAL"   # NORMAL | CONFIRM | SUM_HALF | SUM_GAME
    menu_sim_log  = None       # List[str] for SUM_HALF; Dict for SUM_GAME
    menu_half_lbl = ""         # "TOP 1" / "BOT 2" label for SUM_HALF header
    pci_x = float(plate_pos[0])   # PCI cursor position
    pci_y = float(plate_pos[1])
    running = True
    while running:
        dt_ms = clock.tick(FPS)

        # ── One-frame-deferred bip clear ──────────────────────────────────────
        if _bip_clear_next_frame:
            batter.ball_in_play   = None
            _pending_bip_clear    = False
            _bip_clear_next_frame = False

        # ── Events ────────────────────────────────────────────────────────────
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                running = False

            elif event.type == pygame.KEYDOWN:
                if event.key == pygame.K_q:
                    running = False

                elif paused:
                    if menu_submode == "NORMAL":
                        if event.key in (pygame.K_ESCAPE, pygame.K_p):
                            paused       = False
                            menu_cursor  = 0
                        elif event.key == pygame.K_UP:
                            menu_cursor = (menu_cursor - 1) % 4
                        elif event.key == pygame.K_DOWN:
                            menu_cursor = (menu_cursor + 1) % 4
                        elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                            if menu_cursor == 0:      # Resume
                                paused      = False
                                menu_cursor = 0
                            elif menu_cursor == 1:    # Sim This Half-Inning
                                menu_half_lbl = ("TOP" if gs.is_top_half else "BOT") + f" {gs.inning}"
                                menu_sim_log  = simulate_half_inning(gs)
                                menu_submode  = "SUM_HALF"
                            elif menu_cursor == 2:    # Sim Whole Game
                                menu_submode = "CONFIRM"
                            elif menu_cursor == 3:    # Quit
                                running = False

                    elif menu_submode == "CONFIRM":
                        if event.key == pygame.K_ESCAPE:
                            menu_submode = "NORMAL"
                        elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                            menu_sim_log = simulate_remaining_game(gs)
                            menu_submode = "SUM_GAME"

                    elif menu_submode == "SUM_HALF":
                        if event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                            paused        = False
                            menu_cursor   = 0
                            menu_submode  = "NORMAL"
                            menu_sim_log  = None
                            pygame.time.set_timer(pygame.USEREVENT,     0)
                            pygame.time.set_timer(pygame.USEREVENT + 1, 0)
                            pitcher.reset()
                            batter.reset()
                            batter.dismiss_runner()
                            at_bat.reset()
                            hit_outcome           = None
                            print(f"[OUTCOME] SUM_HALF-reset = {hit_outcome}")
                            umpire_call           = None
                            reset_pending         = False
                            _locked_fielder       = None
                            _pending_bip_clear    = False
                            _awaiting_play_result = False
                            print(f"[FLAG] SUM_HALF-reset = {_awaiting_play_result}")
                            _play_resolve_ms      = 0.0
                            _runners_in_motion    = []
                            print(f"[RUNNERS] SUM_HALF-reset count=0 details=[]")
                            for _f in fielders.values():
                                _f.reset()
                            if gs.phase == Phase.HALF_OVER:
                                gs.phase = Phase.PLAYING
                                side     = _side_from_gs(gs)
                                _apply_side()
                                half_str = "TOP" if gs.is_top_half else "BOTTOM"
                                side_msg = f"{half_str} {gs.inning}"
                            pci_x = float(plate_pos[0])
                            pci_y = float(plate_pos[1])
                            waiting_for_ready = (side == Side.USER_BATTING)
                            auto_ready_ms     = 8000.0

                    elif menu_submode == "SUM_GAME":
                        if event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                            paused        = False
                            menu_cursor   = 0
                            menu_submode  = "NORMAL"
                            menu_sim_log  = None
                            pygame.time.set_timer(pygame.USEREVENT,     0)
                            pygame.time.set_timer(pygame.USEREVENT + 1, 0)
                            _runners_in_motion    = []
                            print(f"[RUNNERS] SUM_GAME-reset count=0 details=[]")
                            _awaiting_play_result = False
                            print(f"[FLAG] SUM_GAME-reset = {_awaiting_play_result}")
                            _play_resolve_ms      = 0.0
                            pci_x = float(plate_pos[0])
                            pci_y = float(plate_pos[1])

                else:
                    if event.key in (pygame.K_ESCAPE, pygame.K_p):
                        paused       = True
                        menu_cursor  = 0
                        menu_submode = "NORMAL"

                    elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                        if gs.phase == Phase.GAME_OVER:
                            pygame.time.set_timer(pygame.USEREVENT,     0)
                            pygame.time.set_timer(pygame.USEREVENT + 1, 0)
                            gs            = GameState()
                            side          = _side_from_gs(gs)
                            _apply_side()
                            at_bat.reset()
                            pitcher.reset()
                            batter.reset()
                            batter.dismiss_runner()
                            hit_outcome           = None
                            print(f"[OUTCOME] GAME_OVER-reset = {hit_outcome}")
                            umpire_call           = None
                            reset_pending         = False
                            _locked_fielder       = None
                            _pending_bip_clear    = False
                            _awaiting_play_result = False
                            print(f"[FLAG] GAME_OVER-reset = {_awaiting_play_result}")
                            _play_resolve_ms      = 0.0
                            _runners_in_motion    = []
                            print(f"[RUNNERS] GAME_OVER-reset count=0 details=[]")
                            run_flash_ms    = 0.0
                            for _f in fielders.values():
                                _f.reset()
                            run_flash_n   = 0
                            side_msg      = None
                            pci_x = float(plate_pos[0])
                            pci_y = float(plate_pos[1])
                            waiting_for_ready = False
                            auto_ready_ms     = 8000.0
                        elif waiting_for_ready and not _runners_in_motion and side == Side.USER_BATTING:
                            waiting_for_ready = False


                    elif event.key in (pygame.K_RIGHT, pygame.K_d, pygame.K_TAB):
                        hl_index = (hl_index + 1) % len(cycle)
                    elif event.key in (pygame.K_LEFT, pygame.K_a):
                        hl_index = (hl_index - 1) % len(cycle)

                    elif event.key in _PITCH_KEYS and side == Side.USER_PITCHING:
                        pitcher.select_pitch(_PITCH_KEYS[event.key])

                    elif event.key == pygame.K_z and side == Side.USER_BATTING:
                        batter.swing(SwingType.CONTACT)
                    elif event.key == pygame.K_x and side == Side.USER_BATTING:
                        batter.swing(SwingType.REGULAR)
                    elif event.key == pygame.K_c and side == Side.USER_BATTING:
                        batter.swing(SwingType.POWER)

                    elif event.key == pygame.K_SPACE and side == Side.USER_PITCHING:
                        if gs.phase == Phase.PLAYING and not _runners_in_motion:
                            if (pitcher.state == PitchState.IDLE
                                    and at_bat.state == AtBatState.ACTIVE):
                                pitcher.begin_windup()
                                batter.dismiss_runner()
                            elif pitcher.state == PitchState.WINDUP:
                                acc = 0.75 <= pitcher.windup_progress <= 0.90
                                pitcher.release(accurate=acc)

            # Inter-pitch reset — count persists
            elif event.type == pygame.USEREVENT:
                if paused:
                    pygame.time.set_timer(pygame.USEREVENT, 100, loops=1)
                else:
                    pitcher.reset()
                    batter.reset()
                    hit_outcome        = None
                    print(f"[OUTCOME] USEREVENT-reset = {hit_outcome}")
                    umpire_call        = None
                    reset_pending      = False
                    _locked_fielder    = None
                    _pending_bip_clear = False
                    pci_x = float(plate_pos[0])
                    pci_y = float(plate_pos[1])
                    if side == Side.USER_BATTING:
                        waiting_for_ready = True
                        auto_ready_ms     = 8000.0

            # At-bat ended — reset count, check game state, maybe switch sides
            elif event.type == pygame.USEREVENT + 1:
                if paused:
                    pygame.time.set_timer(pygame.USEREVENT + 1, 100, loops=1)
                else:
                    pitcher.reset()
                    batter.reset()
                    batter.dismiss_runner()
                    at_bat.reset()
                    hit_outcome           = None
                    print(f"[OUTCOME] USEREVENT+1-reset = {hit_outcome}")
                    umpire_call           = None
                    reset_pending         = False
                    _locked_fielder       = None
                    _pending_bip_clear    = False
                    _awaiting_play_result = False
                    print(f"[FLAG] USEREVENT+1-reset = {_awaiting_play_result}")
                    _play_resolve_ms      = 0.0
                    _runners_in_motion    = []
                    print(f"[RUNNERS] USEREVENT+1-reset count=0 details=[]")
                    for _f in fielders.values():
                        _f.reset()

                    if gs.phase == Phase.HALF_OVER:
                        gs.phase = Phase.PLAYING
                        side     = _side_from_gs(gs)
                        _apply_side()
                        half_str = "TOP" if gs.is_top_half else "BOTTOM"
                        side_msg = f"{half_str} {gs.inning}"
                    elif gs.phase == Phase.PLAYING:
                        pass   # same side continues

                    pci_x = float(plate_pos[0])
                    pci_y = float(plate_pos[1])
                    waiting_for_ready = (side == Side.USER_BATTING)
                    auto_ready_ms     = 8000.0

        # ── Simulation ────────────────────────────────────────────────────────
        if gs.phase != Phase.GAME_OVER and not paused:
            pitcher.update(dt_ms)
            if pitcher.state == PitchState.IN_FLIGHT:
                batter.arm()
            batter.update(dt_ms, pitcher.ball_pos)

            if run_flash_ms > 0:
                run_flash_ms -= dt_ms

            if waiting_for_ready and not _runners_in_motion and side == Side.USER_BATTING:
                auto_ready_ms -= dt_ms
                if auto_ready_ms <= 0:
                    waiting_for_ready = False

            if not waiting_for_ready and not _runners_in_motion and cpu_pitcher.update(dt_ms):
                batter.dismiss_runner()
            cpu_batter.update(dt_ms)

            if side == Side.USER_BATTING and batter.state != SwingState.DONE:
                _keys = pygame.key.get_pressed()
                _step = _PCI_SPEED * dt_ms / 1000.0
                if _keys[pygame.K_LEFT]:
                    pci_x = max(plate_pos[0] - _PCI_CLAMP, pci_x - _step)
                if _keys[pygame.K_RIGHT]:
                    pci_x = min(plate_pos[0] + _PCI_CLAMP, pci_x + _step)
                if _keys[pygame.K_UP]:
                    pci_y = max(plate_pos[1] - _PCI_CLAMP, pci_y - _step)
                if _keys[pygame.K_DOWN]:
                    pci_y = min(plate_pos[1] + _PCI_CLAMP, pci_y + _step)

            if pitcher.state == PitchState.ARRIVED and not reset_pending:
                reset_pending = True

                if batter.result == SwingResult.NONE:
                    if abs(pitcher.crossing_x) <= _STRIKE_ZONE_HALF:
                        at_bat.add_strike()
                        umpire_call = "STRIKE"
                    else:
                        at_bat.add_ball()
                        umpire_call = "BALL"
                elif batter.result == SwingResult.STRIKE:
                    at_bat.add_strike()
                elif batter.result in (SwingResult.FOUL, SwingResult.HIT):
                    if side == Side.USER_BATTING:
                        _bx      = plate_pos[0] + pitcher.crossing_x
                        _by      = float(plate_pos[1])
                        _pw, _ph = _PCI_SIZES[batter.swing_type.name]
                        _hw      = _pw / 2 + _PCI_GOOD_TOL
                        _hh      = _ph / 2 + _PCI_GOOD_TOL
                        _pdx     = abs(_bx - pci_x)
                        _pdy     = abs(_by - pci_y)
                        if _pdx > _hw or _pdy > _hh:                 # whiff
                            at_bat.add_strike()
                            if _awaiting_play_result:
                                _pending_bip_clear = True
                            else:
                                batter.ball_in_play = None
                        elif _pdx > _hw - _PCI_GOOD_TOL or _pdy > _hh - _PCI_GOOD_TOL:
                            if _awaiting_play_result:
                                _pending_bip_clear = True
                            elif batter.result != SwingResult.HIT:
                                batter.ball_in_play = None
                            if batter.result == SwingResult.FOUL:     # weak foul
                                at_bat.add_foul()
                            else:                                      # weak hit
                                _wr = random.choices(
                                    ["OUT",  "SINGLE", "FOUL"],
                                    [ 0.75,   0.20,    0.05],
                                )[0]
                                if _wr == "FOUL":
                                    at_bat.add_foul()
                                else:
                                    hit_outcome = _wr
                                    print(f"[OUTCOME] weak-hit-user = {hit_outcome}")
                                    if _wr == "OUT":
                                        batter.ball_in_play = None
                                    at_bat.register_in_play()
                        else:                                          # good contact
                            if batter.result == SwingResult.FOUL:
                                at_bat.add_foul()
                            else:
                                at_bat.register_in_play()
                    else:
                        if batter.result == SwingResult.FOUL:
                            at_bat.add_foul()
                        else:
                            _cx = abs(pitcher.crossing_x)
                            if _cx > 18:
                                at_bat.add_strike()
                                if _awaiting_play_result or any(f._freeze_ball is not None for f in fielders.values()):
                                    _pending_bip_clear = True
                                else:
                                    batter.ball_in_play = None
                            elif _cx > _STRIKE_ZONE_HALF:
                                if _awaiting_play_result or any(f._freeze_ball is not None for f in fielders.values()):
                                    _pending_bip_clear = True
                                else:
                                    batter.ball_in_play = None
                                _r = random.choices(
                                    ["OUT",  "SINGLE", "FOUL", "DOUBLE", "TRIPLE", "HOMERUN"],
                                    [ 0.50,   0.35,    0.10,   0.03,     0.01,     0.01],
                                )[0]
                                if _r == "FOUL":
                                    at_bat.add_foul()
                                else:
                                    hit_outcome = _r
                                    print(f"[OUTCOME] weak-hit-cpu = {hit_outcome}")
                                    at_bat.register_in_play()
                            else:
                                at_bat.register_in_play()

                # Resolve game-state consequences; capture runs scored
                if at_bat.state == AtBatState.STRIKEOUT:
                    print(f"[RECORD] record_out(strikeout) bases_before={gs.bases}")
                    gs.record_out()
                    print(f"[RECORD] record_out(strikeout) bases_after={gs.bases}")
                elif at_bat.state == AtBatState.WALK:
                    pre = gs.away_score + gs.home_score
                    _runners_in_motion = runners_for_hit("WALK", gs.bases, _base_positions)
                    print(f"[RUNNERS] walk count={len(_runners_in_motion)} details={[(r.from_base, r.to_base) for r in _runners_in_motion]}")
                    print(f"[RECORD] record_walk() bases_before={gs.bases}")
                    gs.record_walk()
                    print(f"[RECORD] record_walk() bases_after={gs.bases}")
                    delta = (gs.away_score + gs.home_score) - pre
                    if delta > 0:
                        run_flash_n  = delta
                        run_flash_ms = 1200.0
                elif at_bat.state == AtBatState.IN_PLAY:
                    if side == Side.USER_BATTING and batter.ball_in_play is not None:
                        _awaiting_play_result = True
                        print(f"[FLAG] IN_PLAY = {_awaiting_play_result}")
                        _play_resolve_ms      = 0.0
                        _runners_in_motion    = runners_for_hit("SINGLE", gs.bases, _base_positions)
                        print(f"[RUNNERS] IN_PLAY-placeholder count={len(_runners_in_motion)} details={[(r.from_base, r.to_base) for r in _runners_in_motion]}")
                    else:
                        if hit_outcome is None:
                            _outcomes, _weights = _HIT_TABLES[batter.swing_type.name]
                            hit_outcome = random.choices(_outcomes, _weights)[0]
                            print(f"[OUTCOME] cpu-in-play = {hit_outcome}")
                        if hit_outcome == "OUT":
                            print(f"[RECORD] record_out(cpu-in-play) bases_before={gs.bases}")
                            gs.record_out()
                            print(f"[RECORD] record_out(cpu-in-play) bases_after={gs.bases}")
                        else:
                            pre = gs.away_score + gs.home_score
                            _runners_in_motion = runners_for_hit(hit_outcome, gs.bases, _base_positions)
                            print(f"[RUNNERS] cpu-in-play count={len(_runners_in_motion)} details={[(r.from_base, r.to_base) for r in _runners_in_motion]}")
                            print(f"[RECORD] record_hit(cpu={hit_outcome}) bases_before={gs.bases}")
                            gs.record_hit(hit_outcome)
                            print(f"[RECORD] record_hit(cpu={hit_outcome}) bases_after={gs.bases}")
                            delta = (gs.away_score + gs.home_score) - pre
                            if delta > 0:
                                run_flash_n  = delta
                                run_flash_ms = 1200.0

                if not _awaiting_play_result:
                    delay = 1500 if at_bat.state in (
                        AtBatState.STRIKEOUT, AtBatState.WALK, AtBatState.IN_PLAY
                    ) else 800
                    pygame.time.set_timer(
                        pygame.USEREVENT + 1 if at_bat.state != AtBatState.ACTIVE
                        else pygame.USEREVENT,
                        delay, loops=1,
                    )

            # ── Ball-in-play physics and fielder pursuit ──────────────────────
            if batter.ball_in_play is not None and batter.ball_in_play.caught_by is None:
                _bip  = batter.ball_in_play
                _bip.update(dt_ms)
                _P_ZONE_R = 60.0
                if not _bip.airborne and not _bip.at_rest:
                    _ball_dist    = math.hypot(_bip.pos.x - _mound_x, _bip.pos.y - _mound_y)
                    _zone_r       = _fence_r * 0.667
                    _infield_set  = {"P", "C", "1B", "2B", "SS", "3B"}
                    _outfield_set = {"LF", "CF", "RF"}
                    _ball_infield = _ball_dist <= _zone_r
                    if (_locked_fielder is not None and (
                            (_locked_fielder in _infield_set and not _ball_infield) or
                            (_locked_fielder in _outfield_set and _ball_infield) or
                            (_locked_fielder == "P" and _ball_dist > _P_ZONE_R))):
                        _locked_fielder = None
                    _candidates   = {a: f for a, f in fielders.items()
                                     if a in (_infield_set if _ball_infield else _outfield_set)
                                     and (a != "P" or _ball_dist <= _P_ZONE_R)}
                    if _candidates:
                        _locked_fielder = min(
                            _candidates,
                            key=lambda a: fielders[a].pos.distance_to(_bip.pos),
                        )
                else:
                    if _locked_fielder == "P" and _bip.passed_pitcher:
                        _locked_fielder = None
                    if _locked_fielder is None:
                        _lp      = _bip.predicted_landing()
                        _lp_dx   = _lp.x - _mound_x
                        _lp_dy   = _lp.y - _mound_y
                        _lp_dist = math.hypot(_lp_dx, _lp_dy)
                        if _lp_dist > _fence_r:
                            _scale = _fence_r / _lp_dist
                            _lp_x  = _mound_x + _lp_dx * _scale
                            _lp_y  = _mound_y + _lp_dy * _scale
                        else:
                            _lp_x, _lp_y = _lp.x, _lp.y
                        _cand = responsible_fielder(
                            _lp_x, _lp_y,
                            plate_pos[0], _mound_x, _mound_y, _fence_r,
                        )
                        _lp_mound_dist = math.hypot(_lp_x - _mound_x, _lp_y - _mound_y)
                        if _cand == "P" and (_bip.passed_pitcher or _lp_mound_dist > _P_ZONE_R):
                            _cand = "SS"
                        _locked_fielder = _cand
                _lf = fielders[_locked_fielder]
                _prev_pos = (_lf.pos.x, _lf.pos.y)
                _lf.pursue(dt_ms, _bip.pos)
                if math.hypot(_lf.pos.x - _mound_x, _lf.pos.y - _mound_y) > _fence_r * 0.95:
                    _lf.pos.x, _lf.pos.y = _prev_pos
                _lf.try_catch(_bip)
            for _f in fielders.values():
                _f.update_confirm(dt_ms)
            if _pending_bip_clear and not _awaiting_play_result and all(f._freeze_ball is None for f in fielders.values()):
                batter.ball_in_play = None
                _pending_bip_clear  = False

            # ── Emergent play resolution (user batting only) ──────────────────
            if _awaiting_play_result:
                _play_resolve_ms += dt_ms
                _bip = batter.ball_in_play
                if _bip is not None:
                    _bd = math.hypot(_bip.pos.x - _mound_x, _bip.pos.y - _mound_y)
                    if _bip.caught_by is None and _bd >= _fence_r:
                        # Fence boundary — HR if airborne, ground rule double if rolling
                        if _bip.airborne:
                            _awaiting_play_result = False
                            print(f"[FLAG] fence-hr = {_awaiting_play_result}")
                            hit_outcome        = "HOMERUN"
                            print(f"[OUTCOME] fence-hr = {hit_outcome}")
                            _runners_in_motion = runners_for_hit("HOMERUN", gs.bases, _base_positions)
                            print(f"[RUNNERS] fence-hr count={len(_runners_in_motion)} details={[(r.from_base, r.to_base) for r in _runners_in_motion]}")
                            pre = gs.away_score + gs.home_score
                            print(f"[RECORD] record_hit('HOMERUN') bases_before={gs.bases}")
                            gs.record_hit("HOMERUN")
                            print(f"[RECORD] record_hit('HOMERUN') bases_after={gs.bases}")
                            delta = (gs.away_score + gs.home_score) - pre
                            if delta > 0:
                                run_flash_n  = delta
                                run_flash_ms = 1200.0
                            pygame.time.set_timer(pygame.USEREVENT + 1, 1500, loops=1)
                        else:
                            # Ground rule double — ball rolled over the fence
                            _awaiting_play_result = False
                            print(f"[FLAG] grd-double = {_awaiting_play_result}")
                            hit_outcome        = "GRD_DOUBLE"
                            print(f"[OUTCOME] grd-double = {hit_outcome}")
                            _runners_in_motion = runners_for_hit("DOUBLE", gs.bases, _base_positions)
                            print(f"[RUNNERS] grd-double count={len(_runners_in_motion)} details={[(r.from_base, r.to_base) for r in _runners_in_motion]}")
                            pre = gs.away_score + gs.home_score
                            print(f"[RECORD] record_hit('DOUBLE',grd) bases_before={gs.bases}")
                            gs.record_hit("DOUBLE")
                            print(f"[RECORD] record_hit('DOUBLE',grd) bases_after={gs.bases}")
                            delta = (gs.away_score + gs.home_score) - pre
                            if delta > 0:
                                run_flash_n  = delta
                                run_flash_ms = 1200.0
                            for _f in fielders.values():
                                _f.reset()
                            pygame.time.set_timer(pygame.USEREVENT + 1, 1500, loops=1)
                    elif (_bip.caught_by is not None
                          and _bip.caught_airborne
                          and _bip.throw_target is None):
                        # Fly out — fielder caught ball in the air; caught_by required
                        _awaiting_play_result = False
                        print(f"[FLAG] fly-out = {_awaiting_play_result}")
                        hit_outcome           = "OUT"
                        print(f"[OUTCOME] fly-out = {hit_outcome}")
                        _runners_in_motion    = []
                        print(f"[RUNNERS] fly-out count=0 details=[]")
                        print(f"[RECORD] record_out(fly-out) bases_before={gs.bases}")
                        gs.record_out()
                        print(f"[RECORD] record_out(fly-out) bases_after={gs.bases}")
                        pygame.time.set_timer(pygame.USEREVENT + 1, 1500, loops=1)
                    elif (_bip.caught_by is not None
                          and not _bip.caught_airborne
                          and _bip.throw_target is None):
                        # Ground catch — fielder has ball; decide throw target and start throw
                        _batter_r = next((r for r in _runners_in_motion if r.from_base == 0), None)
                        if _batter_r and not _batter_r.arrived:
                            _tgt = 1
                        else:
                            _lead = next(
                                (r for r in sorted(_runners_in_motion,
                                                   key=lambda r: -r.to_base)
                                 if r.from_base != 0 and not r.arrived),
                                None,
                            )
                            _tgt = _lead.to_base if _lead else 1
                        _cf = _bip.caught_by
                        _bip.start_throw(
                            _tgt,
                            (round(_cf.pos.x), round(_cf.pos.y)),
                            _base_positions[_tgt],
                        )
                    elif _bip.caught_by is not None and _bip.throw_target is not None:
                        # Throw in progress — caught_by required; advance timer then check race
                        _bip.throw_elapsed_ms += dt_ms
                        _bip.throw_ball_pos()   # advances throw_in_progress flag
                        if not _bip.throw_in_progress and _bip.throw_elapsed_ms >= _bip.throw_time_ms:
                            _tgt    = _bip.throw_target
                            _runner = next(
                                (r for r in _runners_in_motion if r.to_base == _tgt), None
                            )
                            print(f"[THROW] target={_tgt} found_runner={f'{_runner.from_base}→{_runner.to_base}' if _runner is not None else None}")
                            if _runner is not None and not _runner.arrived:
                                # Throw beat runner — OUT; caught_by is not None (guard above)
                                _awaiting_play_result = False
                                print(f"[FLAG] throw-out = {_awaiting_play_result}")
                                hit_outcome           = "OUT"
                                print(f"[OUTCOME] throw-out = {hit_outcome}")
                                _runners_in_motion    = [
                                    r for r in _runners_in_motion if r is not _runner
                                ]
                                print(f"[RUNNERS] throw-out count={len(_runners_in_motion)} details={[(r.from_base, r.to_base) for r in _runners_in_motion]}")
                                print(f"[RECORD] record_out(throw-out) bases_before={gs.bases}")
                                gs.record_out()
                                print(f"[RECORD] record_out(throw-out) bases_after={gs.bases}")
                                pygame.time.set_timer(pygame.USEREVENT + 1, 1500, loops=1)
                            else:
                                # Runner beat throw (or nobody at that base) — SAFE
                                _bd2 = math.hypot(
                                    _bip.pos.x - _mound_x, _bip.pos.y - _mound_y
                                )
                                if _bd2 >= _fence_r * 0.667:
                                    _hit_type = "TRIPLE" if abs(_bip.timing_t - 0.5) <= 0.15 else "DOUBLE"
                                else:
                                    _hit_type = "SINGLE"
                                print(f"[SAFE-BRANCH] _hit_type={_hit_type} _bd2_pos=({round(_bip.pos.x)},{round(_bip.pos.y)})")
                                _awaiting_play_result = False
                                print(f"[FLAG] safe-branch = {_awaiting_play_result}")
                                hit_outcome           = _hit_type
                                print(f"[OUTCOME] safe-branch = {hit_outcome}")
                                if _hit_type != "SINGLE":
                                    _runners_in_motion = runners_for_hit(
                                        _hit_type, gs.bases, _base_positions
                                    )
                                    print(f"[RUNNERS] safe-branch count={len(_runners_in_motion)} details={[(r.from_base, r.to_base) for r in _runners_in_motion]}")
                                pre = gs.away_score + gs.home_score
                                print(f"[RECORD] record_hit(safe={_hit_type}) bases_before={gs.bases}")
                                gs.record_hit(_hit_type)
                                print(f"[RECORD] record_hit(safe={_hit_type}) bases_after={gs.bases}")
                                delta = (gs.away_score + gs.home_score) - pre
                                if delta > 0:
                                    run_flash_n  = delta
                                    run_flash_ms = 1200.0
                                pygame.time.set_timer(pygame.USEREVENT + 1, 1500, loops=1)
                    # else: caught_by is None and ball is in play — wait for fielder to catch
                # Safety timeout — force SAFE/SINGLE after 5 s
                if _play_resolve_ms >= 5000.0 and _awaiting_play_result:
                    _awaiting_play_result = False
                    print(f"[FLAG] timeout = {_awaiting_play_result}")
                    hit_outcome           = "SINGLE"
                    print(f"[OUTCOME] timeout = {hit_outcome}")
                    pre = gs.away_score + gs.home_score
                    print(f"[RECORD] record_hit('SINGLE',timeout) bases_before={gs.bases}")
                    gs.record_hit("SINGLE")
                    print(f"[RECORD] record_hit('SINGLE',timeout) bases_after={gs.bases}")
                    delta = (gs.away_score + gs.home_score) - pre
                    if delta > 0:
                        run_flash_n  = delta
                        run_flash_ms = 1200.0
                    pygame.time.set_timer(pygame.USEREVENT + 1, 1500, loops=1)

                # Flush any deferred bip clear — defer one more frame so ball draws this frame
                if not _awaiting_play_result and _pending_bip_clear:
                    _bip_clear_next_frame = True

            if _runners_in_motion:
                for _r in _runners_in_motion:
                    _r.update(dt_ms, _base_positions)
                # Commit arriving runners to gs.bases.
                # Sets first, then clears — excluding any from-base that another
                # arriving runner is simultaneously moving into.
                _arriving = [r for r in _runners_in_motion if r.arrived]
                if _arriving:
                    _arrive_to   = {r.to_base   for r in _arriving if 1 <= r.to_base   <= 3}
                    _arrive_from = {r.from_base  for r in _arriving if 1 <= r.from_base <= 3}
                    for _b in _arrive_to:
                        gs.bases[_b - 1] = True
                    for _b in (_arrive_from - _arrive_to):
                        gs.bases[_b - 1] = False
                _runners_in_motion = [_r for _r in _runners_in_motion if not _r.arrived]
                print(f"[RUNNERS] commit-on-arrival count={len(_runners_in_motion)} details={[(r.from_base, r.to_base) for r in _runners_in_motion]}")

        if side_msg and pitcher.state != PitchState.IDLE:
            side_msg = None

        # ── Draw ──────────────────────────────────────────────────────────────
        _moving = {abbr for abbr, f in fielders.items()
                   if (round(f.pos.x), round(f.pos.y)) != (round(f.home.x), round(f.home.y))}
        renderer.draw(screen, highlight=cycle[hl_index], skip=_moving or None)
        _draw_strike_zone(screen, plate_pos)

        # Pitch trail + ball (suppressed on contact)
        contacted = batter.result in (SwingResult.HIT, SwingResult.FOUL)
        if not contacted:
            trail = pitcher.trail
            for i, pt in enumerate(trail):
                alpha  = int(200 * i / max(len(trail), 1))
                radius = max(1, 2 * i // max(len(trail), 1))
                col    = pitcher.pitch_def.color
                dimmed = tuple(int(c * alpha / 200) for c in col)
                pygame.draw.circle(screen, dimmed, pt, radius)
            if pitcher.ball_pos:
                pygame.draw.circle(screen, (255, 255, 220), pitcher.ball_pos, 5)
                pygame.draw.circle(screen, (200, 180, 100), pitcher.ball_pos, 5, 1)

        # Batted ball: yellow dot for non-OUT hits when no physics ball is active.
        # OUT results use the fielder-catch animation; _draw_caught_ball is retired.
        if batter.hit_ball_pos and batter.ball_in_play is None and hit_outcome != "OUT":
            pygame.draw.circle(screen, (255, 230,  60), batter.hit_ball_pos, 5)
            pygame.draw.circle(screen, (200, 160,  40), batter.hit_ball_pos, 5, 1)

        # Physics ball: shadow at ground position, ball drawn elevated by height
        if batter.ball_in_play is not None and batter.ball_in_play.caught_by is None:
            _bip = batter.ball_in_play
            _bx  = round(_bip.pos.x)
            _by  = round(_bip.pos.y)
            _bh  = round(_bip.height)
            _shadow = pygame.Surface((14, 7), pygame.SRCALPHA)
            _shadow.fill((0, 0, 0, 90))
            screen.blit(_shadow, (_bx - 7, _by - 3))
            pygame.draw.circle(screen, (255, 230,  60), (_bx, _by - _bh), 5)
            pygame.draw.circle(screen, (200, 160,  40), (_bx, _by - _bh), 5, 1)

        _moving_dests = {r.to_base for r in _runners_in_motion if r.to_base in (1, 2, 3)}
        _draw_field_runners(screen, gs, renderer, _moving_dests or None)
        for _r in _runners_in_motion:
            _draw_runner(screen, (round(_r.pos.x), round(_r.pos.y)), False)

        if not any(r.from_base == 0 for r in _runners_in_motion):
            _draw_batter(screen, batter)

        # Fielders in motion + catch-confirmation dot
        _had_throw = (batter.ball_in_play is not None
                      and batter.ball_in_play.throw_time_ms > 0)
        for _f in fielders.values():
            _fp = (round(_f.pos.x), round(_f.pos.y))
            _hp = (round(_f.home.x), round(_f.home.y))
            if _fp != _hp:
                _draw_runner(screen, _fp, False)
            if _f.confirm_visible and hit_outcome == "OUT" and not _had_throw and not _awaiting_play_result:
                pygame.draw.circle(screen, (80, 255, 100), (_fp[0], _fp[1] - 22), 5)

        # Ball in flight to base (thrown ball)
        if _awaiting_play_result and batter.ball_in_play is not None:
            _tbp = batter.ball_in_play.throw_ball_pos()
            if _tbp is not None:
                pygame.draw.circle(screen, (255, 255, 255), _tbp, 4)
                pygame.draw.circle(screen, (180, 180, 160), _tbp, 4, 1)

        # Ball held in fielder's glove after catch — suppressed while throw is in flight
        if (batter.ball_in_play is not None
                and batter.ball_in_play.caught_by is not None
                and not batter.ball_in_play.throw_in_progress):
            _cf  = batter.ball_in_play.caught_by
            _cfx = round(_cf.pos.x) + 5
            _cfy = round(_cf.pos.y) - 10
            pygame.draw.circle(screen, (255, 230,  60), (_cfx, _cfy), 4)
            pygame.draw.circle(screen, (200, 160,  40), (_cfx, _cfy), 4, 1)

        if side == Side.USER_BATTING and gs.phase == Phase.PLAYING:
            _no_flash = (hit_outcome is None and umpire_call is None
                         and batter.result == SwingResult.NONE
                         and side_msg is None)
            if _no_flash:
                _draw_pci(screen, pci_x, pci_y, font_small)

        # ── HUD strip ─────────────────────────────────────────────────────────
        strip = pygame.Surface((SCREEN_W, 48), pygame.SRCALPHA)
        strip.fill((0, 0, 0, 170))
        screen.blit(strip, (0, 0))

        if side == Side.USER_BATTING:
            hint = "Z CONTACT  X REG  C POWER  ← → POS  Q QUIT  (CPU pitching)"
        else:
            hint = "F FAST  C CURVE  X CHANGE  SPACE PITCH  ← → POS  Q QUIT"
        screen.blit(font_small.render(hint, False, (140, 140, 120)), (12, 26))

        count_surf = font_count.render(at_bat.display_string(), False, (255, 255, 255))
        count_x    = (SCREEN_W - count_surf.get_width()) // 2
        screen.blit(count_surf, (count_x, 4))

        side_label = "BATTING"  if side == Side.USER_BATTING  else "PITCHING"
        side_col   = (100, 255, 140) if side == Side.USER_BATTING else (255, 200, 100)
        screen.blit(font_small.render(side_label, False, side_col),
                    (count_x + count_surf.get_width() + 10, 10))

        _draw_scoreboard(screen, font_small, gs)
        _draw_pitch_badge(screen, font_big, font_small, pitcher)

        if pitcher.state == PitchState.WINDUP:
            _draw_windup_bar(screen, pitcher, plate_pos,
                             show_sweet_spot=(side == Side.USER_PITCHING))

        # Run-scored flash (independent, drawn below HUD strip)
        if run_flash_ms > 0:
            label = f"+{run_flash_n} RUN!" if run_flash_n == 1 else f"+{run_flash_n} RUNS!"
            _draw_run_flash(screen, label)

        # Outcome flashes — priority order
        if gs.phase == Phase.GAME_OVER:
            _draw_game_over(screen, gs)
        elif at_bat.state == AtBatState.STRIKEOUT:
            _draw_flash(screen, "STRIKEOUT!", (255, 70, 70))
        elif at_bat.state == AtBatState.WALK:
            _draw_flash(screen, "WALK!", (100, 255, 140))
        elif hit_outcome is not None:
            if hit_outcome == "OUT":
                _lbl = "OUT!"
            elif hit_outcome == "GRD_DOUBLE":
                _lbl = "GROUND RULE DOUBLE!"
            else:
                _lbl = f"{hit_outcome}!"
            _draw_outcome_corner(screen, _lbl, _HIT_FLASH_COL[hit_outcome])
        elif batter.result == SwingResult.STRIKE:
            _draw_flash(screen, "STRIKE", (255, 70, 70))
        elif batter.result == SwingResult.FOUL:
            _draw_flash(screen, "FOUL", (255, 200, 40))
        elif umpire_call:
            _draw_flash(screen, umpire_call, _UMPIRE_COL[umpire_call])
        elif side_msg:
            _draw_flash(screen, side_msg, (255, 216, 0))

        if waiting_for_ready and not _runners_in_motion and side == Side.USER_BATTING:
            _draw_ready_prompt(screen, plate_pos, font_big)

        if paused:
            _draw_pause_menu(screen, menu_cursor, menu_submode, menu_sim_log,
                             menu_half_lbl, gs, font_small, font_big)

        pygame.display.flip()

    pygame.quit()
    sys.exit()


# ── HUD helpers ───────────────────────────────────────────────────────────────

def _draw_scoreboard(screen: pygame.Surface,
                     font_small: pygame.font.Font,
                     gs: GameState) -> None:
    """
    Scoreboard in the top-left of the HUD strip.

    Layout (left→right, single row):
      [inning + scores text]  [18px gap]  [3 out circles]  [22px gap]  [bases diamond]
    The out circles and bases diamond are drawn as primitives with clear separation.
    """
    half_sym   = "▲" if gs.is_top_half else "▼"   # ▲ / ▼
    score_text = f"{half_sym}{gs.inning}  AWAY {gs.away_score}  HOME {gs.home_score}"
    surf       = font_small.render(score_text, False, (220, 220, 180))

    x, y   = 12, 5
    cy     = y + surf.get_height() // 2   # vertical centre of this row
    screen.blit(surf, (x, y))

    # Outs: 3 circles, radius 5, spaced 16px centre-to-centre
    ox = x + surf.get_width() + 18
    for i in range(3):
        cx_dot = ox + i * 16
        col    = (220, 60, 60) if i < gs.outs else (55, 55, 45)
        pygame.draw.circle(screen, col,          (cx_dot, cy), 5)
        pygame.draw.circle(screen, (150, 150, 110), (cx_dot, cy), 5, 1)

    # Bases diamond: vertically aligned with the score text row (cy),
    # horizontally 30px clear of the last out-circle.
    bx   = ox + 2 * 16 + 30
    _draw_bases_indicator(screen, bx, cy, gs.bases)


def _draw_field_runners(screen: pygame.Surface,
                        gs: GameState,
                        renderer: "FieldRenderer",
                        suppress: set = None) -> None:
    """Draw a standing runner sprite on each occupied base from gs.bases.

    suppress is a set of base numbers (1/2/3) whose static sprite should be
    skipped because an animated runner is still en route there.
    """
    base_positions = [renderer.first, renderer.second, renderer.third]
    for i, occupied in enumerate(gs.bases):
        if occupied and (suppress is None or (i + 1) not in suppress):
            _draw_runner(screen, base_positions[i], True)


def _draw_bases_indicator(screen: pygame.Surface,
                          cx: int, cy: int,
                          bases: list[bool]) -> None:
    """
    Tiny rotated-square diamond.  bases = [on_1B, on_2B, on_3B].

    Positions (offsets from centre) — kept small so the diamond fits
    within the score-text row height (~18 px) without touching the hint row.
      1B → (+8,  0)   right
      2B → ( 0, -8)   top
      3B → (-8,  0)   left
      HP → ( 0, +5)   bottom-centre (always empty, just for shape)
    """
    r       = 3
    filled  = (255, 216,   0)
    empty   = ( 55,  55,  45)
    outline = (150, 150, 110)
    spots   = [
        (cx + 8, cy,     bases[0]),   # 1B
        (cx,     cy - 8, bases[1]),   # 2B
        (cx - 8, cy,     bases[2]),   # 3B
        (cx,     cy + 5, False),      # home plate marker
    ]
    for bx, by, occupied in spots:
        col = filled if occupied else empty
        pygame.draw.rect(screen, col,     (bx - r, by - r, r * 2, r * 2))
        pygame.draw.rect(screen, outline, (bx - r, by - r, r * 2, r * 2), 1)


def _draw_caught_ball(screen: pygame.Surface, pos: tuple) -> None:
    """
    'Glove catching the ball' visual for OUT results.
    A dark-brown glove circle with the ball (white dot) nestled inside,
    replacing the normal yellow batted ball so the player can tell at a
    glance the ball was caught — not a hit flying into the outfield.
    """
    bx, by = pos
    # Glove: bright tan/leather circle — high contrast against dark grass
    pygame.draw.circle(screen, (220, 180, 130), (bx, by), 9)
    pygame.draw.circle(screen, (160, 110,  60), (bx, by), 9, 2)
    # Ball nestled in glove: small off-white circle
    pygame.draw.circle(screen, (225, 220, 200), (bx - 2, by - 2), 4)
    pygame.draw.circle(screen, (160, 140, 110), (bx - 2, by - 2), 4, 1)


def _draw_outcome_corner(screen: pygame.Surface, text: str, col: tuple) -> None:
    """Persistent bottom-left corner badge for IN_PLAY outcomes (hit/out)."""
    font = _hud_font(30)
    surf = font.render(text, False, col)
    tw, th = surf.get_size()
    pad = 8
    x   = 12
    y   = SCREEN_H - th - pad * 2 - 12
    bg  = pygame.Surface((tw + pad * 2, th + pad), pygame.SRCALPHA)
    bg.fill((0, 0, 0, 210))
    screen.blit(bg,   (x - pad, y - pad // 2))
    screen.blit(surf, (x, y))


def _draw_run_flash(screen: pygame.Surface, text: str) -> None:
    """Small gold banner just below the HUD strip — appears alongside main flashes."""
    font = _hud_font(26)
    surf = font.render(text, False, (255, 216, 0))
    tw, th = surf.get_size()
    x   = (SCREEN_W - tw) // 2
    y   = 54   # just below the 48px HUD strip
    pad = 6
    bg  = pygame.Surface((tw + pad * 2, th + pad), pygame.SRCALPHA)
    bg.fill((0, 0, 0, 185))
    screen.blit(bg,   (x - pad, y - pad // 2))
    screen.blit(surf, (x, y))


def _draw_pitch_badge(screen: pygame.Surface,
                      font_big: pygame.font.Font,
                      font_small: pygame.font.Font,
                      pitcher: Pitcher) -> None:
    name       = pitcher.selected
    col        = _BADGE_COL[name]
    state      = pitcher.state.name
    name_surf  = font_big.render(name,  False, col)
    state_surf = font_small.render(state, False, (160, 160, 160))
    pad = 10
    x   = SCREEN_W - max(name_surf.get_width(), state_surf.get_width()) - pad
    screen.blit(name_surf,  (x, 5))
    screen.blit(state_surf, (x, 21))


def _draw_windup_bar(screen: pygame.Surface,
                     pitcher: Pitcher,
                     plate_pos: tuple,
                     show_sweet_spot: bool = False) -> None:
    bw   = 80
    bh   = 6
    bx   = plate_pos[0] - bw // 2
    by   = plate_pos[1] - 24
    fill = int(bw * pitcher.windup_progress)
    col  = _BADGE_COL[pitcher.selected]
    pygame.draw.rect(screen, (40, 40, 40),    (bx, by, bw,   bh))
    pygame.draw.rect(screen, col,             (bx, by, fill, bh))
    if show_sweet_spot:
        gz_x = bx + int(bw * 0.75)
        gz_w = int(bw * 0.90) - int(bw * 0.75)
        pygame.draw.rect(screen, (60, 200, 80), (gz_x, by, gz_w, bh))
    pygame.draw.rect(screen, (180, 180, 180), (bx, by, bw,   bh), 1)


def _draw_batter(screen: pygame.Surface, batter: Batter) -> None:
    x, y = batter.box_pos
    sh = pygame.Surface((14, 5), pygame.SRCALPHA)
    sh.fill((0, 0, 0, 80))
    screen.blit(sh, (x - 7, y + 4))
    for lx in (x - 4, x):
        pygame.draw.rect(screen, (8, 8, 8),    (lx,    y + 3, 4, 2))
    for lx in (x - 3, x + 1):
        pygame.draw.rect(screen, (24, 24, 80), (lx,    y - 1, 2, 5))
    pygame.draw.rect(screen, (240, 240, 240),  (x - 4, y - 9, 8, 8))
    pygame.draw.rect(screen, (60,  60,  180),  (x - 1, y - 8, 2, 4))
    pygame.draw.rect(screen,   (220, 178, 128),(x - 1, y - 11, 2, 2))
    pygame.draw.circle(screen, (220, 178, 128),(x, y - 14), 4)
    pygame.draw.arc(screen, (18, 18, 128),
                    pygame.Rect(x - 4, y - 18, 9, 9), 0, math.pi, 4)
    pygame.draw.rect(screen, (18, 18, 128),    (x - 4, y - 13, 8, 2))
    is_swinging = batter.state == SwingState.SWINGING
    t       = batter.swing_progress if is_swinging else 0.0
    bat_tip = (x + round(14 - 10 * t), y + round(7 - 22 * t))
    bat_col = (255, 210, 80) if is_swinging else (190, 130, 55)
    pygame.draw.line(screen,   bat_col, (x + 2, y - 4), bat_tip, 2)
    pygame.draw.circle(screen, bat_col, bat_tip, 2)


def _draw_runner(screen: pygame.Surface, pos: tuple, at_base: bool) -> None:
    x, y = pos
    sh = pygame.Surface((14, 5), pygame.SRCALPHA)
    sh.fill((0, 0, 0, 80))
    screen.blit(sh, (x - 7, y + 4))
    if at_base:
        for lx in (x - 3, x + 1):
            pygame.draw.rect(screen, (24, 24, 80), (lx, y - 1, 2, 5))
    else:
        pygame.draw.rect(screen, (24, 24, 80), (x - 4, y + 1, 2, 5))
        pygame.draw.rect(screen, (24, 24, 80), (x + 1, y - 2, 2, 5))
    for lx in (x - 5, x):
        pygame.draw.rect(screen, (8, 8, 8), (lx, y + 4, 4, 2))
    body_x = x - 3 if not at_base else x - 4
    pygame.draw.rect(screen, (240, 240, 240), (body_x,     y - 9, 8, 8))
    pygame.draw.rect(screen, (60,  60,  180), (body_x + 3, y - 8, 2, 4))
    head_x = x + (2 if not at_base else 0)
    pygame.draw.rect(screen,   (220, 178, 128), (head_x - 1, y - 11, 2, 2))
    pygame.draw.circle(screen, (220, 178, 128), (head_x, y - 14), 4)
    pygame.draw.arc(screen, (18, 18, 128),
                    pygame.Rect(head_x - 4, y - 18, 9, 9), 0, math.pi, 4)
    pygame.draw.rect(screen, (18, 18, 128), (head_x - 4, y - 13, 8, 2))
    if at_base:
        pygame.draw.circle(screen, (255, 216, 0), (x, y + 6), 3, 1)


def _draw_ready_prompt(screen: pygame.Surface,
                       plate_pos: tuple,
                       font: pygame.font.Font) -> None:
    text = "PRESS ENTER WHEN READY"
    surf = font.render(text, False, (255, 216, 0))
    tw, th = surf.get_size()
    px, py = plate_pos
    x   = px - tw // 2
    y   = py - 58
    pad = 8
    bg  = pygame.Surface((tw + pad * 2, th + pad), pygame.SRCALPHA)
    bg.fill((0, 0, 0, 160))
    screen.blit(bg,   (x - pad, y - pad // 2))
    screen.blit(surf, (x, y))


def _draw_strike_zone(screen: pygame.Surface, plate_pos: tuple) -> None:
    px, py = plate_pos
    w      = _STRIKE_ZONE_HALF * 2
    top    = py - 12
    h      = 16
    surf   = pygame.Surface((w, h), pygame.SRCALPHA)
    surf.fill((255, 255, 255, 18))
    pygame.draw.rect(surf, (255, 255, 255, 70), (0, 0, w, h), 1)
    screen.blit(surf, (px - _STRIKE_ZONE_HALF, top))


def _draw_pci(screen: pygame.Surface, cx: float, cy: float,
              font: pygame.font.Font) -> None:
    w, h = _PCI_SIZES["REGULAR"]
    rx   = round(cx) - w // 2
    ry   = round(cy) - h // 2
    fill = pygame.Surface((w, h), pygame.SRCALPHA)
    fill.fill((255, 216, 0, 55))
    screen.blit(fill, (rx, ry))
    pygame.draw.rect(screen, (255, 216, 0), (rx, ry, w, h), 1)

    items = [("Z", _PCI_SIZES["CONTACT"]),
             ("X", _PCI_SIZES["REGULAR"]),
             ("C", _PCI_SIZES["POWER"])]
    gap   = 5
    surfs = [(font.render(lbl, False, (170, 170, 150)), bw, bh)
             for lbl, (bw, bh) in items]
    total_w = sum(s.get_width() + 2 + bw + gap for s, bw, bh in surfs) - gap
    lx = round(cx) - total_w // 2
    ly = ry + h + 4
    for txt_s, bw, bh in surfs:
        th  = txt_s.get_height()
        mid = ly + max(th, bh) // 2
        screen.blit(txt_s, (lx, mid - th // 2))
        bx = lx + txt_s.get_width() + 2
        pygame.draw.rect(screen, (170, 170, 150), (bx, mid - bh // 2, bw, bh), 1)
        lx = bx + bw + gap


def _draw_flash(screen: pygame.Surface, text: str, col: tuple) -> None:
    font = _hud_font(52)
    surf = font.render(text, False, col)
    tw, th = surf.get_size()
    x   = (SCREEN_W - tw) // 2
    y   = SCREEN_H // 2 - th // 2
    pad = 14
    bg  = pygame.Surface((tw + pad * 2, th + pad), pygame.SRCALPHA)
    bg.fill((0, 0, 0, 190))
    screen.blit(bg,   (x - pad, y - pad // 2))
    screen.blit(surf, (x, y))


_MENU_OPTIONS = ["Resume", "Sim This Half-Inning", "Sim Whole Game", "Quit"]


def _wrap_text(text: str, font: pygame.font.Font, max_width: int) -> list:
    words, lines, current = text.split(" "), [], ""
    for word in words:
        test = (current + " " + word).strip()
        if font.size(test)[0] <= max_width:
            current = test
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or [text]


def _draw_centered_panel(screen: pygame.Surface, lines: list) -> None:
    spacer_h       = 10
    pad_x, pad_y   = 32, 20
    rendered       = []
    total_h        = 0
    for item in lines:
        if item is None:
            rendered.append(None)
            total_h += spacer_h
        else:
            text, font, col = item
            surf = font.render(text, False, col)
            rendered.append(surf)
            total_h += surf.get_height() + 4
    max_w   = max((s.get_width() for s in rendered if s is not None), default=200)
    panel_w = min(max_w + pad_x * 2, SCREEN_W - 16)
    panel_h = total_h + pad_y * 2
    panel_x = (SCREEN_W - panel_w) // 2
    panel_y = SCREEN_H  // 2 - panel_h // 2
    bg = pygame.Surface((panel_w, panel_h), pygame.SRCALPHA)
    bg.fill((0, 0, 0, 215))
    pygame.draw.rect(bg, (160, 160, 160, 120), (0, 0, panel_w, panel_h), 1)
    screen.blit(bg, (panel_x, panel_y))
    cx = SCREEN_W // 2
    y  = panel_y + pad_y
    for item, surf in zip(lines, rendered):
        if surf is None:
            y += spacer_h
        else:
            screen.blit(surf, (cx - surf.get_width() // 2, y))
            y += surf.get_height() + 4


def _draw_pause_menu(
    screen:      pygame.Surface,
    cursor:      int,
    submode:     str,
    sim_log,
    half_lbl:    str,
    gs:          GameState,
    font_small:  pygame.font.Font,
    font_big:    pygame.font.Font,
) -> None:
    overlay = pygame.Surface((SCREEN_W, SCREEN_H), pygame.SRCALPHA)
    overlay.fill((0, 0, 0, 180))
    screen.blit(overlay, (0, 0))
    wrap_w = SCREEN_W - 80

    if submode == "NORMAL":
        lines: list = [("PAUSED", font_big, (255, 216, 0)), None]
        for i, opt in enumerate(_MENU_OPTIONS):
            col    = (255, 216, 0) if i == cursor else (255, 255, 255)
            prefix = "▶ " if i == cursor else "  "
            lines.append((prefix + opt, font_small, col))
        _draw_centered_panel(screen, lines)

    elif submode == "CONFIRM":
        lines = [
            ("Sim the rest of the game?", font_big,   (255, 255, 255)),
            ("This skips to the end.",    font_small,  (180, 180, 180)),
            None,
            ("ENTER = Yes   ESC = No",    font_small,  (255, 216, 0)),
        ]
        _draw_centered_panel(screen, lines)

    elif submode == "SUM_HALF":
        lines = [(f"{half_lbl} SIMULATED", font_big, (255, 216, 0)), None]
        body  = ", ".join(sim_log) if sim_log else "(no plays)"
        for ln in _wrap_text(body, font_small, wrap_w):
            lines.append((ln, font_small, (255, 255, 255)))
        lines += [None, ("ENTER to continue", font_small, (140, 140, 120))]
        _draw_centered_panel(screen, lines)

    elif submode == "SUM_GAME":
        header = f"GAME SIMULATED — FINAL: AWAY {gs.away_score}  HOME {gs.home_score}"
        lines = []
        for ln in _wrap_text(header, font_small, wrap_w):
            lines.append((ln, font_small, (255, 216, 0)))
        lines.append(None)
        if sim_log:
            for label, log_list in sim_log.items():
                entry = f"{label}: {', '.join(log_list)}"
                for ln in _wrap_text(entry, font_small, wrap_w):
                    lines.append((ln, font_small, (255, 255, 255)))
        lines += [None, ("ENTER to continue", font_small, (140, 140, 120))]
        _draw_centered_panel(screen, lines)


def _draw_game_over(screen: pygame.Surface, gs: GameState) -> None:
    font_large = _hud_font(52)
    font_med   = _hud_font(28)
    font_hint  = _hud_font(18)
    overlay = pygame.Surface((SCREEN_W, SCREEN_H), pygame.SRCALPHA)
    overlay.fill((0, 0, 0, 160))
    screen.blit(overlay, (0, 0))
    go_surf  = font_large.render("GAME OVER", False, (255, 216, 0))
    scr_surf = font_med.render(
        f"AWAY {gs.away_score}  –  HOME {gs.home_score}", False, (255, 255, 255))
    gx = (SCREEN_W - go_surf.get_width())  // 2
    gy = SCREEN_H // 2 - go_surf.get_height()
    sx = (SCREEN_W - scr_surf.get_width()) // 2
    sy = gy + go_surf.get_height() + 10
    screen.blit(go_surf,  (gx, gy))
    screen.blit(scr_surf, (sx, sy))
    enter_surf = font_hint.render("ENTER — Play Again", False, (100, 255, 140))
    quit_surf  = font_hint.render("Q — Quit",           False, (200, 200, 200))
    ey = sy + scr_surf.get_height() + 24
    screen.blit(enter_surf, ((SCREEN_W - enter_surf.get_width()) // 2, ey))
    screen.blit(quit_surf,  ((SCREEN_W - quit_surf.get_width())  // 2,
                              ey + enter_surf.get_height() + 6))


if __name__ == "__main__":
    main()
