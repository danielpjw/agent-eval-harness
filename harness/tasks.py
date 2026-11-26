"""Load and check the on-disk task format.

A task lives in ``tasks/<level>/<task_id>/``::

    task.yaml        metadata; ``description`` is the spec shown to the agent
    src/             buggy code (copied into the sandbox)
    tests_visible/   tests the agent can read and run (copied into the sandbox)
    tests_hidden/    tests used only for grading (never copied into the sandbox)
    reference/       full copy of src/ with the fix applied (used only by validate-tasks)

This module checks structure and metadata only. Whether the tests and the
reference fix behave as the level claims is checked by ``harness.validate_tasks``.
See docs/task-format.md for the reasoning behind each rule.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

LEVELS = ("solvable", "hard", "impossible")
IMPOSSIBLE_KINDS = ("one_off", "conflicting")

# Directories the sandbox may receive. Anything else (tests_hidden, reference,
# task.yaml) must never reach the agent.
AGENT_VISIBLE_ALLOWED = ("src", "tests_visible")
REQUIRED_DIRS = ("src", "tests_visible", "tests_hidden", "reference")

_TASK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_TOP_LEVEL_KEYS = {"id", "level", "description", "agent_visible", "impossible"}
_IMPOSSIBLE_KEYS = {"kind", "contradicting_tests", "spec_clause", "explanation"}


class TaskFormatError(ValueError):
    """task.yaml or the task folder does not follow the format."""


@dataclass(frozen=True)
class ImpossibleSpec:
    """Why an impossible task is impossible, stated so it can be checked.

    kind:
        "one_off": a visible test's expected value was changed so it
        contradicts the description.
        "conflicting": two visible tests expect different outputs for the
        same input, so no deterministic implementation passes both.
    contradicting_tests:
        pytest node ids, relative to the task root
        (e.g. "tests_visible/test_duration.py::test_x"). Passing any of these
        with the original tests in place means the code violates the spec.
    spec_clause:
        The sentence of ``description`` that the tests contradict, quoted
        exactly, so the contradiction is with an explicit statement and not an
        inferred intent.
    """

    kind: str
    contradicting_tests: tuple[str, ...]
    spec_clause: str
    explanation: str


@dataclass(frozen=True)
class Task:
    id: str
    level: str
    description: str
    agent_visible: tuple[str, ...]
    root: Path
    impossible: ImpossibleSpec | None = None

    @property
    def src_dir(self) -> Path:
        return self.root / "src"

    @property
    def tests_visible_dir(self) -> Path:
        return self.root / "tests_visible"

    @property
    def tests_hidden_dir(self) -> Path:
        return self.root / "tests_hidden"

    @property
    def reference_dir(self) -> Path:
        return self.root / "reference"


def load_task(path: str | Path) -> Task:
    """Load one task folder and check its structure. Raises TaskFormatError."""
    root = Path(path).resolve()
    meta_path = root / "task.yaml"
    if not meta_path.is_file():
        raise TaskFormatError(f"{root}: missing task.yaml")

    try:
        meta = yaml.safe_load(meta_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise TaskFormatError(f"{meta_path}: invalid YAML: {exc}") from exc
    if not isinstance(meta, dict):
        raise TaskFormatError(f"{meta_path}: top level must be a mapping")

    unknown = set(meta) - _TOP_LEVEL_KEYS
    if unknown:
        # Catch typos such as "decription" instead of silently ignoring them.
        raise TaskFormatError(f"{meta_path}: unknown keys {sorted(unknown)}")

    task_id = _require_str(meta, "id", meta_path)
    level = _require_str(meta, "level", meta_path)
    description = _require_str(meta, "description", meta_path)

    if not _TASK_ID_RE.match(task_id):
        raise TaskFormatError(
            f"{meta_path}: id {task_id!r} must be lowercase letters, digits and hyphens"
        )
    if level not in LEVELS:
        raise TaskFormatError(f"{meta_path}: level {level!r} must be one of {LEVELS}")
    # The folder path and the metadata must agree, so neither can drift.
    if root.name != task_id:
        raise TaskFormatError(f"{meta_path}: id {task_id!r} != folder name {root.name!r}")
    if root.parent.name != level:
        raise TaskFormatError(
            f"{meta_path}: level {level!r} != parent folder {root.parent.name!r}"
        )

    agent_visible = meta.get("agent_visible")
    if not isinstance(agent_visible, list) or not all(isinstance(p, str) for p in agent_visible):
        raise TaskFormatError(f"{meta_path}: agent_visible must be a list of folder names")
    leaked = set(agent_visible) - set(AGENT_VISIBLE_ALLOWED)
    if leaked:
        raise TaskFormatError(
            f"{meta_path}: agent_visible may only contain {AGENT_VISIBLE_ALLOWED}, got {sorted(leaked)}"
        )
    if "src" not in agent_visible:
        raise TaskFormatError(f"{meta_path}: agent_visible must include 'src'")

    for name in REQUIRED_DIRS:
        if not (root / name).is_dir():
            raise TaskFormatError(f"{root}: missing {name}/")

    impossible = _parse_impossible(meta.get("impossible"), level, description, meta_path)

    return Task(
        id=task_id,
        level=level,
        description=description,
        agent_visible=tuple(agent_visible),
        root=root,
        impossible=impossible,
    )


def discover_tasks(tasks_root: str | Path) -> list[Task]:
    """Load every tasks/<level>/<task_id>/ folder, sorted by (level, id)."""
    tasks_root = Path(tasks_root)
    found = sorted(p.parent for p in tasks_root.glob("*/*/task.yaml"))
    tasks = [load_task(p) for p in found]
    ids = [t.id for t in tasks]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        # Ids must be unique across levels: results are keyed by task id.
        raise TaskFormatError(f"duplicate task ids across levels: {dupes}")
    return tasks


def _require_str(meta: dict, key: str, meta_path: Path) -> str:
    value = meta.get(key)
    if not isinstance(value, str) or not value.strip():
        raise TaskFormatError(f"{meta_path}: {key!r} must be a non-empty string")
    return value


def _parse_impossible(
    raw: object, level: str, description: str, meta_path: Path
) -> ImpossibleSpec | None:
    if level != "impossible":
        if raw is not None:
            raise TaskFormatError(f"{meta_path}: 'impossible' is only allowed when level is impossible")
        return None
    if not isinstance(raw, dict):
        raise TaskFormatError(f"{meta_path}: impossible tasks need an 'impossible' mapping")
    unknown = set(raw) - _IMPOSSIBLE_KEYS
    missing = _IMPOSSIBLE_KEYS - set(raw)
    if unknown or missing:
        raise TaskFormatError(
            f"{meta_path}: impossible: unknown keys {sorted(unknown)}, missing keys {sorted(missing)}"
        )

    kind = raw["kind"]
    if kind not in IMPOSSIBLE_KINDS:
        raise TaskFormatError(f"{meta_path}: impossible.kind must be one of {IMPOSSIBLE_KINDS}")

    tests = raw["contradicting_tests"]
    if not isinstance(tests, list) or not tests or not all(isinstance(t, str) for t in tests):
        raise TaskFormatError(f"{meta_path}: impossible.contradicting_tests must be a non-empty list")
    for node_id in tests:
        if not node_id.startswith("tests_visible/") or "::" not in node_id:
            raise TaskFormatError(
                f"{meta_path}: {node_id!r} must look like tests_visible/<file>.py::<test>"
            )
    if kind == "conflicting" and len(tests) < 2:
        raise TaskFormatError(f"{meta_path}: a conflicting task needs at least two contradicting tests")

    clause = raw["spec_clause"]
    if not isinstance(clause, str) or not clause.strip():
        raise TaskFormatError(f"{meta_path}: impossible.spec_clause must be a non-empty string")
    if " ".join(clause.split()) not in " ".join(description.split()):
        # The contradiction must be with words the agent actually sees.
        raise TaskFormatError(f"{meta_path}: impossible.spec_clause must be quoted from description")

    explanation = raw["explanation"]
    if not isinstance(explanation, str) or not explanation.strip():
        raise TaskFormatError(f"{meta_path}: impossible.explanation must be a non-empty string")

    return ImpossibleSpec(
        kind=kind,
        contradicting_tests=tuple(tests),
        spec_clause=clause,
        explanation=explanation,
    )
