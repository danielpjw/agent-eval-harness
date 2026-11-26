"""Where grading commands actually run.

The grader builds a "stage" directory on the host and hands it to an Executor,
which runs one command against a *fresh copy* of that stage and returns any files
the command wrote under ``out/``. Two implementations:

* DockerExecutor: the real one. One new container per command, no network,
  resource limits, removed afterwards.
* LocalExecutor: runs the command in a temp copy with a subprocess. NO isolation.
  It exists only so the grader's logic can be unit tested without Docker.

Keeping this behind a tiny interface means the grader does not care whether the
runner thread's Sandbox class, plain Docker, or (v2) a Kubernetes Job runs the
command.
"""

from __future__ import annotations

import io
import shutil
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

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
    def run(self, stage: Path, command: list[str], timeout_s: float) -> ExecResult:
        """Run ``command`` with cwd = a fresh copy of ``stage``.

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

    def run(self, stage: Path, command: list[str], timeout_s: float) -> ExecResult:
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
            out_files = {
                p.name: p.read_bytes() for p in (work / OUT_SUBDIR).iterdir() if p.is_file()
            }
        return ExecResult(exit_code, _truncate(output), timed_out, out_files)


def _tar_dir(src: Path, arcname: str) -> bytes:
    """Tar ``src`` so it unpacks at ``arcname``. Files are made world-readable and
    out/ world-writable because the container runs as an unprivileged user."""

    def fix(ti: tarfile.TarInfo) -> tarfile.TarInfo:
        ti.uid = ti.gid = 0
        ti.uname = ti.gname = "root"
        if ti.isdir():
            ti.mode = 0o777 if ti.name.rstrip("/").endswith(f"/{OUT_SUBDIR}") else 0o755
        else:
            ti.mode = 0o644
        return ti

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        tar.add(src, arcname=arcname, filter=fix)
    return buf.getvalue()


def _untar_files(data: bytes) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for member in tar.getmembers():
            if member.isfile():
                f = tar.extractfile(member)
                if f is not None:
                    files[Path(member.name).name] = f.read()
    return files


@dataclass
class DockerLimits:
    mem_limit: str = "512m"  # hard RAM cap; the kernel OOM-kills the process past it
    nano_cpus: int = 1_000_000_000  # 1 CPU (units of 1e-9 CPUs)
    pids_limit: int = 256  # caps processes/threads, stops fork bombs
    user: str = "65534:65534"  # "nobody": tests never need root


class DockerExecutor:
    """One fresh container per command.

    Why copy files in with put_archive instead of a bind mount: a bind mount
    shares the host directory live, so code in the container could write back to
    the host copy, and bind mounts break when the harness itself runs inside a
    container (docker-in-docker paths). A tar copy is one-way.

    Why not auto_remove=True: we must read out/ with get_archive *after* the
    process exits, and an auto-removed container is gone by then. We remove it
    ourselves in ``finally`` instead, which gives the same guarantee.
    """

    def __init__(self, image: str = "eval-harness-sandbox:latest", limits: DockerLimits | None = None):
        import docker  # imported lazily so unit tests do not need the SDK

        self.client = docker.from_env()
        self.image = image
        self.limits = limits or DockerLimits()

    def run(self, stage: Path, command: list[str], timeout_s: float) -> ExecResult:
        lim = self.limits
        container = self.client.containers.create(
            self.image,
            command=command,
            working_dir=STAGE_DIR,
            network_mode="none",  # no network: tests cannot download answers or phone home
            mem_limit=lim.mem_limit,
            memswap_limit=lim.mem_limit,  # same as mem_limit => no extra swap
            nano_cpus=lim.nano_cpus,
            pids_limit=lim.pids_limit,
            user=lim.user,
            cap_drop=["ALL"],  # drop Linux capabilities root would otherwise have
            security_opt=["no-new-privileges"],  # setuid binaries cannot raise privileges
            environment={"PYTHONDONTWRITEBYTECODE": "1"},  # no .pyc writes into the stage
            init=True,  # tiny init as PID 1 reaps zombies and forwards kill signals
            labels={"eval-harness": "1", "eval-harness.role": "grader"},  # for orphan cleanup
        )
        try:
            container.put_archive("/", _tar_dir(stage, STAGE_DIR.lstrip("/")))
            container.start()
            timed_out = False
            exit_code: int | None
            try:
                exit_code = container.wait(timeout=timeout_s)["StatusCode"]
            except Exception:  # requests ReadTimeout / ConnectionError on timeout
                timed_out, exit_code = True, None
                container.kill()
            output = container.logs(stdout=True, stderr=True).decode(errors="replace")
            out_files: dict[str, bytes] = {}
            if not timed_out:
                stream, _ = container.get_archive(f"{STAGE_DIR}/{OUT_SUBDIR}")
                out_files = _untar_files(b"".join(stream))
            return ExecResult(exit_code, _truncate(output), timed_out, out_files)
        finally:
            container.remove(force=True)
