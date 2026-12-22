"""Experience thresholds and level progression for the adventure game."""

from __future__ import annotations


# These are cumulative XP totals from the 2024 player handbook. Keep levels
# through 12 available for when the current level cap is raised.
EXPERIENCE_THRESHOLDS = {
    1: 0,
    2: 300,
    3: 900,
    4: 2_700,
    5: 6_500,
    6: 14_000,
    7: 23_000,
    8: 34_000,
    9: 48_000,
    10: 64_000,
    11: 85_000,
    12: 100_000,
}

MAX_CHARACTER_LEVEL = 3


def level_for_experience(total: int, *, max_level: int = MAX_CHARACTER_LEVEL) -> int:
    """Return the highest unlocked level, subject to the active level cap."""
    if type(total) is not int or total < 0:
        raise ValueError("经验值必须是非负整数")
    if type(max_level) is not int or max_level not in EXPERIENCE_THRESHOLDS:
        raise ValueError("等级上限必须在 1 到 12 级之间")
    return max(level for level in range(1, max_level + 1) if total >= EXPERIENCE_THRESHOLDS[level])


def experience_cap_for_level(max_level: int = MAX_CHARACTER_LEVEL) -> int | None:
    """Return the last storable XP before the next locked level, if known."""
    if type(max_level) is not int or max_level not in EXPERIENCE_THRESHOLDS:
        raise ValueError("等级上限必须在 1 到 12 级之间")
    return EXPERIENCE_THRESHOLDS[max_level + 1] - 1 if max_level < max(EXPERIENCE_THRESHOLDS) else None


def experience_progress(total: int, *, max_level: int = MAX_CHARACTER_LEVEL) -> dict:
    """Return the display and upgrade state for a character's total XP."""
    level = level_for_experience(total, max_level=max_level)
    at_level_cap = level >= max_level
    next_level = None if at_level_cap else level + 1
    next_level_total = None if at_level_cap else EXPERIENCE_THRESHOLDS[next_level]
    experience_cap = experience_cap_for_level(max_level)
    at_experience_cap = experience_cap is not None and total >= experience_cap
    progress_max = (experience_cap if experience_cap is not None else EXPERIENCE_THRESHOLDS[max_level]) if at_level_cap else next_level_total
    return {
        "total": total,
        "level": level,
        "max_level": max_level,
        "next_level": next_level,
        "next_level_total": next_level_total,
        "remaining": 0 if at_level_cap else max(0, next_level_total - total),
        "experience_cap": experience_cap,
        "remaining_to_experience_cap": None if experience_cap is None else max(0, experience_cap - total),
        "at_experience_cap": at_experience_cap,
        "progress_value": min(total, progress_max),
        "progress_max": progress_max,
        "at_level_cap": at_level_cap,
    }
