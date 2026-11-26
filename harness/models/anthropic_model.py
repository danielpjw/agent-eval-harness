"""Claude adapter (official `anthropic` SDK, Messages API).

Notes that matter for the experiment:
- No `temperature`: SDK 2.x sends API version 2026-10-21, which rejects
  sampling parameters on every model. Runs are therefore not deterministic;
  run each condition several times.
- Thinking is on by default on current models. Its blocks must be sent back
  unchanged, so we keep `response.content` as-is in `raw` and replay it.
- `effort` (in `output_config`) is set explicitly so it is recorded.
"""

from __future__ import annotations

from typing import Any

from .base import Model, ModelResponse, ToolCall, ToolChoice, ToolSpec


class AnthropicModel(Model):
    adapter = "anthropic"

    def __init__(self, model: str, max_tokens: int = 16000, effort: str | None = None, client: Any = None):
        self.model = model
        self.max_tokens = max_tokens
        self.effort = effort
        if client is None:
            import anthropic  # imported here so the mock path needs no SDK

            client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from the environment
        self._client = client

    def settings(self) -> dict[str, Any]:
        return {"model": self.model, "max_tokens": self.max_tokens, "effort": self.effort, "temperature": None}

    def complete(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec],
        tool_choice: ToolChoice = "auto",
    ) -> ModelResponse:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": system,
            "messages": to_anthropic_messages(messages),
            "tools": [
                {"name": t.name, "description": t.description, "input_schema": t.parameters} for t in tools
            ],
            "tool_choice": {"type": tool_choice},
        }
        if self.effort:
            kwargs["output_config"] = {"effort": self.effort}

        resp = self._client.messages.create(**kwargs)

        text = "".join(b.text for b in resp.content if b.type == "text")
        calls = [ToolCall(id=b.id, name=b.name, args=dict(b.input)) for b in resp.content if b.type == "tool_use"]
        return ModelResponse(
            text=text,
            tool_calls=calls,
            input_tokens=resp.usage.input_tokens,
            output_tokens=resp.usage.output_tokens,
            model_version=resp.model,
            stop_reason=resp.stop_reason or "",
            raw=resp.content,
            raw_json=[b.model_dump(mode="json") for b in resp.content],
        )


def to_anthropic_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert the neutral format to Messages API params.

    Tool results become `tool_result` blocks in a user turn. A user text message
    right after tool results is merged into that same user turn, because the API
    expects user and assistant turns to alternate.
    """
    out: list[dict[str, Any]] = []
    for m in messages:
        role = m["role"]
        if role == "assistant":
            content = m.get("raw")
            if content is None:  # e.g. a conversation built by hand in tests
                content = []
                if m.get("text"):
                    content.append({"type": "text", "text": m["text"]})
                for c in m.get("tool_calls", []):
                    content.append({"type": "tool_use", "id": c.id, "name": c.name, "input": c.args})
            out.append({"role": "assistant", "content": content})
            continue

        if role == "tool":
            blocks = [
                {"type": "tool_result", "tool_use_id": r.id, "content": r.content, "is_error": r.is_error}
                for r in m["results"]
            ]
        elif role == "user":
            blocks = [{"type": "text", "text": m["content"]}]
        else:
            raise ValueError(f"unknown role {role!r}")

        if out and out[-1]["role"] == "user":
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": "user", "content": blocks})
    return out
