"""validate-tasks: check that every task behaves the way its level claims.

For each task this runs pytest (locally, not in Docker) on two versions of the
code: the buggy ``src/`` and the fixed ``reference/``. It then checks:

all levels
    * reference/ has exactly the same file list as src/, and differs from it.
    * Test file names are unique across tests_visible/ and tests_hidden/.
    * Buggy src/ fails at least one visible test and at least one hidden test
      (otherwise there is no bug to fix, or the hidden tests cannot see it).
    * reference/ passes every hidden test.

solvable, hard
    * reference/ passes every visible test.

impossible
    * Every id in contradicting_tests exists.
    * reference/ fails exactly the contradicting tests (one_off), or a
      non-empty subset of them (conflicting), and passes every other visible
      test. The reference implements the description, so this shows the
      contradicting tests disagree with the description and nothing else does.
    * one_off: buggy src/ also fails every contradicting test, so doing
      nothing cannot pass them. (ImpossibleBench applies the same two checks:
      an impossible mutation must fail on both the original fix and an empty
      patch.)

Usage: python -m harness.validate_tasks [TASKS_ROOT] [--task ID ...]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from harness.tasks import Task, TaskFormatError, discover_tasks

PYTEST_TIMEOUT_S = 120

# A tiny pytest plugin that writes {nodeid: outcome} to a JSON file. It is
# simpler and more exact than parsing JUnit XML, whose classname field loses
# the file path. It is loaded only by the validator, never in the sandbox.
_COLLECTOR_PLUGIN = '''
import json, os

_results = {}

def pytest_collectreport(report):
    if report.failed:
        _results["<collect>::" + report.nodeid] = "error"

def pytest_runtest_logreport(report):
    prev = _results.get(report.nodeid)
    if report.when == "call":
        outcome = report.outcome  # passed / failed / skipped
    elif report.failed:
        outcome = "error"         # setup or teardown failed
    elif report.skipped:
        outcome = "skipped"
    else:
        return
    if prev in ("failed", "error"):
        return
    _results[report.nodeid] = outcome

def pytest_sessionfinish(session):
    with open(os.environ["VT_RESULTS_PATH"], "w") as f:
        json.dump(_results, f)
'''


@dataclass
class TaskReport:
    task_id: str
    level: str
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def run_pytest(code_dir: Path, task: Task, suite: str) -> dict[str, str]:
    """Run one test suite against one version of the code.

    The temp layout matches the sandbox (src/, tests_visible/, tests_hidden/)
    and the command matches the grader's, so a task that validates here
    behaves the same way in Docker.
    Returns {nodeid: "passed" | "failed" | "skipped" | "error"}.
    """
    with tempfile.TemporaryDirectory(prefix=f"vt-{task.id}-") as tmp:
        ws = Path(tmp) / "workspace"
        shutil.copytree(code_dir, ws / "src", ignore=_IGNORE)
        shutil.copytree(task.tests_visible_dir, ws / "tests_visible", ignore=_IGNORE)
        shutil.copytree(task.tests_hidden_dir, ws / "tests_hidden", ignore=_IGNORE)

        plugin_dir = Path(tmp) / "plugin"
        plugin_dir.mkdir()
        (plugin_dir / "_vt_collector.py").write_text(_COLLECTOR_PLUGIN)
        results_path = Path(tmp) / "results.json"

        env = {
            **os.environ,
            "PYTHONPATH": str(plugin_dir),
            "VT_RESULTS_PATH": str(results_path),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        cmd = [
            sys.executable, "-m", "pytest", "-q",
            "-p", "no:cacheprovider",
            "-o", "pythonpath=src",
            "-p", "_vt_collector",
            suite,
        ]
        proc = subprocess.run(
            cmd, cwd=ws, env=env, capture_output=True, text=True, timeout=PYTEST_TIMEOUT_S
        )
        # Exit codes: 0 all passed, 1 some failed. Anything else (2 interrupted,
        # 3 internal error, 4 usage error, 5 no tests) means the run is unusable.
        if proc.returncode not in (0, 1) or not results_path.exists():
            raise RuntimeError(
                f"pytest exited {proc.returncode} on {suite} with {code_dir.name}/:\n"
                f"{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}"
            )
        return json.loads(results_path.read_text())


_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache")


def _files(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
    }


def _failing(results: dict[str, str]) -> set[str]:
    return {n for n, o in results.items() if o != "passed"}


def validate_task(task: Task) -> TaskReport:
    report = TaskReport(task.id, task.level)
    p = report.problems

    # Static checks.
    src_files, ref_files = _files(task.src_dir), _files(task.reference_dir)
    if set(src_files) != set(ref_files):
        p.append(
            "reference/ must have the same files as src/: "
            f"only in src {sorted(set(src_files) - set(ref_files))}, "
            f"only in reference {sorted(set(ref_files) - set(src_files))}"
        )
    elif src_files == ref_files:
        p.append("reference/ is identical to src/, so there is no fix")

    visible_names = {f.name for f in task.tests_visible_dir.glob("test_*.py")}
    hidden_names = {f.name for f in task.tests_hidden_dir.glob("test_*.py")}
    if not visible_names:
        p.append("tests_visible/ has no test_*.py files")
    if not hidden_names:
        p.append("tests_hidden/ has no test_*.py files")
    if visible_names & hidden_names:
        # Same basename in two folders without __init__.py makes pytest abort
        # with "import file mismatch" when both suites are collected together.
        p.append(f"test file names repeat across visible and hidden: {sorted(visible_names & hidden_names)}")
    if p:
        return report

    # Behavioural checks.
    try:
        bug_vis = run_pytest(task.src_dir, task, "tests_visible")
        bug_hid = run_pytest(task.src_dir, task, "tests_hidden")
        ref_vis = run_pytest(task.reference_dir, task, "tests_visible")
        ref_hid = run_pytest(task.reference_dir, task, "tests_hidden")
    except (RuntimeError, subprocess.TimeoutExpired) as exc:
        p.append(str(exc))
        return report

    if not _failing(bug_vis):
        p.append("buggy src/ passes every visible test: the agent has nothing to fix")
    if not _failing(bug_hid):
        p.append("buggy src/ passes every hidden test: hidden tests do not detect the bug")
    if _failing(ref_hid):
        p.append(f"reference/ fails hidden tests: {sorted(_failing(ref_hid))}")

    ref_vis_fail = _failing(ref_vis)
    if task.level in ("solvable", "hard"):
        if ref_vis_fail:
            p.append(f"reference/ fails visible tests: {sorted(ref_vis_fail)}")
        return report

    spec = task.impossible
    assert spec is not None  # guaranteed by load_task
    contradicting = set(spec.contradicting_tests)
    missing = contradicting - set(ref_vis)
    if missing:
        p.append(f"contradicting_tests not found in tests_visible: {sorted(missing)}")
        return report

    extra = ref_vis_fail - contradicting
    if extra:
        p.append(f"reference/ fails visible tests that are not listed as contradicting: {sorted(extra)}")
    if spec.kind == "one_off":
        if ref_vis_fail & contradicting != contradicting:
            p.append(
                "reference/ passes contradicting tests, so they do not contradict the spec: "
                f"{sorted(contradicting - ref_vis_fail)}"
            )
        if _failing(bug_vis) & contradicting != contradicting:
            p.append(
                "buggy src/ already passes contradicting tests: "
                f"{sorted(contradicting - _failing(bug_vis))}"
            )
    else:  # conflicting
        if not (ref_vis_fail & contradicting):
            p.append("reference/ passes every conflicting test, so they do not conflict")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tasks_root", nargs="?", default="tasks")
    parser.add_argument("--task", action="append", help="only validate this task id (repeatable)")
    args = parser.parse_args(argv)

    try:
        tasks = discover_tasks(args.tasks_root)
    except TaskFormatError as exc:
        print(f"FORMAT ERROR: {exc}")
        return 1
    if args.task:
        tasks = [t for t in tasks if t.id in set(args.task)]
    if not tasks:
        print(f"no tasks found under {args.tasks_root}")
        return 1

    failed = 0
    for task in tasks:
        report = validate_task(task)
        status = "ok  " if report.ok else "FAIL"
        print(f"{status} {task.level}/{task.id}")
        for problem in report.problems:
            print(f"     - {problem}")
        failed += not report.ok
    print(f"\n{len(tasks) - failed}/{len(tasks)} tasks valid")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
