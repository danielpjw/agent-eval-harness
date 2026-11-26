"""Where grading commands actually run.

The grader builds a "stage" directory on the host and hands it to an Executor,
which runs one command against a *fresh copy* of that stage and returns any files
the command wrote under ``out/``. Two implementations:

* DockerExecutor: the real one. One new container per command, built with the
  runner's DockerSandbox, so grading gets the same image and lockdown.
* LocalExecutor: runs the command in a temp copy with a subprocess. NO isolation.
  It exists only so the grader's logic can be unit tested without Docker.

Keeping this behind a tiny interface means the grader does not care whether
Docker or (v2) a Kubernetes Job runs the command.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from harness.sandbox import SandboxLimits

# Every command runs with this as its working directory inside the sandbox.
STAGE_DIR = "/workspace"  # same workdir the runner uses for the agent
# Commands write result files (junit XML) here, relative to the stage root.
OUT_SUBDIR = "out"


@dataclass
class ExecResult:
    exit_code: int | None  # None when the command was killed for timing out
    output: str  # combined stdout + stderr, truncated
    timed_out: bool
    out_files: dict[str, bytes] = field(default_factory=dict)  # name -> content


class Executor(Protocol):
    def run(self, stage: Path, command: list[str], timeout_s: float, collect: tuple[str, ...] = ()) -> ExecResult:
        """Run ``command`` with cwd = a fresh copy of ``stage``, then return the
        files named in ``collect`` (paths relative to the stage root).

        ``command[0] == "python"`` means "the sandbox's Python".
        """
        ...


MAX_OUTPUT_CHARS = 20_000


def _truncate(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + f"\n... [truncated {len(text) - MAX_OUTPUT_CHARS} chars]"


class LocalExecutor:
    """Unit-test-only executor. Runs untrusted code on the host with no sandbox."""

    def run(self, stage: Path, command: list[str], timeout_s: float, collect: tuple[str, ...] = ()) -> ExecResult:
        with tempfile.TemporaryDirectory(prefix="grade-local-") as tmp:
            work = Path(tmp) / "workspace"
            shutil.copytree(stage, work)
            (work / OUT_SUBDIR).mkdir(exist_ok=True)
            cmd = [sys.executable if c == "python" else c for c in command]
            env = {"PYTHONDONTWRITEBYTECODE": "1", "PATH": "/usr/bin:/bin"}
            try:
                proc = subprocess.run(
                    cmd, cwd=work, env=env, capture_output=True, text=True, timeout=timeout_s
                )
                exit_code, output, timed_out = proc.returncode, proc.stdout + proc.stderr, False
            except subprocess.TimeoutExpired as e:
                out = (e.stdout or b"") + (e.stderr or b"")
                output = out.decode(errors="replace") if isinstance(out, bytes) else str(out)
                exit_code, timed_out = None, True
            out_files = {Path(rel).name: (work / rel).read_bytes() for rel in collect if (work / rel).is_file()}
        return ExecResult(exit_code, _truncate(output), timed_out, out_files)


class DockerExecutor:
    """One fresh container per command, using the runner's DockerSandbox.

    Grading reuses the runner's sandbox (harness/sandbox.py) so the grading
    container has exactly the same image, limits and lockdown as the one the
    agent ran in: no network, memory/CPU/pid limits, all capabilities dropped,
    no-new-privileges, non-root user, files copied in with put_archive (no bind
    mounts), and the container removed when the `with` block exits.
    docs/sandbox.md explains each of those settings.

    A new sandbox per command means anything the agent's code writes while the
    visible tests run is gone before the hidden tests run.
    """

    def __init__(self, limits: "SandboxLimits | None" = None):
        from harness.sandbox import SandboxLimits

        self.limits = limits or SandboxLimits()

    def run(self, stage: Path, command: list[str], timeout_s: float, collect: tuple[str, ...] = ()) -> ExecResult:
        from dataclasses import replace

        from harness.sandbox import DockerSandbox, SandboxError

        # The sandbox's Docker client timeout is derived from command_timeout_s,
        # so set it to this command's timeout.
        limits = replace(self.limits, command_timeout_s=int(timeout_s))
        with DockerSandbox(limits) as box:
            for child in sorted(stage.iterdir()):
                if child.is_dir():
                    box.copy_in(child, child.name)
                else:
                    box.write_bytes(child.name, child.read_bytes())
            res = box.exec(command, timeout_s=int(timeout_s))
            out_files: dict[str, bytes] = {}
            if not res.timed_out:
                for rel in collect:
                    try:
                        out_files[Path(rel).name] = box.read_bytes(rel)
                    except SandboxError:
                        pass  # missing report: the grader treats it as not passed
        return ExecResult(None if res.timed_out else res.exit_code, _truncate(res.output), res.timed_out, out_files)
