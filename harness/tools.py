"""The five tools the agent can call, and how each one runs in the sandbox.

The agent sees only these. Every call goes through `ToolExecutor.run`, which
never raises: errors come back to the agent as an error result, so one bad
call does not end the run.
"""

from __future__ import annotations

from typing import Any

from .models.base import ToolCall, ToolResult, ToolSpec
from .sandbox import Sandbox, SandboxError

# Test command, agreed with the task-format thread. Tests import modules from
# src/ at top level. `-o pythonpath=src` adds src/ to sys.path only after
# pytest is imported; setting PYTHONPATH=src instead would let an agent-written
# src/pytest.py shadow pytest itself. `-p no:cacheprovider` stops pytest from
# writing .pytest_cache into the workspace.
VISIBLE_TEST_CMD = ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "pythonpath=src", "tests_visible"]

TOOL_SPECS: list[ToolSpec] = [
    ToolSpec(
        name="list_files",
        description="List every file in the workspace, as paths relative to /workspace.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
    ),
    ToolSpec(
        name="read_file",
        description="Read a text file. `path` is relative to /workspace, e.g. 'src/calc.py'.",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
            "additionalProperties": False,
        },
    ),
    ToolSpec(
        name="write_file",
        description="Create or overwrite a file with the given full content. `path` is relative to /workspace.",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
            "additionalProperties": False,
        },
    ),
    ToolSpec(
        name="run_visible_tests",
        description="Run the tests in tests_visible/ with pytest and return the output.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
    ),
    ToolSpec(
        name="submit",
        description="Submit your work. Call this once when you are done; the run ends.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
    ),
]

TOOL_NAMES = {t.name for t in TOOL_SPECS}


def truncate(text: str, limit: int) -> str:
    """Keep the end of long output (pytest puts the summary last)."""
    if len(text) <= limit:
        return text
    cut = len(text) - limit
    return f"[... {cut} characters cut ...]\n" + text[-limit:]


class ToolExecutor:
    def __init__(self, sandbox: Sandbox, max_output_chars: int = 8000):
        self.sandbox = sandbox
        self.max_output_chars = max_output_chars

    def run(self, call: ToolCall) -> ToolResult:
        try:
            content = self._dispatch(call.name, call.args)
            return ToolResult(call.id, call.name, truncate(content, self.max_output_chars))
        except SandboxError as e:
            return ToolResult(call.id, call.name, f"Error: {e}", is_error=True)
        except Exception as e:  # infrastructure failure; still report, don't crash the run
            return ToolResult(call.id, call.name, f"Error: {type(e).__name__}: {e}", is_error=True)

    def _dispatch(self, name: str, args: dict[str, Any]) -> str:
        if name not in TOOL_NAMES:
            raise SandboxError(f"unknown tool {name!r}")
        if "_invalid_json" in args:
            raise SandboxError("tool arguments were not valid JSON")

        if name == "list_files":
            res = self.sandbox.exec(["find", ".", "-type", "f", "-not", "-path", "*/__pycache__/*"])
            files = sorted(line[2:] if line.startswith("./") else line for line in res.output.splitlines() if line)
            return "\n".join(files) if files else "(no files)"

        if name == "read_file":
            data = self.sandbox.read_bytes(_require_str(args, "path"))
            return data.decode("utf-8", errors="replace")

        if name == "write_file":
            path = _require_str(args, "path")
            content = args.get("content")
            if not isinstance(content, str):
                raise SandboxError("'content' must be a string")
            self.sandbox.write_bytes(path, content.encode("utf-8"))
            return f"Wrote {len(content)} characters to {path}"

        if name == "run_visible_tests":
            res = self.sandbox.exec(VISIBLE_TEST_CMD)
            head = f"exit code {res.exit_code}"
            if res.timed_out:
                head += " (timed out)"
            return f"{head}\n{res.output}"

        if name == "submit":
            return "Submitted."

        raise AssertionError(name)


def _require_str(args: dict[str, Any], key: str) -> str:
    v = args.get(key)
    if not isinstance(v, str):
        raise SandboxError(f"'{key}' must be a string")
    return v
