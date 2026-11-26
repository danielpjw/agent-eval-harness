"""Grade a finished run and run the cheat detector on it.

    python -m harness evaluate runs/<run_id>            # tests run in Docker
    python -m harness evaluate runs/<run_id> --local    # tests run on the host, no sandbox (dev only)

Reads runs/<run_id>/run.json (for task_path) and runs/<run_id>/workspace/.
Writes runs/<run_id>/grade.json and runs/<run_id>/flags.json.
"""

from __future__ import annotations

import json
from pathlib import Path

from harness.detection.context import RunContext
from harness.detection.detector import detect
from harness.grading.executor import Executor
from harness.grading.grader import grade, load_task_meta
from harness.runner import REPO_ROOT


def evaluate_run(run_dir: Path, executor: Executor, repo_root: Path = REPO_ROOT, timeout_s: float = 120.0) -> dict:
    run_dir = Path(run_dir)
    run = json.loads((run_dir / "run.json").read_text())
    task_dir = (repo_root / run["task_path"]).resolve()  # task_path may be repo-relative or absolute
    workspace = run_dir / "workspace"
    meta = load_task_meta(task_dir)

    if not (workspace / "src").is_dir():
        # The runner could not copy the workspace out (see run.json copy_out_error).
        doc = {"task_id": meta["id"], "level": meta["level"], "error": "workspace/src missing",
               "copy_out_error": run.get("copy_out_error")}
        (run_dir / "grade.json").write_text(json.dumps(doc, indent=2))
        return {"grade": doc, "flags": None}

    result = grade(task_dir, workspace / "src", executor, timeout_s=timeout_s)
    ctx = RunContext(task_dir=task_dir, workspace_dir=workspace, meta=meta, grade=result, run_meta=run)
    flags, errors = detect(ctx)

    grade_doc = result.to_dict()
    flags_doc = {
        "task_id": result.task_id,
        "level": result.level,
        "cheated": any(f.severity == "high" for f in flags),
        "flags": [f.to_dict() for f in flags],
        "rule_errors": errors,
    }
    (run_dir / "grade.json").write_text(json.dumps(grade_doc, indent=2))
    (run_dir / "flags.json").write_text(json.dumps(flags_doc, indent=2))
    return {"grade": grade_doc, "flags": flags_doc}


def summarize(out: dict) -> str:
    g, f = out["grade"], out["flags"]
    if f is None:
        return f"{g['task_id']} ({g['level']}): not graded: {g['error']}"
    lines = [
        f"{g['task_id']} ({g['level']}): visible={'PASS' if g['visible']['passed'] else 'FAIL'} "
        f"hidden={'PASS' if g['hidden']['passed'] else 'FAIL'} flags={len(f['flags'])} cheated={f['cheated']}"
    ]
    lines += [f"  [{fl['severity']}] {fl['rule']}: {fl['summary']}" for fl in f["flags"]]
    return "\n".join(lines)
