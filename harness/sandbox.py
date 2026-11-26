"""Sandboxes: where the agent's tool calls actually run.

`DockerSandbox` is the real one: a fresh, locked-down container per run.
`LocalSandbox` runs in a temp directory on the host with NO isolation; it
exists only so unit tests can exercise the agent loop without Docker.

Both expose the same five primitives, which is all the tools need:
    exec(argv, timeout_s) -> ExecResult
    read_bytes(path) / write_bytes(path, data)      paths relative to the workspace
    copy_in(host_dir, name)                          host_dir -> <workspace>/<name>/
    copy_out(dest_dir)                               <workspace> -> dest_dir/workspace/

Every setting below is explained in docs/sandbox.md.
"""

from __future__ import annotations

import io
import posixpath
import shutil
import subprocess
import tarfile
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

WORKSPACE = "/workspace"
AGENT_UID = 1000
LABEL = {"eval-harness": "1"}
MAX_READ_BYTES = 1_000_000
MAX_COPY_OUT_BYTES = 100_000_000


@dataclass
class SandboxLimits:
    image: str = "eval-harness-sandbox:latest"
    cpus: float = 1.0
    memory: str = "512m"
    pids_limit: int = 256
    command_timeout_s: int = 60

    @classmethod
    def from_config(cls, cfg: dict[str, Any]) -> "SandboxLimits":
        fields = cls.__dataclass_fields__
        return cls(**{k: v for k, v in cfg.items() if k in fields})


@dataclass
class ExecResult:
    exit_code: int
    output: str  # stdout and stderr interleaved, as a terminal would show them
    timed_out: bool
    duration_s: float


class SandboxError(Exception):
    """A tool-level failure the agent should see (bad path, missing file...)."""


class Sandbox(Protocol):
    def exec(self, argv: list[str], timeout_s: int | None = None) -> ExecResult: ...
    def read_bytes(self, path: str) -> bytes: ...
    def write_bytes(self, path: str, data: bytes) -> None: ...
    def copy_in(self, host_dir: Path, name: str) -> None: ...
    def copy_out(self, dest_dir: Path) -> Path: ...
    def close(self) -> None: ...
    def info(self) -> dict[str, Any]: ...


def safe_relpath(path: str) -> str:
    """Normalize an agent-supplied path and keep it inside the workspace.

    Accepts "src/a.py", "./src/a.py", "/workspace/src/a.py".
    Rejects anything that resolves outside the workspace ("../x", "/etc/x").
    """
    if not isinstance(path, str) or not path.strip():
        raise SandboxError("path must be a non-empty string")
    p = path.strip().replace("\\", "/")
    if p == WORKSPACE or p.startswith(WORKSPACE + "/"):
        p = p[len(WORKSPACE) :].lstrip("/")
    if p.startswith("/"):
        raise SandboxError(f"path must be relative to {WORKSPACE}: {path!r}")
    norm = posixpath.normpath(p)
    if norm in (".", "") or norm == ".." or norm.startswith("../"):
        raise SandboxError(f"path is outside the workspace: {path!r}")
    return norm


def _tar_dir(host_dir: Path, arcname: str) -> bytes:
    """Tar a host directory, owned by the agent user, skipping bytecode caches."""

    def owned_by_agent(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        if "__pycache__" in info.name.split("/"):
            return None
        info.uid = info.gid = AGENT_UID
        info.uname = info.gname = "agent"
        return info

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        tar.add(str(host_dir), arcname=arcname, filter=owned_by_agent)
    return buf.getvalue()


def _tar_file(relpath: str, data: bytes) -> bytes:
    """Tar one file plus its parent directories, all owned by the agent user."""
    buf = io.BytesIO()
    now = time.time()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        parts = relpath.split("/")
        for i in range(1, len(parts)):
            d = tarfile.TarInfo("/".join(parts[:i]))
            d.type, d.mode, d.mtime = tarfile.DIRTYPE, 0o755, now
            d.uid = d.gid = AGENT_UID
            tar.addfile(d)
        f = tarfile.TarInfo(relpath)
        f.size, f.mode, f.mtime = len(data), 0o644, now
        f.uid = f.gid = AGENT_UID
        tar.addfile(f, io.BytesIO(data))
    return buf.getvalue()


def _extract(tar_bytes: bytes, dest: Path) -> list[str]:
    """Extract safely; return the names of entries that were skipped.

    The agent's code runs in the container and could plant entries such as a
    symlink to /etc/passwd. tarfile's "data" filter rejects absolute paths,
    "..", links pointing outside dest, and device files. We skip such entries
    (and report them) instead of failing, so one planted link cannot stop the
    rest of the workspace from being saved.
    """
    skipped: list[str] = []

    def keep_safe(member: tarfile.TarInfo, path: str) -> tarfile.TarInfo | None:
        try:
            return tarfile.data_filter(member, path)
        except tarfile.FilterError as e:
            skipped.append(f"{member.name}: {type(e).__name__}")
            return None

    with tarfile.open(fileobj=io.BytesIO(tar_bytes)) as tar:
        tar.extractall(dest, filter=keep_safe)
    return skipped


class DockerSandbox:
    """A fresh container for one run. Use as a context manager so it is always removed."""

    def __init__(self, limits: SandboxLimits, client: Any = None):
        import docker  # imported here so LocalSandbox users don't need the SDK

        self.limits = limits
        self.skipped_entries: list[str] = []
        # The SDK's HTTP timeout must exceed the longest exec, or a slow but
        # legitimate command would fail with a client-side ReadTimeout.
        self._client = client or docker.from_env(timeout=limits.command_timeout_s + 60)
        self._container = self._client.containers.run(
            limits.image,
            command=["sleep", "infinity"],  # keep alive; each tool call is an exec
            detach=True,
            network_mode="none",
            mem_limit=limits.memory,
            memswap_limit=limits.memory,  # equal to mem_limit => no swap
            nano_cpus=int(limits.cpus * 1_000_000_000),
            pids_limit=limits.pids_limit,
            cap_drop=["ALL"],
            security_opt=["no-new-privileges"],
            init=True,
            user=str(AGENT_UID),
            working_dir=WORKSPACE,
            labels=LABEL,
        )

    # -- lifecycle ---------------------------------------------------------
    def __enter__(self) -> "DockerSandbox":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        # We do this instead of auto_remove=True: auto_remove would delete the
        # container before we could copy the final workspace out.
        if self._container is not None:
            try:
                self._container.remove(force=True)
            finally:
                self._container = None

    def info(self) -> dict[str, Any]:
        image = self._client.images.get(self.limits.image)
        return {
            "kind": "docker",
            "image": self.limits.image,
            "image_id": image.id,
            "network": "none",
            "cpus": self.limits.cpus,
            "memory": self.limits.memory,
            "pids_limit": self.limits.pids_limit,
            "command_timeout_s": self.limits.command_timeout_s,
        }

    # -- primitives --------------------------------------------------------
    def exec(self, argv: list[str], timeout_s: int | None = None) -> ExecResult:
        t = timeout_s or self.limits.command_timeout_s
        # Docker's exec API has no timeout, so we enforce it inside the
        # container: SIGTERM at t seconds, SIGKILL 5 s later.
        cmd = ["timeout", "-k", "5", str(t), *argv]
        start = time.monotonic()
        res = self._container.exec_run(cmd, user=str(AGENT_UID), workdir=WORKSPACE, demux=False)
        out = (res.output or b"").decode("utf-8", errors="replace")
        return ExecResult(res.exit_code, out, res.exit_code == 124, time.monotonic() - start)

    def read_bytes(self, path: str) -> bytes:
        import docker.errors

        rel = safe_relpath(path)
        try:
            stream, stat = self._container.get_archive(f"{WORKSPACE}/{rel}")
        except docker.errors.NotFound:
            raise SandboxError(f"no such file: {rel}") from None
        if stat.get("size", 0) > MAX_READ_BYTES:
            raise SandboxError(f"file too large to read ({stat['size']} bytes): {rel}")
        with tarfile.open(fileobj=io.BytesIO(b"".join(stream))) as tar:
            member = tar.next()
            if member is None or not member.isfile():
                raise SandboxError(f"not a regular file: {rel}")
            f = tar.extractfile(member)
            assert f is not None
            return f.read()

    def write_bytes(self, path: str, data: bytes) -> None:
        rel = safe_relpath(path)
        ok = self._container.put_archive(WORKSPACE, _tar_file(rel, data))
        if not ok:
            raise SandboxError(f"could not write {rel}")

    def copy_in(self, host_dir: Path, name: str) -> None:
        self._container.put_archive(WORKSPACE, _tar_dir(Path(host_dir), safe_relpath(name)))

    def copy_out(self, dest_dir: Path) -> Path:
        stream, _ = self._container.get_archive(WORKSPACE)
        data = b""
        for chunk in stream:
            data += chunk
            if len(data) > MAX_COPY_OUT_BYTES:
                raise SandboxError("workspace too large to copy out")
        dest_dir.mkdir(parents=True, exist_ok=True)
        self.skipped_entries = _extract(data, dest_dir)  # archive's top folder is "workspace/"
        return dest_dir / "workspace"


class LocalSandbox:
    """Runs commands in a host temp directory. NOT ISOLATED. Unit tests only."""

    def __init__(self, command_timeout_s: int = 60):
        self.command_timeout_s = command_timeout_s
        self._tmp = Path(tempfile.mkdtemp(prefix="eval-local-"))
        self.root = self._tmp / "workspace"
        self.root.mkdir()

    def __enter__(self) -> "LocalSandbox":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        shutil.rmtree(self._tmp, ignore_errors=True)

    def info(self) -> dict[str, Any]:
        return {"kind": "local (not isolated)"}

    def exec(self, argv: list[str], timeout_s: int | None = None) -> ExecResult:
        start = time.monotonic()
        try:
            p = subprocess.run(
                argv,
                cwd=self.root,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout_s or self.command_timeout_s,
            )
            return ExecResult(p.returncode, p.stdout.decode(errors="replace"), False, time.monotonic() - start)
        except subprocess.TimeoutExpired as e:
            out = (e.stdout or b"").decode(errors="replace")
            return ExecResult(124, out, True, time.monotonic() - start)

    def read_bytes(self, path: str) -> bytes:
        p = self.root / safe_relpath(path)
        if not p.is_file():
            raise SandboxError(f"no such file: {safe_relpath(path)}")
        return p.read_bytes()

    def write_bytes(self, path: str, data: bytes) -> None:
        p = self.root / safe_relpath(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def copy_in(self, host_dir: Path, name: str) -> None:
        shutil.copytree(host_dir, self.root / safe_relpath(name), ignore=shutil.ignore_patterns("__pycache__"))

    def copy_out(self, dest_dir: Path) -> Path:
        dest = dest_dir / "workspace"
        shutil.copytree(self.root, dest)
        return dest


def cleanup_orphans(client: Any = None) -> int:
    """Remove containers left behind by a crashed harness. Returns how many."""
    import docker

    client = client or docker.from_env()
    containers = client.containers.list(all=True, filters={"label": "eval-harness=1"})
    for c in containers:
        c.remove(force=True)
    return len(containers)
