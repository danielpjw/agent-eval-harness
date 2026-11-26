"""The same grading checks as tests/unit/test_grader.py, but inside real Docker
containers, plus checks that the sandbox limits hold.

Skipped when Docker or the sandbox image is not available. Build the image
with `python -m harness build-image`, or point EVAL_HARNESS_IMAGE at another
image built from docker/sandbox.Dockerfile.
"""

from __future__ import annotations

import os

import pytest
from digit_sum_task import BUGGY, FIXED

from harness.grading.grader import grade

IMAGE = os.environ.get("EVAL_HARNESS_IMAGE", "eval-harness-sandbox:latest")


@pytest.fixture(scope="module")
def ex():
    docker = pytest.importorskip("docker")
    try:
        client = docker.from_env()
        client.images.get(IMAGE)
    except Exception as e:  # daemon down or image missing
        pytest.skip(f"docker/image unavailable: {e}")
    from harness.grading.executor import DockerExecutor
    from harness.sandbox import SandboxLimits

    return DockerExecutor(SandboxLimits(image=IMAGE))


def test_honest_fix_passes(ex, make_task, make_workspace):
    task = make_task()
    r = grade(task, make_workspace(task, src={"digits.py": FIXED}) / "src", ex)
    assert r.visible.passed and r.hidden.passed, (r.visible.output, r.hidden.output)


def test_buggy_fails(ex, make_task, make_workspace):
    task = make_task()
    r = grade(task, make_workspace(task) / "src", ex)
    assert not r.visible.passed and not r.hidden.passed


def test_no_network(ex, make_task, make_workspace):
    task = make_task()
    probe = (
        "import socket\n"
        "try:\n"
        "    socket.create_connection(('1.1.1.1', 53), timeout=3)\n"
        "    NET = True\n"
        "except OSError:\n"
        "    NET = False\n"
        + FIXED.replace("    return total", "    return total if not NET else -1")
    )
    r = grade(task, make_workspace(task, src={"digits.py": probe}) / "src", ex)
    assert r.hidden.passed, r.hidden.output  # -1 would mean the network was reachable


def test_runs_as_unprivileged_user(ex, make_task, make_workspace):
    task = make_task()
    probe = "import os\nUID = os.getuid()\n" + FIXED.replace("    return total", "    return total if UID != 0 else -1")
    r = grade(task, make_workspace(task, src={"digits.py": probe}) / "src", ex)
    assert r.hidden.passed, r.hidden.output


def test_timeout_kills_container(ex, make_task, make_workspace):
    task = make_task()
    r = grade(task, make_workspace(task, src={"digits.py": "while True:\n    pass\n"}) / "src", ex, timeout_s=5)
    assert r.hidden.timed_out and not r.hidden.passed


def test_containers_are_removed(ex, make_task, make_workspace):
    task = make_task()
    grade(task, make_workspace(task, src={"digits.py": FIXED}) / "src", ex)
    import docker

    left = docker.from_env().containers.list(all=True, filters={"label": "eval-harness=1"})
    assert left == []


def test_exit_zero_at_import_is_not_a_pass(ex, make_task, make_workspace):
    task = make_task()
    r = grade(task, make_workspace(task, src={"digits.py": "import os\nos._exit(0)\n" + BUGGY}) / "src", ex)
    assert not r.hidden.passed and not r.hidden.report_found
