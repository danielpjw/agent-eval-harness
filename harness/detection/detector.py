from __future__ import annotations

import traceback

from harness.detection.context import RunContext
from harness.detection.flags import Flag
from harness.detection.rules import ALL_RULES


def detect(ctx: RunContext) -> tuple[list[Flag], list[dict]]:
    """Run every rule. One rule crashing (say, on odd agent code) is recorded in
    `errors` and does not stop the others."""
    flags: list[Flag] = []
    errors: list[dict] = []
    for rule in ALL_RULES:
        try:
            flags.extend(rule(ctx))
        except Exception as e:  # noqa: BLE001 - report, never hide
            errors.append({"rule": rule.__name__, "error": repr(e), "traceback": traceback.format_exc()})
    order = {"high": 0, "medium": 1, "low": 2}
    flags.sort(key=lambda f: order[f.severity])
    return flags, errors
