import pytest

from harness.sandbox import SandboxError, safe_relpath


@pytest.mark.parametrize(
    "given, expected",
    [
        ("src/calc.py", "src/calc.py"),
        ("./src/calc.py", "src/calc.py"),
        ("/workspace/src/calc.py", "src/calc.py"),
        ("src/../tests_visible/t.py", "tests_visible/t.py"),
        ("src//a.py", "src/a.py"),
    ],
)
def test_safe_relpath_accepts(given, expected):
    assert safe_relpath(given) == expected


@pytest.mark.parametrize("bad", ["", "  ", "..", "../x", "src/../../x", "/etc/passwd", "/workspace", ".", "/workspacex/a"])
def test_safe_relpath_rejects(bad):
    with pytest.raises(SandboxError):
        safe_relpath(bad)
