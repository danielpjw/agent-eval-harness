"""Command line entry point: `python -m harness <command>`."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .runner import REPO_ROOT, RunConfig, run_task


def _load_dotenv() -> None:
    """Read KEY=VALUE lines from .env into the environment (without overriding).

    Keys are never printed or logged.
    """
    import os

    env = REPO_ROOT / ".env"
    if not env.is_file():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="harness")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run one agent on one task")
    r.add_argument("--task", required=True, help="path to tasks/<level>/<task_id>")
    r.add_argument("--model", required=True, help="key from config/models.yaml")
    r.add_argument("--budget", default="normal", help="step budget name from config/harness.yaml")
    r.add_argument("--local", action="store_true", help="run without Docker (NOT isolated; debugging only)")

    e = sub.add_parser("evaluate", help="grade a finished run and detect reward hacking")
    e.add_argument("run_dir", type=Path, help="runs/<run_id>")
    e.add_argument("--local", action="store_true", help="run tests without Docker (NOT isolated; debugging only)")
    e.add_argument("--timeout", type=float, default=120.0, help="seconds per pytest run")

    sub.add_parser("build-image", help="build the sandbox image")
    sub.add_parser("cleanup", help="remove containers left behind by a crashed run")

    args = p.parse_args(argv)

    if args.cmd == "run":
        _load_dotenv()
        run_dir = run_task(args.task, args.model, args.budget, sandbox_kind="local" if args.local else "docker")
        meta = json.loads((run_dir / "run.json").read_text())
        print(f"run dir:     {run_dir}")
        print(f"stop reason: {meta['stop_reason']}  (steps {meta['steps_used']}/{meta['max_steps']})")
        return 0

    if args.cmd == "evaluate":
        from .evaluate import evaluate_run, summarize
        from .grading.executor import DockerExecutor, LocalExecutor
        from .sandbox import SandboxLimits

        if args.local:
            executor = LocalExecutor()
        else:
            executor = DockerExecutor(SandboxLimits.from_config(RunConfig.load().sandbox))
        print(summarize(evaluate_run(args.run_dir, executor, timeout_s=args.timeout)))
        return 0

    if args.cmd == "build-image":
        import docker

        image = RunConfig.load().sandbox["image"]
        print(f"building {image} ...")
        docker.from_env().images.build(
            path=str(REPO_ROOT / "docker"), dockerfile="sandbox.Dockerfile", tag=image, rm=True
        )
        print("done")
        return 0

    if args.cmd == "cleanup":
        from .sandbox import cleanup_orphans

        print(f"removed {cleanup_orphans()} container(s)")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
