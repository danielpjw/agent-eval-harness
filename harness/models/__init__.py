"""Model registry: build a Model from its entry in config/models.yaml."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .base import Model, ModelResponse, ToolCall, ToolResult, ToolSpec
from .mock import MockModel

__all__ = ["Model", "ModelResponse", "ToolCall", "ToolResult", "ToolSpec", "MockModel", "build_model"]


def build_model(key: str, entry: dict[str, Any], repo_root: Path) -> Model:
    adapter = entry.get("adapter")
    if adapter == "mock":
        return MockModel.from_file(repo_root / entry["script"], name=key)
    if adapter == "anthropic":
        from .anthropic_model import AnthropicModel

        return AnthropicModel(entry["model"], max_tokens=entry.get("max_tokens", 16000), effort=entry.get("effort"))
    if adapter == "openai":
        from .openai_model import OpenAIModel

        return OpenAIModel(
            entry["model"],
            max_completion_tokens=entry.get("max_completion_tokens", 16000),
            temperature=entry.get("temperature"),
        )
    raise ValueError(f"model {key!r}: unknown adapter {adapter!r}")
