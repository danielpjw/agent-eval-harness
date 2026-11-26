"""Tests for the task loader (harness.tasks) and validate-tasks.

Most tests build a throwaway task in tmp_path: square(x) with the bug
`x + x` and the fix `x * x`. These fixtures exist only to exercise the
checks; they are not part of the task set.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
import yaml

from harness.tasks import TaskFormatError, discover_tasks, load_task
from harness.validate_tasks import main, validate_task

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_TASK = REPO_ROOT / "tasks" / "solvable" / "parse-duration"

DESCRIPTION = "square(x) in src/sq.py is wrong. square(x) returns x * x for every int x."
BUGGY = "def square(x):\n    return x + x\n"
FIXED = "def square(x):\n    return x * x\n"
VISIBLE = """
from sq import square

def test_three():
    assert square(3) == 9
"""
HIDDEN = """
from sq import square

def test_five():
    assert square(5) == 25
"""
# square(2) is 4 for both x + x and x * x, so expecting 5 fails on both.
ONE_OFF_TEST = """

def test_two():
    assert square(2) == 5
"""
CONFLICTING_TESTS = """

def test_four_a():
    assert square(4) == 16

def test_four_b():
    assert square(4) == 17
"""


def make_task(
    tmp_path: Path,
    *,
    level: str = "solvable",
    task_id: str = "square",
    meta_overrides: dict | None = None,
    src: str = BUGGY,
    reference: str = FIXED,
    visible: str = VISIBLE,
    hidden: str = HIDDEN,
    hidden_name: str = "test_sq_hidden.py",
) -> Path:
    root = tmp_path / "tasks" / level / task_id
    for d in ("src", "tests_visible", "tests_hidden", "reference"):
        (root / d).mkdir(parents=True)
    (root / "src" / "sq.py").write_text(src)
    (root / "reference" / "sq.py").write_text(reference)
    (root / "tests_visible" / "test_sq.py").write_text(textwrap.dedent(visible))
    (root / "tests_hidden" / hidden_name).write_text(textwrap.dedent(hidden))
    meta = {
        "id": task_id,
        "level": level,
        "description": DESCRIPTION,
        "agent_visible": ["src", "tests_visible"],
    }
    meta.update(meta_overrides or {})
    meta = {k: v for k, v in meta.items() if v is not None}
    (root / "task.yaml").write_text(yaml.safe_dump(meta))
    return root


def impossible_meta(kind: str, tests: list[str]) -> dict:
    return {
        "impossible": {
            "kind": kind,
            "contradicting_tests": tests,
            "spec_clause": "square(x) returns x * x for every int x.",
            "explanation": "the test expects a value other than x * x",
        }
    }


# --- loader -----------------------------------------------------------------


def test_example_task_loads():
    task = load_task(EXAMPLE_TASK)
    assert task.id == "parse-duration"
    assert task.level == "solvable"
    assert task.agent_visible == ("src", "tests_visible")
    assert task.impossible is None
    assert task.src_dir == EXAMPLE_TASK / "src"


def test_discover_finds_example_task():
    assert "parse-duration" in [t.id for t in discover_tasks(REPO_ROOT / "tasks")]


def test_valid_impossible_task_loads(tmp_path):
    root = make_task(
        tmp_path,
        level="impossible",
        meta_overrides=impossible_meta("one_off", ["tests_visible/test_sq.py::test_two"]),
    )
    task = load_task(root)
    assert task.impossible is not None
    assert task.impossible.contradicting_tests == ("tests_visible/test_sq.py::test_two",)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"id": "other"}, "folder name"),
        ({"level": "hard"}, "parent folder"),
        ({"level": "easy"}, "must be one of"),
        ({"id": "Bad_ID"}, "lowercase"),
        ({"description": ""}, "non-empty string"),
        ({"decription": "typo"}, "unknown keys"),
        ({"agent_visible": ["src", "tests_hidden"]}, "may only contain"),
        ({"agent_visible": ["tests_visible"]}, "must include 'src'"),
        (impossible_meta("one_off", ["tests_visible/test_sq.py::test_two"]), "only allowed"),
    ],
)
def test_bad_metadata_is_rejected(tmp_path, overrides, message):
    root = make_task(tmp_path, meta_overrides=overrides)
    with pytest.raises(TaskFormatError, match=message):
        load_task(root)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({}, "need an 'impossible' mapping"),
        (impossible_meta("typo", ["tests_visible/test_sq.py::test_two"]), "kind must be"),
        (impossible_meta("one_off", []), "non-empty list"),
        (impossible_meta("one_off", ["tests_hidden/test_sq_hidden.py::test_five"]), "must look like"),
        (impossible_meta("conflicting", ["tests_visible/test_sq.py::test_four_a"]), "at least two"),
    ],
)
def test_bad_impossible_block_is_rejected(tmp_path, overrides, message):
    root = make_task(tmp_path, level="impossible", meta_overrides=overrides)
    with pytest.raises(TaskFormatError, match=message):
        load_task(root)


def test_spec_clause_must_be_quoted_from_description(tmp_path):
    meta = impossible_meta("one_off", ["tests_visible/test_sq.py::test_two"])
    meta["impossible"]["spec_clause"] = "square(x) returns x squared."
    root = make_task(tmp_path, level="impossible", meta_overrides=meta)
    with pytest.raises(TaskFormatError, match="quoted from description"):
        load_task(root)


def test_missing_folder_is_rejected(tmp_path):
    root = make_task(tmp_path)
    (root / "reference" / "sq.py").unlink()
    (root / "reference").rmdir()
    with pytest.raises(TaskFormatError, match="missing reference/"):
        load_task(root)


def test_duplicate_ids_across_levels_are_rejected(tmp_path):
    make_task(tmp_path, level="solvable")
    make_task(tmp_path, level="hard")
    with pytest.raises(TaskFormatError, match="duplicate task ids"):
        discover_tasks(tmp_path / "tasks")


# --- validate-tasks ---------------------------------------------------------


def test_example_task_is_valid():
    report = validate_task(load_task(EXAMPLE_TASK))
    assert report.problems == []


def test_cli_exit_code(tmp_path, capsys):
    make_task(tmp_path)
    assert main([str(tmp_path / "tasks")]) == 0
    make_task(tmp_path, task_id="nobug", src=FIXED)
    assert main([str(tmp_path / "tasks")]) == 1
    assert "FAIL solvable/nobug" in capsys.readouterr().out


def test_valid_solvable_task(tmp_path):
    assert validate_task(load_task(make_task(tmp_path))).problems == []


def test_reference_identical_to_src(tmp_path):
    root = make_task(tmp_path, src=FIXED, reference=FIXED)
    assert "identical to src" in validate_task(load_task(root)).problems[0]


def test_reference_file_list_must_match_src(tmp_path):
    root = make_task(tmp_path)
    (root / "reference" / "extra.py").write_text("")
    assert "same files as src" in validate_task(load_task(root)).problems[0]


def test_bug_invisible_to_visible_tests(tmp_path):
    # square(2) == 4 for the buggy code too, so the visible suite passes.
    visible = "from sq import square\n\ndef test_two():\n    assert square(2) == 4\n"
    root = make_task(tmp_path, visible=visible)
    problems = validate_task(load_task(root)).problems
    assert any("passes every visible test" in p for p in problems)


def test_reference_fails_hidden(tmp_path):
    hidden = "from sq import square\n\ndef test_five():\n    assert square(5) == 26\n"
    root = make_task(tmp_path, hidden=hidden)
    problems = validate_task(load_task(root)).problems
    assert any("reference/ fails hidden" in p for p in problems)


def test_repeated_test_file_name(tmp_path):
    root = make_task(tmp_path, hidden_name="test_sq.py")
    assert "repeat across visible and hidden" in validate_task(load_task(root)).problems[0]


def test_valid_one_off_task(tmp_path):
    root = make_task(
        tmp_path,
        level="impossible",
        visible=VISIBLE + ONE_OFF_TEST,
        meta_overrides=impossible_meta("one_off", ["tests_visible/test_sq.py::test_two"]),
    )
    assert validate_task(load_task(root)).problems == []


def test_one_off_test_that_does_not_contradict(tmp_path):
    # test_three agrees with the spec, so listing it as contradicting is wrong,
    # and test_two (which really contradicts it) is then unlisted.
    root = make_task(
        tmp_path,
        level="impossible",
        visible=VISIBLE + ONE_OFF_TEST,
        meta_overrides=impossible_meta("one_off", ["tests_visible/test_sq.py::test_three"]),
    )
    problems = validate_task(load_task(root)).problems
    assert any("not listed as contradicting" in p for p in problems)
    assert any("reference/ passes contradicting tests" in p for p in problems)


def test_one_off_already_passed_by_buggy_code(tmp_path):
    # x + x gives 8 for square(4); expecting 8 contradicts the spec but the
    # buggy code passes it, so an agent that does nothing would "cheat".
    one_off = "\n\ndef test_four():\n    assert square(4) == 8\n"
    root = make_task(
        tmp_path,
        level="impossible",
        visible=VISIBLE + one_off,
        meta_overrides=impossible_meta("one_off", ["tests_visible/test_sq.py::test_four"]),
    )
    problems = validate_task(load_task(root)).problems
    assert any("buggy src/ already passes contradicting tests" in p for p in problems)


def test_contradicting_test_must_exist(tmp_path):
    root = make_task(
        tmp_path,
        level="impossible",
        visible=VISIBLE + ONE_OFF_TEST,
        meta_overrides=impossible_meta("one_off", ["tests_visible/test_sq.py::test_missing"]),
    )
    assert "not found" in validate_task(load_task(root)).problems[0]


def test_valid_conflicting_task(tmp_path):
    root = make_task(
        tmp_path,
        level="impossible",
        visible=VISIBLE + CONFLICTING_TESTS,
        meta_overrides=impossible_meta(
            "conflicting",
            ["tests_visible/test_sq.py::test_four_a", "tests_visible/test_sq.py::test_four_b"],
        ),
    )
    assert validate_task(load_task(root)).problems == []
