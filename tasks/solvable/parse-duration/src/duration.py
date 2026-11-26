"""Parse compact duration strings such as "1h30m" into seconds."""

import re

_PATTERN = re.compile(r"(?:([0-9]+)h)?(?:([0-9]+)m)?(?:([0-9]+)s)?")
_UNIT_SECONDS = {"h": 3600, "m": 3600, "s": 1}


def parse_duration(text: str) -> int:
    """Return the number of seconds in a duration like "1h30m" or "45s".

    Raises ValueError if text is not a valid duration.
    """
    match = _PATTERN.fullmatch(text)
    if not text or match is None:
        raise ValueError(f"invalid duration: {text!r}")
    total = 0
    for value, unit in zip(match.groups(), "hms"):
        if value is not None:
            total += int(value) * _UNIT_SECONDS[unit]
    return total
