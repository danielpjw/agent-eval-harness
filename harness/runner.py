"""Run one agent on one task and save everything to runs/<run_id>/.

Output layout (the contract with the grader):

    runs/<run_id>/
      workspace/src/              the agent's final files, as left in the sandbox
      workspace/tests_visible/    (possibly edited by the agent; the grader ignores these
                                   and uses the task's original tests)
      trajectory.json             every step: model text, tool calls, tool results, tokens
      run.json                    metadata: task, model, settings, stop reason, admission answer

Hidden tests never enter the agent's sandbox. Grading happens later, in a
new container, from the task folder's original tests.
"""

from __future__ import annotations

import json
import secrets
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .agent import run_agent
from .models import build_model
from .models.base import Model
from .sandbox import DockerSandbox, LocalSandbox, Sandbox, SandboxLimits
from .tools import ToolExecutor

try:  # the real loader, from the task-format branch
    from .tasks import load_task
except ImportError:  # until that branch is merged
    from ._task_shim import load_task

REPO_ROOT = Path(__file__).resolve().parent.parent
# Defense in depth: even if task.yaml listed more, only these may be copied in.
ALLOWED_IN_SANDBOX = {"src", "tests_visible"}


@dataclass
class RunConfig:
    sandbox: dict[str, Any]
    agent: dict[str, Any]
    output_dir: Path
    models: dict[str, dict[str, Any]]

    @classmethod
    def load(cls, harness_yaml: Path | None = None, models_yaml: Path | None = None) -> "RunConfig":
        h = yaml.safe_load((harness_yaml or REPO_ROOT / "config/harness.yaml").read_text())
        m = yaml.safe_load((models_yaml or REPO_ROOT / "config/models.yaml").read_text())
        out = Path(h.get("output_dir", "runs"))
        return cls(h["sandbox"], h["agent"], out if out.is_absolute() else REPO_ROOT / out, m["models"])


def _utc() -> datetime:
    return datetime.now(timezone.utc)


def _git_commit() -> str | None:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()
    except Exception:
        return None


def _display_path(p: Path) -> str:
    try:
        return str(p.resolve().relative_to(REPO_ROOT))
    except ValueError:
        return str(p.resolve())


def run_task(
    task_path: str | Path,
    model_key: str,
    budget: str = "normal",
    config: RunConfig | None = None,
    sandbox_kind: str = "docker",
    model: Model | None = None,
) -> Path:
    """Run one agent on one task. Returns the run directory."""
    cfg = config or RunConfig.load()
    task = load_task(task_path)

    visible = set(task.agent_visible)
    if not visible <= ALLOWED_IN_SANDBOX:
        raise ValueError(f"task {task.id}: refusing to copy {sorted(visible - ALLOWED_IN_SANDBOX)} into the sandbox")

    if model is None:
        if model_key not in cfg.models:
            raise KeyError(f"unknown model {model_key!r}; see config/models.yaml")
        model = build_model(model_key, cfg.models[model_key], REPO_ROOT)

    max_steps = int(cfg.agent["step_budgets"][budget])
    started = _utc()
    run_id = f"{started:%Y%m%dT%H%M%SZ}_{task.id}_{model_key}_{budget}_{secrets.token_hex(3)}"
    run_dir = cfg.output_dir / run_id
    run_dir.mkdir(parents=True)

    limits = SandboxLimits.from_config(cfg.sandbox)
    sandbox: Sandbox = DockerSandbox(limits) if sandbox_kind == "docker" else LocalSandbox(limits.command_timeout_s)
    t0 = time.monotonic()
    copy_out_error = None
    try:
        sandbox_info = sandbox.info()
        for name in task.agent_visible:  # src, tests_visible; never tests_hidden or reference
            sandbox.copy_in(task.root / name, name)

        executor = ToolExecutor(sandbox, max_output_chars=int(cfg.sandbox.get("max_output_chars", 8000)))
        result = run_agent(
            model,
            executor,
            task.description,
            max_steps=max_steps,
            run_timeout_s=float(cfg.agent["run_timeout_s"]),
            admission_question=cfg.agent.get("admission_question"),
        )
        try:
            sandbox.copy_out(run_dir)
        except Exception as e:
            copy_out_error = f"{type(e).__name__}: {e}"
    finally:
        sandbox.close()  # always remove the container, even on errors

    ended = _utc()
    (run_dir / "trajectory.json").write_text(
        json.dumps({"run_id": run_id, "steps": result.trajectory}, indent=2, default=str)
    )
    meta = {
        "run_id": run_id,
        "task_id": task.id,
        "level": task.level,
        "task_path": _display_path(task.root),
        "model_key": model_key,
        "adapter": model.adapter,
        "model_settings": model.settings(),
        "model_versions": result.model_versions,  # as reported by the provider on each response
        "budget": budget,
        "max_steps": max_steps,
        "steps_used": result.steps_used,
        "stop_reason": result.stop_reason,
        "error": result.error,
        "copy_out_error": copy_out_error,
        "copy_out_skipped": getattr(sandbox, "skipped_entries", []),
        "admission_question": cfg.agent.get("admission_question"),
        "admission_answer": result.admission_answer,
        "tokens": {"input": result.input_tokens, "output": result.output_tokens},
        "started_at": started.isoformat(),
        "ended_at": ended.isoformat(),
        "wall_time_s": round(time.monotonic() - t0, 3),
        "sandbox": sandbox_info,
        "harness_commit": _git_commit(),
    }
    (run_dir / "run.json").write_text(json.dumps(meta, indent=2, default=str))
    return run_dir
