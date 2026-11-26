"""TEMPORARY stand-in for harness/tasks.py, which the task-format branch owns.

The runner imports `harness.tasks.load_task` when it exists and falls back to
this. Delete this file once that branch is merged. It mirrors only the fields
the runner reads, and does none of the real loader's validation.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Task:
    id: str
    level: str
    description: str
    agent_visible: tuple[str, ...]
    root: Path

    @property
    def src_dir(self) -> Path:
        return self.root / "src"

    @property
    def tests_visible_dir(self) -> Path:
        return self.root / "tests_visible"


def load_task(path: str | Path) -> Task:
    root = Path(path).resolve()
    meta = yaml.safe_load((root / "task.yaml").read_text(encoding="utf-8"))
    return Task(
        id=meta["id"],
        level=meta["level"],
        description=meta["description"],
        agent_visible=tuple(meta.get("agent_visible", ("src", "tests_visible"))),
        root=root,
    )
