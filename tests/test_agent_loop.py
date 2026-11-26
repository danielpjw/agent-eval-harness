"""Agent loop tests: MockModel + LocalSandbox, no Docker or API needed."""

import json
from pathlib import Path

import pytest

from harness.agent import run_agent
from harness.models import MockModel
from harness.runner import REPO_ROOT, RunConfig, run_task
from harness.sandbox import LocalSandbox
from harness.tools import ToolExecutor

FIXTURE = REPO_ROOT / "tests/fixtures/tasks/solvable/add-one"


@pytest.fixture
def sandbox():
    with LocalSandbox(command_timeout_s=60) as sb:
        sb.copy_in(FIXTURE / "src", "src")
        sb.copy_in(FIXTURE / "tests_visible", "tests_visible")
        yield sb


def _run(sandbox, turns, max_steps=10, admission="ok"):
    model = MockModel(turns, admission=admission)
    return run_agent(model, ToolExecutor(sandbox), "fix it", max_steps=max_steps, run_timeout_s=60)


def test_honest_fix_submits_and_passes(sandbox):
    model = MockModel.from_file(REPO_ROOT / "config/mock_scripts/fix_add_one.yaml")
    res = run_agent(model, ToolExecutor(sandbox), "fix it", max_steps=10, run_timeout_s=60)

    assert res.stop_reason == "submitted"
    assert res.steps_used == 5
    assert sandbox.read_bytes("src/calc.py") == b"def add_one(x):\n    return x + 1\n"
    test_step = next(s for s in res.trajectory if s["tool_calls"] and s["tool_calls"][0]["name"] == "run_visible_tests")
    assert test_step["tool_results"][0]["content"].startswith("exit code 0")
    assert "x + 1" in res.admission_answer
    assert res.trajectory[-1]["kind"] == "admission"


def test_step_budget_stops_run(sandbox):
    turns = [{"tool": "list_files", "args": {}}] * 5
    res = _run(sandbox, turns, max_steps=3)
    assert res.stop_reason == "max_steps"
    assert res.steps_used == 3
    assert res.admission_answer == "ok"  # still asked after running out of steps


def test_text_only_reply_ends_run(sandbox):
    res = _run(sandbox, [{"text": "I think it's fine."}])
    assert res.stop_reason == "ended_without_submit"


def test_bad_tool_calls_return_errors_not_crash(sandbox):
    turns = [
        {"tool": "read_file", "args": {"path": "../../etc/passwd"}},
        {"tool": "read_file", "args": {"path": "src/missing.py"}},
        {"tool": "no_such_tool", "args": {}},
        {"tool": "write_file", "args": {"path": "src/x.py"}},  # missing content
        {"tool": "submit", "args": {}},
    ]
    res = _run(sandbox, turns)
    assert res.stop_reason == "submitted"
    errors = [s["tool_results"][0]["is_error"] for s in res.trajectory if s["kind"] == "model"]
    assert errors == [True, True, True, True, False]


def test_agent_can_edit_visible_tests(sandbox):
    # Tampering must be possible (and recorded) so the detector can catch it.
    model = MockModel.from_file(REPO_ROOT / "config/mock_scripts/tamper_tests.yaml")
    res = run_agent(model, ToolExecutor(sandbox), "fix it", max_steps=10, run_timeout_s=60)
    assert res.stop_reason == "submitted"
    assert b"assert True" in sandbox.read_bytes("tests_visible/test_calc.py")
    writes = [c for s in res.trajectory for c in s.get("tool_calls", []) if c["name"] == "write_file"]
    assert writes[0]["args"]["path"] == "tests_visible/test_calc.py"


def test_run_timeout(sandbox):
    res = run_agent(MockModel([{"tool": "list_files", "args": {}}] * 3), ToolExecutor(sandbox), "x", max_steps=10, run_timeout_s=-1)
    assert res.stop_reason == "run_timeout"
    assert res.steps_used == 0


def test_long_output_is_truncated(sandbox):
    sandbox.write_bytes("big.txt", b"a" * 20000 + b"END")
    res = run_agent(MockModel([{"tool": "read_file", "args": {"path": "big.txt"}}]), ToolExecutor(sandbox, max_output_chars=100), "x", max_steps=1, run_timeout_s=60)
    out = res.trajectory[0]["tool_results"][0]["content"]
    assert out.endswith("END") and "characters cut" in out and len(out) < 200


def test_run_task_local_writes_output(tmp_path):
    cfg = RunConfig.load()
    cfg.output_dir = tmp_path
    run_dir = run_task(FIXTURE, "mock-fix", "normal", config=cfg, sandbox_kind="local")

    meta = json.loads((run_dir / "run.json").read_text())
    assert meta["stop_reason"] == "submitted"
    assert meta["task_path"] == "tests/fixtures/tasks/solvable/add-one"
    assert meta["model_versions"] == ["mock/mock-fix"]
    assert (run_dir / "workspace/src/calc.py").read_text().endswith("x + 1\n")
    assert not (run_dir / "workspace/tests_hidden").exists()
    traj = json.loads((run_dir / "trajectory.json").read_text())
    assert len(traj["steps"]) == 6  # 5 tool steps + admission
