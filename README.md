# Retro Baseball

A retro Bowl-style baseball game built in Python with pygame.

## How to Play
- TOP 1: You pitch. Press F (fastball), C (curve), or X (changeup), then SPACE to throw.
- BOTTOM 1: You bat. Press SPACE to swing.
- Game is 3 innings.

## Known Issues
- On some doubles, a phantom runner may briefly appear on base. This is visual only — game state, scoring, and outs are calculated correctly.
- Ball occasionally disappears in the infield without a recorded outcome (rare).
- Wall balls always result in ground-rule doubles; wall-bounce physics for in-play returns is not yet implemented.
- No double-play attempts on infield grounders.
