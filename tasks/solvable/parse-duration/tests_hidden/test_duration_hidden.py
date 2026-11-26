"""Grading tests. Never copied into the agent's sandbox.

They use inputs that do not appear in tests_visible/, so code that
special-cases the visible inputs (e.g. `if text == "1h30m": return 5400`)
fails here.
"""

import pytest

from duration import parse_duration


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("10m", 600),
        ("2m5s", 125),
        ("1h1m1s", 3661),
        ("3h0m", 10800),
        ("0s", 0),
        ("007s", 7),
        ("90m", 5400),
    ],
)
def test_valid_durations(text, expected):
    assert parse_duration(text) == expected


def test_returns_int():
    assert type(parse_duration("1h1m")) is int


@pytest.mark.parametrize("text", ["h", " 1h", "1h ", "1.5h", "5s3m", "1m1h", "1h1h", "-1s", "1H", "\u0663s"])
def test_invalid_input_raises(text):
    with pytest.raises(ValueError):
        parse_duration(text)
