"""Provider-neutral model interface.

The agent loop only speaks this format. Each adapter translates it to and from
one provider's API, so adding a provider means writing one adapter class.

Conversation format (a list of dicts, oldest first):

    {"role": "user", "content": "<text>"}
    {"role": "assistant", "text": "<text>", "tool_calls": [ToolCall...], "raw": <provider-native content>}
    {"role": "tool", "results": [ToolResult...]}

`raw` holds the provider's own response content so the adapter can send it
back unchanged on the next request (Claude requires its thinking blocks to be
returned exactly as received). Other adapters ignore it.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema for the arguments


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    id: str
    name: str
    content: str
    is_error: bool = False


@dataclass
class ModelResponse:
    text: str
    tool_calls: list[ToolCall]
    input_tokens: int
    output_tokens: int
    model_version: str  # the exact model name the provider says served this call
    stop_reason: str  # provider's own stop reason, e.g. "tool_use", "end_turn", "refusal"
    raw: Any = None  # provider-native content, for replay only
    raw_json: Any = None  # JSON-safe copy of the raw response, for the trajectory
    extra: dict[str, Any] = field(default_factory=dict)


ToolChoice = Literal["auto", "none"]


class Model(ABC):
    """One configured model. Stateless: the full conversation is passed each call."""

    #: Short adapter name recorded in run.json ("mock", "anthropic", "openai").
    adapter: str = "base"

    @abstractmethod
    def complete(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec],
        tool_choice: ToolChoice = "auto",
    ) -> ModelResponse:
        """Send the conversation and return the model's next turn."""

    @abstractmethod
    def settings(self) -> dict[str, Any]:
        """The exact request settings, recorded in run.json for reproducibility."""
