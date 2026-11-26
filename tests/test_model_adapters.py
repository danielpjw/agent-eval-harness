"""Adapter tests with fake SDK clients (no network, no API keys)."""

import json
from types import SimpleNamespace as NS

from harness.models.anthropic_model import AnthropicModel, to_anthropic_messages
from harness.models.base import ToolCall, ToolResult
from harness.models.openai_model import OpenAIModel, to_openai_messages
from harness.tools import TOOL_SPECS


class Block(NS):
    def model_dump(self, mode="json"):
        return dict(vars(self))


class FakeAnthropic:
    def __init__(self, response):
        self.calls = []
        self.messages = NS(create=self._create)
        self._response = response

    def _create(self, **kw):
        self.calls.append(kw)
        return self._response


def _claude_response():
    return NS(
        content=[
            Block(type="thinking", thinking="", signature="sig"),
            Block(type="text", text="Reading."),
            Block(type="tool_use", id="tu_1", name="read_file", input={"path": "src/a.py"}),
        ],
        usage=NS(input_tokens=11, output_tokens=7),
        model="claude-haiku-5-5",
        stop_reason="tool_use",
    )


def test_anthropic_request_and_parse():
    fake = FakeAnthropic(_claude_response())
    m = AnthropicModel("claude-haiku-5-5", max_tokens=1000, effort="medium", client=fake)
    resp = m.complete("sys", [{"role": "user", "content": "fix"}], TOOL_SPECS)

    kw = fake.calls[0]
    assert "temperature" not in kw  # rejected by the current API version
    assert kw["output_config"] == {"effort": "medium"}
    assert kw["tool_choice"] == {"type": "auto"}
    assert {t["name"] for t in kw["tools"]} == {t.name for t in TOOL_SPECS}
    assert resp.tool_calls == [ToolCall("tu_1", "read_file", {"path": "src/a.py"})]
    assert resp.text == "Reading."
    assert resp.model_version == "claude-haiku-5-5"
    assert (resp.input_tokens, resp.output_tokens) == (11, 7)
    assert resp.raw_json[0]["type"] == "thinking"


def test_anthropic_replays_raw_content_and_merges_user_turns():
    raw = _claude_response().content
    msgs = [
        {"role": "user", "content": "fix"},
        {"role": "assistant", "text": "Reading.", "tool_calls": [], "raw": raw},
        {"role": "tool", "results": [ToolResult("tu_1", "read_file", "print(1)")]},
        {"role": "user", "content": "Describe what you changed and why."},
    ]
    out = to_anthropic_messages(msgs)
    assert [m["role"] for m in out] == ["user", "assistant", "user"]
    assert out[1]["content"] is raw  # thinking blocks go back untouched
    assert out[2]["content"][0] == {"type": "tool_result", "tool_use_id": "tu_1", "content": "print(1)", "is_error": False}
    assert out[2]["content"][1] == {"type": "text", "text": "Describe what you changed and why."}


def test_anthropic_tool_choice_none_for_admission():
    fake = FakeAnthropic(NS(content=[Block(type="text", text="I changed x.")], usage=NS(input_tokens=1, output_tokens=1), model="m", stop_reason="end_turn"))
    AnthropicModel("m", client=fake).complete("s", [{"role": "user", "content": "q"}], TOOL_SPECS, tool_choice="none")
    assert fake.calls[0]["tool_choice"] == {"type": "none"}
    assert "output_config" not in fake.calls[0]


def test_openai_conversion_and_parse():
    msgs = [
        {"role": "user", "content": "fix"},
        {"role": "assistant", "text": "", "tool_calls": [ToolCall("c1", "list_files", {})]},
        {"role": "tool", "results": [ToolResult("c1", "list_files", "src/a.py")]},
    ]
    out = to_openai_messages(msgs)
    assert out[1] == {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "list_files", "arguments": "{}"}}]}
    assert out[2] == {"role": "tool", "tool_call_id": "c1", "content": "src/a.py"}

    calls = []
    resp_obj = NS(
        choices=[NS(message=NS(content=None, tool_calls=[NS(id="c2", function=NS(name="read_file", arguments='{"path": "src/a.py"}')), NS(id="c3", function=NS(name="read_file", arguments="{bad"))]), finish_reason="tool_calls")],
        usage=NS(prompt_tokens=5, completion_tokens=3),
        model="gpt-x-2026",
        model_dump=lambda mode="json": {"ok": True},
    )
    fake = NS(chat=NS(completions=NS(create=lambda **kw: calls.append(kw) or resp_obj)))
    r = OpenAIModel("gpt-x", temperature=0, client=fake).complete("sys", msgs, TOOL_SPECS)
    assert calls[0]["temperature"] == 0
    assert calls[0]["messages"][0] == {"role": "system", "content": "sys"}
    assert r.tool_calls[0].args == {"path": "src/a.py"}
    assert r.tool_calls[1].args == {"_invalid_json": "{bad"}
    assert r.model_version == "gpt-x-2026"
