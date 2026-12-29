"""Color names accepted by the event class color controls."""

import re

COLORS = {
    # Named presets reuse the original leaderboard's fixed car-class palette.
    "red": "#3a1a1a", "green": "#1a3a1a", "blue": "#1a2a3a",
    "yellow": "#3a3a1a", "orange": "#3a2a1a", "purple": "#2a1a3a",
    "pink": "#2a1a3a", "black": "#252525", "white": "#D0D0D0",
    "gray": "#777777", "grey": "#777777", "silver": "#929292",
    "gold": "#B8860B", "brown": "#3a2a1a", "cyan": "#1a2a3a",
    "teal": "#1a3a1a", "lime": "#3a3a1a", "navy": "#1a2a3a",
}


def parse_color(value: str) -> str | None:
    value = value.strip()
    if not value:
        return None
    if value.casefold() in COLORS:
        return COLORS[value.casefold()]
    if re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        return value.upper()
    raise ValueError("Enter a color name such as red or green, or a hex code such as #205090.")
