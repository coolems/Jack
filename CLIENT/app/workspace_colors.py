"""Workspace sidebar palette: 6 hues x 3 lightness steps + white.

The single source of truth for the workspace text colors. The frontend
(static/ui/workspace-sidebar-controls.js) renders this same table as a 3-row grid:
top row = each hue mixed 50% toward black, middle row = the pure hue, bottom row =
mixed 50% toward white; columns run blue, purple, red, orange, yellow, green.
Names here are what the conversations.color column stores, so both sides must stay
in sync (VALID_COLORS below is derived from the table).
"""

# (hue, base hex) in the order the picker shows them, left to right.
HUES = [
    ("blue", "#3b82f6"),
    ("purple", "#a855f7"),
    ("red", "#ef4444"),
    ("orange", "#f97316"),
    ("yellow", "#eab308"),
    ("green", "#22c55e"),
]

# Lightness steps, top row to bottom row: name suffix, mix target, mix fraction.
SHADES = [
    ("dark", "#000000", 0.5),   # 50% toward black
    ("", "#ffffff", 0.0),       # the pure hue
    ("light", "#ffffff", 0.5),  # 50% toward white
]

# Colors stored by older versions of the picker. Not offered anymore, but kept
# accepted so an existing workspace row is never silently cleared on update.
LEGACY_COLORS = ["pink", "gray"]


def _mix(hex_a: str, hex_b: str, frac: float) -> str:
    """Blend hex_a toward hex_b by frac (0.0 = hex_a, 1.0 = hex_b)."""
    ca = [int(hex_a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(hex_b[i:i + 2], 16) for i in (1, 3, 5)]
    mixed = [round(a + (b - a) * frac) for a, b in zip(ca, cb)]
    return "#{:02x}{:02x}{:02x}".format(*mixed)


def _build_palette() -> list:
    """Build [{name, hex, label}, ...] for every hue/shade combination, plus white.

    Row by row (dark row, base row, light row), i.e. the order the picker grid
    fills its cells.
    """
    entries = []
    for suffix, target, frac in SHADES:
        for hue, hex_base in HUES:
            name = f"{hue}_{suffix}" if suffix else hue
            label = f"{hue.capitalize()} ({suffix})" if suffix else hue.capitalize()
            entries.append({"name": name, "hex": _mix(hex_base, target, frac), "label": label})
    entries.append({"name": "white", "hex": "#ffffff", "label": "White"})
    return entries


PALETTE = _build_palette()

# Color names the conversations API accepts (conversations.color column).
VALID_COLORS = [entry["name"] for entry in PALETTE] + LEGACY_COLORS
