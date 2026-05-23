"""
field.py  –  Static field renderer + player position display.

Draws the baseball diamond, outfield, warning track, and all nine
defensive positions as small pixel-art sprites with position labels.
No game logic lives here; this module is pure rendering.

Public API
----------
    renderer = FieldRenderer(screen_w, screen_h)
    renderer.draw(surface)                  # draw every frame
    renderer.draw(surface, highlight="SS")  # gold ring on one position
    x, y = renderer.screen_pos(pos)        # FieldPosition → pixel coords
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field as _dc_field
from typing import List, Optional, Tuple

import pygame

# ── Retro colour palette (NES-inspired, 16-colour feel) ─────────────────────

PAL: dict[str, Tuple[int, int, int]] = {
    # Environment
    "bg":           (  8,  32,  10),   # beyond the outfield wall / stands
    "fence":        ( 72,  48,  24),   # outfield wall ring
    "grass_out":    ( 22,  98,  28),   # outfield grass (dark)
    "grass_stripe": ( 30, 114,  38),   # alternating mow stripe (lighter)
    "warning":      (148,  84,  28),   # warning track
    "dirt":         (172, 112,  52),   # infield dirt
    "dirt_dark":    (130,  82,  32),   # base paths / mound rubber
    "mound":        (160, 106,  48),   # pitching mound
    "base":         (252, 248, 218),   # base white
    "chalk":        (212, 210, 192),   # foul lines / batter's box chalk
    # Players
    "skin":         (220, 178, 128),
    "helmet":       ( 18,  18, 128),   # navy
    "jersey_home":  (240, 240, 240),   # white home uniform
    "pants":        (228, 228, 222),
    # UI
    "highlight":    (255, 216,   0),   # gold selection ring / label
    "label_fg":     (255, 255, 255),
}

# ── Field-position data ──────────────────────────────────────────────────────

@dataclass
class FieldPosition:
    """
    One of the nine defensive positions.

    rx, ry are in units of *base_dist* (the pixel distance from the
    diamond centre to each base corner):
        rx  > 0  →  toward first base  (screen-right)
        ry  > 0  →  toward home plate  (screen-down)
        ry  < 0  →  toward outfield    (screen-up)
    """
    abbr:       str
    name:       str
    rx:         float
    ry:         float
    jersey_col: Tuple[int, int, int] = _dc_field(
        default_factory=lambda: PAL["jersey_home"]
    )


POSITIONS: List[FieldPosition] = [
    #            abbr   name              rx      ry
    FieldPosition("P",  "PITCHER",        0.00,   0.00),
    FieldPosition("C",  "CATCHER",        0.00,   1.28),
    FieldPosition("1B", "FIRST BASE",     0.90,   0.16),
    FieldPosition("2B", "SECOND BASE",    0.46,  -0.56),
    FieldPosition("SS", "SHORTSTOP",     -0.46,  -0.56),
    FieldPosition("3B", "THIRD BASE",    -0.90,   0.16),
    FieldPosition("LF", "LEFT FIELD",    -1.80,  -1.52),
    FieldPosition("CF", "CENTER FIELD",   0.00,  -2.08),
    FieldPosition("RF", "RIGHT FIELD",    1.80,  -1.52),
]

# ── Renderer ─────────────────────────────────────────────────────────────────

class FieldRenderer:
    """Renders a top-down retro baseball field with player-position markers."""

    def __init__(self, screen_w: int, screen_h: int) -> None:
        self.W, self.H = screen_w, screen_h

        # ── Diamond geometry ───────────────────────────────────────────────
        # Centre of the infield square; home plate hangs below it.
        # cy is pushed toward the bottom half so the outfield has room above.
        self.cx = screen_w // 2
        self.cy = int(screen_h * 0.60)
        self.d  = int(min(screen_w, screen_h) * 0.175)   # pixels per base-unit

        cx, cy, d = self.cx, self.cy, self.d
        self.home   = (cx,     cy + d)   # bottom  – home plate
        self.first  = (cx + d, cy    )   # right   – first base
        self.second = (cx,     cy - d)   # top     – second base
        self.third  = (cx - d, cy    )   # left    – third base

        # ── Prebuilt surfaces (rebuilt only on construction / resize) ──────
        self._font        = _load_font(8)
        self._field_surf  = self._build_field_surface()
        self._scan_surf   = self._build_scanline_surface()

    # ── Public API ────────────────────────────────────────────────────────────

    def draw(self, target: pygame.Surface,
             highlight: Optional[str] = None,
             skip: Optional[set] = None) -> None:
        """
        Blit the field, all player markers, and the CRT scanline overlay
        onto *target*.  Pass highlight='SS' to draw a gold ring on that spot.
        Pass skip={'LF','CF'} to omit those position sprites (e.g. when a
        moving fielder sprite is being drawn separately by the caller).
        """
        target.blit(self._field_surf, (0, 0))
        self._draw_all_players(target, highlight, skip)
        target.blit(self._scan_surf, (0, 0), special_flags=pygame.BLEND_RGB_MULT)

    def screen_pos(self, pos: FieldPosition) -> Tuple[int, int]:
        """Return the screen-pixel centre for a FieldPosition."""
        return (
            self.cx + round(pos.rx * self.d),
            self.cy + round(pos.ry * self.d),
        )

    # ── Field surface (built once) ────────────────────────────────────────────

    def _build_field_surface(self) -> pygame.Surface:
        surf = pygame.Surface((self.W, self.H))
        cx, cy, d = self.cx, self.cy, self.d

        # Background (seats / sky beyond the wall)
        surf.fill(PAL["bg"])

        # Outfield: wall ring → grass → warning track ring → inner grass
        fence_r  = int(d * 2.90)
        wtrack_r = fence_r - 6
        inner_r  = wtrack_r - 18

        pygame.draw.circle(surf, PAL["fence"],     (cx, cy), fence_r)
        pygame.draw.circle(surf, PAL["grass_out"], (cx, cy), wtrack_r)
        pygame.draw.circle(surf, PAL["warning"],   (cx, cy), wtrack_r)
        pygame.draw.circle(surf, PAL["grass_out"], (cx, cy), inner_r)

        # Mown-grass stripes (alternating vertical bands, masked to circle)
        self._blit_grass_stripes(surf, cx, cy, inner_r)

        # Foul lines from home plate outward
        for corner in (self.first, self.third):
            self._draw_foul_line(surf, self.home, corner)

        # Infield dirt circle
        pygame.draw.circle(surf, PAL["dirt"], (cx, cy), int(d * 1.30))

        # Base paths: thick dirt underlay + thin chalk stripe
        bases = [self.home, self.first, self.second, self.third, self.home]
        for a, b in zip(bases, bases[1:]):
            pygame.draw.line(surf, PAL["dirt_dark"], a, b, 20)
        for a, b in zip(bases, bases[1:]):
            pygame.draw.line(surf, PAL["chalk"],     a, b,  2)

        # Pitching mound
        pygame.draw.circle(surf, PAL["mound"],     (cx, cy), 17)
        pygame.draw.circle(surf, PAL["dirt_dark"], (cx, cy),  5)   # rubber

        # Home plate, bases, batter's boxes
        self._draw_home_plate(surf)
        for bp in (self.first, self.second, self.third):
            self._draw_base(surf, bp, 10)
        self._draw_batters_box(surf)

        return surf

    # ── Field detail helpers ───────────────────────────────────────────────

    def _draw_foul_line(self, surf: pygame.Surface,
                        p1: Tuple[int, int], p2: Tuple[int, int]) -> None:
        dx, dy = p2[0] - p1[0], p2[1] - p1[1]
        dist = math.hypot(dx, dy)
        if dist < 1:
            return
        s   = 2600 / dist
        end = (int(p1[0] + dx * s), int(p1[1] + dy * s))
        pygame.draw.line(surf, PAL["chalk"], p1, end, 2)

    def _draw_home_plate(self, surf: pygame.Surface) -> None:
        """Five-sided home plate (pentagon)."""
        x, y = self.home
        s = 9
        pts = [
            (x - s, y - 3),
            (x,     y - s - 3),
            (x + s, y - 3),
            (x + s, y + s // 2),
            (x - s, y + s // 2),
        ]
        pygame.draw.polygon(surf, PAL["base"],      pts)
        pygame.draw.polygon(surf, PAL["dirt_dark"], pts, 1)

    def _draw_base(self, surf: pygame.Surface,
                   pos: Tuple[int, int], size: int) -> None:
        """Diamond-rotated square for first/second/third base."""
        x, y = pos
        pts = [(x, y - size), (x + size, y), (x, y + size), (x - size, y)]
        pygame.draw.polygon(surf, PAL["base"],      pts)
        pygame.draw.polygon(surf, PAL["dirt_dark"], pts, 1)

    def _draw_batters_box(self, surf: pygame.Surface) -> None:
        x, y = self.home
        bw, bh, gap = 22, 34, 12
        for side in (-1, 1):
            lx = x + side * gap - (bw if side < 0 else 0)
            ly = y - bh // 2 - 4
            pygame.draw.rect(surf, PAL["chalk"], (lx, ly, bw, bh), 1)

    def _blit_grass_stripes(self, surf: pygame.Surface,
                             cx: int, cy: int, radius: int) -> None:
        """
        Draw alternating lighter-green vertical mow stripes, clipped to the
        outfield circle using a per-pixel-alpha mask (BLEND_RGBA_MIN).
        """
        stripe_w    = 28
        stripe_surf = pygame.Surface((self.W, self.H), pygame.SRCALPHA)
        stripe_surf.fill((0, 0, 0, 0))   # start fully transparent

        x    = cx - radius
        even = True
        while x < cx + radius:
            if even:
                pygame.draw.rect(
                    stripe_surf,
                    (*PAL["grass_stripe"], 255),
                    (x, cy - radius, stripe_w, radius * 2),
                )
            x    += stripe_w
            even  = not even

        # Circle mask: white inside, transparent outside
        mask = pygame.Surface((self.W, self.H), pygame.SRCALPHA)
        mask.fill((0, 0, 0, 0))
        pygame.draw.circle(mask, (255, 255, 255, 255), (cx, cy), radius)

        # BLEND_RGBA_MIN keeps minimum of each channel per pixel:
        #   stripe pixel (R,G,B,255) ∩ mask inside  (255,255,255,255) → (R,G,B,255)  visible ✓
        #   gap    pixel (0,0,0,0)   ∩ mask inside  (255,255,255,255) → (0,0,0,0)    transparent ✓
        #   any    pixel             ∩ mask outside (0,0,0,0)         → (0,0,0,0)    hidden ✓
        stripe_surf.blit(mask, (0, 0), special_flags=pygame.BLEND_RGBA_MIN)
        surf.blit(stripe_surf, (0, 0))

    # ── CRT scanline overlay ──────────────────────────────────────────────────

    def _build_scanline_surface(self) -> pygame.Surface:
        """
        All-white surface with slightly darkened horizontal lines every 2 px.
        Blended with BLEND_RGB_MULT → ~78 % brightness on alternating rows.
        """
        surf = pygame.Surface((self.W, self.H))
        surf.fill((255, 255, 255))
        for y in range(0, self.H, 2):
            pygame.draw.line(surf, (195, 195, 195), (0, y), (self.W, y))
        return surf

    # ── Player rendering ──────────────────────────────────────────────────────

    def _draw_all_players(self, surface: pygame.Surface,
                           highlight: Optional[str],
                           skip: Optional[set] = None) -> None:
        for pos in POSITIONS:
            if skip and pos.abbr in skip:
                continue
            sx, sy = self.screen_pos(pos)
            is_hl  = (pos.abbr == highlight)
            self._draw_sprite(surface, sx, sy, pos.jersey_col, is_hl)
            self._draw_label(surface, sx, sy, pos.abbr, is_hl)

    def _draw_sprite(self, surf: pygame.Surface,
                     x: int, y: int,
                     jersey: Tuple[int, int, int],
                     highlight: bool) -> None:
        """
        8×18 px pixel-art player figure, centred at (x, y).

        Layer order (bottom → top):
            shadow ellipse → cleats → legs → jersey body → neck → head → helmet
        """

        # Gold selection ring
        if highlight:
            pygame.draw.circle(surf, PAL["highlight"], (x, y - 7), 14, 2)

        # Semi-transparent drop shadow
        shadow = pygame.Surface((14, 5), pygame.SRCALPHA)
        shadow.fill((0, 0, 0, 80))
        surf.blit(shadow, (x - 7, y + 4))

        # Cleats (dark rectangles under legs)
        cleat = (8, 8, 8)
        pygame.draw.rect(surf, cleat, (x - 4, y + 3, 4, 2))
        pygame.draw.rect(surf, cleat, (x,     y + 3, 4, 2))

        # Legs
        leg_col = (24, 24, 80)
        pygame.draw.rect(surf, leg_col, (x - 3, y - 1, 2, 5))
        pygame.draw.rect(surf, leg_col, (x + 1, y - 1, 2, 5))

        # Jersey body (highlighted → gold)
        jcol = PAL["highlight"] if highlight else jersey
        pygame.draw.rect(surf, jcol, (x - 4, y - 9, 8, 8))

        # Tiny number stripe on jersey
        pygame.draw.rect(surf, (60, 60, 180), (x - 1, y - 8, 2, 4))

        # Neck
        pygame.draw.rect(surf, PAL["skin"], (x - 1, y - 11, 2, 2))

        # Head
        pygame.draw.circle(surf, PAL["skin"], (x, y - 14), 4)

        # Helmet: arc over head + flat brim
        helmet_rect = pygame.Rect(x - 4, y - 18, 9, 9)
        pygame.draw.arc(surf, PAL["helmet"], helmet_rect, 0, math.pi, 4)
        pygame.draw.rect(surf, PAL["helmet"], (x - 4, y - 13, 8, 2))   # brim

    def _draw_label(self, surf: pygame.Surface,
                    x: int, y: int,
                    abbr: str, highlight: bool) -> None:
        """Draw position abbreviation on a dark pill below the sprite."""
        col  = PAL["highlight"] if highlight else PAL["label_fg"]
        text = self._font.render(abbr, False, col)
        tw, th = text.get_size()
        pad    = 2
        bx     = x - tw // 2 - pad
        by     = y + 12

        bg = pygame.Surface((tw + pad * 2, th + 2), pygame.SRCALPHA)
        bg.fill((0, 0, 0, 170))
        surf.blit(bg,   (bx,      by))
        surf.blit(text, (bx + pad, by + 1))


# ── Font helper (module-level so it can be shared) ───────────────────────────

def _load_font(size: int) -> pygame.font.Font:
    """
    Try to load the pixel font from assets/; fall back to system monospace.
    Drop PressStart2P.ttf into assets/fonts/ for the full retro look.
    """
    for path in ("assets/fonts/PressStart2P.ttf",):
        try:
            return pygame.font.Font(path, size)
        except (FileNotFoundError, pygame.error):
            pass
    return pygame.font.SysFont("monospace", size, bold=True)
