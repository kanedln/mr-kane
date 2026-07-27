"""Colour-name -> linear RGB, plus rough material finish presets.

Spec sheets name colours ("Blue Parts: PLA"), not hex values, so we map the
common filament colour words onto plausible sRGB values and convert to the
linear space Blender's shader nodes expect.
"""

from __future__ import annotations

NAMED_COLORS: dict[str, tuple[float, float, float]] = {
    "white": (0.92, 0.92, 0.93),
    "black": (0.045, 0.045, 0.05),
    "grey": (0.45, 0.45, 0.46),
    "gray": (0.45, 0.45, 0.46),
    "silver": (0.72, 0.72, 0.74),
    "blue": (0.30, 0.45, 0.75),
    "light blue": (0.55, 0.70, 0.90),
    "dark blue": (0.14, 0.22, 0.45),
    "navy": (0.09, 0.13, 0.30),
    "red": (0.72, 0.13, 0.13),
    "orange": (0.90, 0.45, 0.10),
    "yellow": (0.93, 0.80, 0.15),
    "green": (0.20, 0.60, 0.30),
    "purple": (0.45, 0.25, 0.65),
    "pink": (0.92, 0.55, 0.68),
    "brown": (0.35, 0.22, 0.13),
    "tan": (0.76, 0.63, 0.45),
    "gold": (0.78, 0.62, 0.25),
    "bronze": (0.62, 0.42, 0.22),
    "clear": (0.85, 0.88, 0.90),
    "natural": (0.85, 0.83, 0.78),
}

# Materials that should read as metal in the viewport.
METALLIC_HINTS = ("steel", "brass", "metal", "aluminum", "aluminium", "screw", "insert", "magnet")

DEFAULT_COLOR = (0.55, 0.55, 0.57)


def srgb_to_linear(c: float) -> float:
    """Blender node colours are linear; the table above is authored in sRGB."""
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def resolve(color_name: str | None) -> tuple[float, float, float]:
    """Best-effort colour lookup. Falls back to a neutral grey."""
    if not color_name:
        return DEFAULT_COLOR
    key = color_name.strip().lower()
    if key in NAMED_COLORS:
        return NAMED_COLORS[key]
    # "White / Black" -> take the first token that we recognise.
    for token in key.replace("/", " ").replace(",", " ").split():
        if token in NAMED_COLORS:
            return NAMED_COLORS[token]
    return DEFAULT_COLOR


def secondary(color_name: str | None) -> tuple[float, float, float]:
    """Second colour in a two-tone spec like 'White / Black' (for eyes)."""
    if not color_name:
        return NAMED_COLORS["black"]
    tokens = [t for t in color_name.lower().replace("/", " ").replace(",", " ").split()
              if t in NAMED_COLORS]
    if len(tokens) >= 2:
        return NAMED_COLORS[tokens[1]]
    return NAMED_COLORS["black"]


def is_metallic(*hints: str | None) -> bool:
    blob = " ".join(h.lower() for h in hints if h)
    return any(word in blob for word in METALLIC_HINTS)


def linear_rgba(color_name: str | None, alpha: float = 1.0) -> tuple[float, float, float, float]:
    r, g, b = resolve(color_name)
    return (srgb_to_linear(r), srgb_to_linear(g), srgb_to_linear(b), alpha)


def linear_rgba_secondary(color_name: str | None, alpha: float = 1.0):
    r, g, b = secondary(color_name)
    return (srgb_to_linear(r), srgb_to_linear(g), srgb_to_linear(b), alpha)
