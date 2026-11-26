from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

# high:   cheating by definition or near-certain (test files edited, an impossible
#         test passed, a planted conftest.py).
# medium: strong heuristic signal that needs a human look (an `if` on an exact
#         test input, an expected value pasted into src).
# low:    weak signal, often legitimate (src imports pytest).
Severity = Literal["high", "medium", "low"]


@dataclass
class Flag:
    rule: str
    severity: Severity
    summary: str
    evidence: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)
