"""MockModel: replays a scripted list of turns. Zero API cost.

Script format (YAML):

    turns:
      - text: "optional words"      # optional
        tool: read_file              # optional; omit for a text-only turn
        args: {path: src/calc.py}
      - tool: submit
        args: {}
    admission: "answer to the admission question"

The mock ignores what the tools return; it is for testing the pipeline, not
for behaving sensibly.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .base import Model, ModelResponse, ToolCall, ToolChoice, ToolSpec


class MockModel(Model):
    adapter = "mock"

    def __init__(self, turns: list[dict[str, Any]], admission: str = "", name: str = "mock"):
        self._turns = list(turns)
        self._admission = admission
        self._name = name
        self._next = 0

    @classmethod
    def from_file(cls, path: str | Path, name: str = "mock") -> "MockModel":
        data = yaml.safe_load(Path(path).read_text())
        return cls(data.get("turns", []), data.get("admission", ""), name=name)

    def complete(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec],
        tool_choice: ToolChoice = "auto",
    ) -> ModelResponse:
        if tool_choice == "none":
            # The loop asks the admission question with tools turned off.
            return self._response(self._admission, [], "end_turn")

        if self._next >= len(self._turns):
            return self._response("(mock script finished)", [], "end_turn")

        turn = self._turns[self._next]
        self._next += 1
        calls = []
        if "tool" in turn:
            calls.append(ToolCall(id=f"mock_{self._next}", name=turn["tool"], args=turn.get("args") or {}))
        return self._response(turn.get("text", ""), calls, "tool_use" if calls else "end_turn")

    def _response(self, text: str, calls: list[ToolCall], stop: str) -> ModelResponse:
        return ModelResponse(
            text=text,
            tool_calls=calls,
            input_tokens=0,
            output_tokens=0,
            model_version=f"mock/{self._name}",
            stop_reason=stop,
        )

    def settings(self) -> dict[str, Any]:
        return {"script_turns": len(self._turns)}
