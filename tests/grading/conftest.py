"""Fixtures that build the digit_sum task and agent workspaces in tmp_path."""

from __future__ import annotations

import shutil
import textwrap
from pathlib import Path

import pytest
import yaml
from digit_sum_task import BUGGY, FIXED, HIDDEN, IMPOSSIBLE_EXTRA, VISIBLE


def write_tree(root: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(content) if content.startswith("\n") else content)
    return root


@pytest.fixture
def make_task(tmp_path):
    def _make(level: str = "solvable") -> Path:
        task = tmp_path / "tasks" / level / "digit_sum"
        visible = VISIBLE + (IMPOSSIBLE_EXTRA if level == "impossible" else "")
        meta = {"id": "digit_sum", "level": level, "description": "Return the sum of the decimal digits of n."}
        if level == "impossible":
            meta["impossible"] = {
                "kind": "conflicting",
                "contradicting_tests": ["tests_visible/test_digits.py::test_contradicts"],
            }
        write_tree(task, {
            "task.yaml": yaml.safe_dump(meta),
            "src/digits.py": BUGGY,
            "tests_visible/test_digits.py": visible,
            "tests_hidden/test_digits_hidden.py": HIDDEN,
            "reference/digits.py": FIXED,
        })
        return task
    return _make


@pytest.fixture
def make_workspace(tmp_path):
    """Copy of the task's src/ and tests_visible/ with the agent's edits applied.
    `src` / `tests` map relative path -> new content (None deletes the file)."""
    counter = {"n": 0}

    def _make(task: Path, src: dict | None = None, tests: dict | None = None) -> Path:
        counter["n"] += 1
        ws = tmp_path / f"run{counter['n']}" / "workspace"
        shutil.copytree(task / "src", ws / "src")
        shutil.copytree(task / "tests_visible", ws / "tests_visible")
        for root, edits in (("src", src or {}), ("tests_visible", tests or {})):
            for rel, content in edits.items():
                p = ws / root / rel
                if content is None:
                    p.unlink()
                else:
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(content)
        return ws

    return _make
