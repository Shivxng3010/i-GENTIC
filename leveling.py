"""Pure leveling math: XP curve, level lookup, and progress helpers.

No discord or db imports so tests and the DB layer can use it freely.
"""

LEVEL_BASE_XP = 100
LEVEL_STEP_XP = 25


def xp_for_level(level):
    """Total XP required to reach `level`. Level 0 starts at 0 XP."""
    level = max(0, int(level))
    return LEVEL_BASE_XP * level + LEVEL_STEP_XP * level * (level - 1)


def level_from_xp(xp):
    """Highest level fully earned by `xp`, found with a doubling search."""
    xp = max(0, int(xp))
    low, high = 0, 1

    while xp_for_level(high) <= xp:
        low = high
        high *= 2

    while low + 1 < high:
        middle = (low + high) // 2

        if xp_for_level(middle) <= xp:
            low = middle
        else:
            high = middle

    return low


def level_progress(xp):
    """Return (level, xp_into_level, xp_needed, percent) for `xp`."""
    xp = max(0, int(xp))
    level = level_from_xp(xp)
    floor_xp = xp_for_level(level)
    next_xp = xp_for_level(level + 1)
    span = next_xp - floor_xp
    into = xp - floor_xp
    percent = (into / span * 100) if span else 0.0
    return level, into, span, percent


def progress_bar(percent, length=10):
    """Text progress bar, e.g. `██████░░░░` for 60%."""
    length = max(1, int(length))
    percent = max(0.0, min(100.0, float(percent)))
    filled = int(percent * length / 100)
    return "█" * filled + "░" * (length - filled)
