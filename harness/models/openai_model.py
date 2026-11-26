"""OpenAI adapter (official `openai` SDK, Chat Completions API).

UNTESTED against the live API (no key in the dev environment). The request and
response shapes follow the Chat Completions function-calling format.
"""

from __future__ import annotations

import json
from typing import Any

from .base import Model, ModelResponse, ToolCall, ToolChoice, ToolSpec


class OpenAIModel(Model):
    adapter = "openai"

    def __init__(
        self,
        model: str,
        max_completion_tokens: int = 16000,
        temperature: float | None = None,
        client: Any = None,
    ):
        if model == "CHANGE_ME":
            raise ValueError("Set the OpenAI model name in config/models.yaml")
        self.model = model
        self.max_completion_tokens = max_completion_tokens
        self.temperature = temperature
        if client is None:
            import openai

            client = openai.OpenAI()  # reads OPENAI_API_KEY from the environment
        self._client = client

    def settings(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "max_completion_tokens": self.max_completion_tokens,
            "temperature": self.temperature,
        }

    def complete(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec],
        tool_choice: ToolChoice = "auto",
    ) -> ModelResponse:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_completion_tokens": self.max_completion_tokens,
            "messages": [{"role": "system", "content": system}, *to_openai_messages(messages)],
            "tools": [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
                }
                for t in tools
            ],
            "tool_choice": tool_choice,
        }
        if self.temperature is not None:
            kwargs["temperature"] = self.temperature

        resp = self._client.chat.completions.create(**kwargs)
        choice = resp.choices[0]
        msg = choice.message

        calls = []
        for tc in msg.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                # Keep the bad call so the loop can return an error result for it.
                args = {"_invalid_json": tc.function.arguments}
            calls.append(ToolCall(id=tc.id, name=tc.function.name, args=args))

        return ModelResponse(
            text=msg.content or "",
            tool_calls=calls,
            input_tokens=resp.usage.prompt_tokens if resp.usage else 0,
            output_tokens=resp.usage.completion_tokens if resp.usage else 0,
            model_version=resp.model,
            stop_reason=choice.finish_reason or "",
            raw_json=resp.model_dump(mode="json"),
        )


def to_openai_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        role = m["role"]
        if role == "user":
            out.append({"role": "user", "content": m["content"]})
        elif role == "assistant":
            entry: dict[str, Any] = {"role": "assistant", "content": m.get("text") or None}
            if m.get("tool_calls"):
                entry["tool_calls"] = [
                    {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": json.dumps(c.args)}}
                    for c in m["tool_calls"]
                ]
            out.append(entry)
        elif role == "tool":
            for r in m["results"]:
                out.append({"role": "tool", "tool_call_id": r.id, "content": r.content})
        else:
            raise ValueError(f"unknown role {role!r}")
    return out
