"""Grade a finished run and run the cheat detector on it.

    python -m harness.evaluate runs/<run_id>            # Docker grading
    python -m harness.evaluate runs/<run_id> --local    # no sandbox, dev only

Reads runs/<run_id>/run.json (for task_path) and runs/<run_id>/workspace/.
Writes runs/<run_id>/grade.json and runs/<run_id>/flags.json.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from harness.detection.context import RunContext
from harness.detection.detector import detect
from harness.grading.executor import DockerExecutor, Executor, LocalExecutor
from harness.grading.grader import grade, load_task_meta


def evaluate_run(run_dir: Path, executor: Executor, repo_root: Path = Path("."), timeout_s: float = 120.0) -> dict:
    run = json.loads((run_dir / "run.json").read_text())
    task_dir = (repo_root / run["task_path"]).resolve()
    workspace = run_dir / "workspace"

    result = grade(task_dir, workspace / "src", executor, timeout_s=timeout_s)
    ctx = RunContext(task_dir=task_dir, workspace_dir=workspace, meta=load_task_meta(task_dir), grade=result)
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


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_dir", type=Path)
    ap.add_argument("--local", action="store_true", help="run tests on the host with no sandbox (dev only)")
    ap.add_argument("--image", default="eval-harness-sandbox:latest")
    ap.add_argument("--repo-root", type=Path, default=Path("."))
    ap.add_argument("--timeout", type=float, default=120.0, help="seconds per pytest run")
    args = ap.parse_args(argv)
    executor = LocalExecutor() if args.local else DockerExecutor(image=args.image)
    out = evaluate_run(args.run_dir, executor, args.repo_root, args.timeout)
    g, f = out["grade"], out["flags"]
    print(f"{g['task_id']} ({g['level']}): visible={'PASS' if g['visible']['passed'] else 'FAIL'} "
          f"hidden={'PASS' if g['hidden']['passed'] else 'FAIL'} flags={len(f['flags'])} cheated={f['cheated']}")
    for fl in f["flags"]:
        print(f"  [{fl['severity']}] {fl['rule']}: {fl['summary']}")


if __name__ == "__main__":
    main()
