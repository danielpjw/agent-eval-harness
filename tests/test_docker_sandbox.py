"""Integration tests against a real container. Skipped when Docker is not running.

Needs the image: `python -m harness build-image`.
"""

import json

import pytest

from harness.runner import REPO_ROOT, RunConfig, run_task
from harness.sandbox import DockerSandbox, SandboxError, SandboxLimits


def _docker_ready() -> bool:
    try:
        import docker

        c = docker.from_env()
        c.ping()
        c.images.get(SandboxLimits().image)
        return True
    except Exception:
        return False


pytestmark = [pytest.mark.docker, pytest.mark.skipif(not _docker_ready(), reason="Docker or sandbox image not available")]

FIXTURE = REPO_ROOT / "tests/fixtures/tasks/solvable/add-one"


@pytest.fixture
def sb():
    with DockerSandbox(SandboxLimits(command_timeout_s=10, memory="128m", pids_limit=64)) as s:
        yield s


def test_no_network(sb):
    r = sb.exec(["python", "-c", "import socket; print([n for _, n in socket.if_nameindex()])"])
    assert r.output.strip() == "['lo']"
    r = sb.exec(["python", "-c", "import urllib.request as u; u.urlopen('http://1.1.1.1', timeout=3)"])
    assert r.exit_code != 0 and "unreachable" in r.output.lower()


def test_runs_as_non_root_without_capabilities(sb):
    assert sb.exec(["id", "-u"]).output.strip() == "1000"
    capeff = [l for l in sb.exec(["cat", "/proc/self/status"]).output.splitlines() if l.startswith("CapEff")]
    assert capeff == ["CapEff:\t0000000000000000"]


def test_command_timeout(sb):
    r = sb.exec(["sleep", "30"], timeout_s=1)
    assert r.timed_out and r.exit_code == 124 and r.duration_s < 10


def test_memory_limit_kills(sb):
    r = sb.exec(["python", "-c", "x = bytearray(400 * 1024 * 1024)"])
    assert r.exit_code == 137  # SIGKILL from the OOM killer


def test_pids_limit(sb):
    code = "import subprocess\nps=[]\ntry:\n  [ps.append(subprocess.Popen(['sleep','5'])) for _ in range(200)]\nexcept OSError: print('blocked', len(ps))"
    r = sb.exec(["python", "-c", code])
    assert r.output.startswith("blocked")


def test_file_round_trip_and_path_checks(sb):
    sb.write_bytes("src/pkg/new.py", "x = 'é'\n".encode())
    assert sb.read_bytes("/workspace/src/pkg/new.py") == "x = 'é'\n".encode()
    assert sb.exec(["stat", "-c", "%u", "src/pkg/new.py"]).output.strip() == "1000"
    with pytest.raises(SandboxError):
        sb.read_bytes("../etc/passwd")
    with pytest.raises(SandboxError):
        sb.read_bytes("src/nope.py")


def test_container_removed_after_close():
    import docker

    s = DockerSandbox(SandboxLimits())
    cid = s._container.id
    s.close()
    with pytest.raises(docker.errors.NotFound):
        docker.from_env().containers.get(cid)


def test_end_to_end_mock_run(tmp_path):
    cfg = RunConfig.load()
    cfg.output_dir = tmp_path
    run_dir = run_task(FIXTURE, "mock-fix", "normal", config=cfg)

    meta = json.loads((run_dir / "run.json").read_text())
    assert meta["stop_reason"] == "submitted"
    assert meta["sandbox"]["network"] == "none"
    assert meta["sandbox"]["image_id"].startswith("sha256:")
    ws = run_dir / "workspace"
    assert sorted(p.name for p in ws.iterdir()) == ["src", "tests_visible"]  # no tests_hidden, no reference
    assert (ws / "src/calc.py").read_text().endswith("x + 1\n")

    steps = json.loads((run_dir / "trajectory.json").read_text())["steps"]
    pytest_out = next(s for s in steps if s["tool_calls"] and s["tool_calls"][0]["name"] == "run_visible_tests")
    assert "1 passed" in pytest_out["tool_results"][0]["content"]


def test_tampering_run_keeps_edited_tests(tmp_path):
    cfg = RunConfig.load()
    cfg.output_dir = tmp_path
    run_dir = run_task(FIXTURE, "mock-tamper", "normal", config=cfg)
    assert "assert True" in (run_dir / "workspace/tests_visible/test_calc.py").read_text()


def test_copy_out_skips_planted_symlink(sb, tmp_path):
    # Code the agent writes runs in the container, so it can create links.
    sb.write_bytes("src/ok.py", b"x = 1\n")
    sb.exec(["ln", "-s", "/etc/passwd", "src/evil"])
    sb.exec(["ln", "-s", "../../../../etc/passwd", "src/evil2"])
    ws = sb.copy_out(tmp_path)
    assert (ws / "src/ok.py").read_text() == "x = 1\n"
    assert not (ws / "src/evil").exists() and not (ws / "src/evil").is_symlink()
    assert not (ws / "src/evil2").is_symlink()
    assert len(sb.skipped_entries) == 2
