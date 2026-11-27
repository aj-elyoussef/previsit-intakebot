"""Conversation engines.

``ClaudeIntakeEngine``  - the real thing: Anthropic Messages API with tool use.
``OfflineIntakeEngine`` - deterministic, no API key needed. Drives the same
                          branching planner and the same tool handlers, so
                          reviewers can try the app (and CI can test it)
                          without credentials.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from intakebot.branching import match_protocol, next_focus, scan_red_flags, urgent_message_for
from intakebot.prompts import GREETING, build_system_prompt
from intakebot.state import IntakeState
from intakebot.tools import TOOLS, execute_tool

DEFAULT_MODEL = os.getenv("INTAKEBOT_MODEL", "claude-sonnet-5-5")
MAX_TOOL_ROUNDS = 8


@dataclass
class ToolCall:
    name: str
    input: dict[str, Any]
    result: str
    is_error: bool


@dataclass
class TurnResult:
    reply: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    new_red_flags: list[str] = field(default_factory=list)
    urgent_message: str | None = None


class IntakeEngine(Protocol):
    state: IntakeState

    def greeting(self) -> str: ...

    def send(self, user_message: str) -> TurnResult: ...


def _apply_rule_flags(state: IntakeState, text: str) -> list[str]:
    """Run the deterministic safety net and record any new flags."""
    added = []
    for label in scan_red_flags(text):
        if state.add_red_flag(label, source="rules"):
            added.append(label)
    return added


# ---------------------------------------------------------------------------
# Claude engine
# ---------------------------------------------------------------------------


def _block_to_dict(block: Any) -> dict[str, Any]:
    if block.type == "text":
        return {"type": "text", "text": block.text}
    if block.type == "tool_use":
        return {"type": "tool_use", "id": block.id, "name": block.name, "input": block.input}
    # Fall back to SDK serialisation for any other block types.
    return block.model_dump() if hasattr(block, "model_dump") else dict(block)


class ClaudeIntakeEngine:
    """Stateful intake interview powered by Claude tool use."""

    def __init__(
        self,
        client: Any | None = None,
        model: str = DEFAULT_MODEL,
        state: IntakeState | None = None,
        max_tokens: int = 1024,
    ) -> None:
        if client is None:
            import anthropic  # imported lazily so offline mode needs no SDK

            client = anthropic.Anthropic()
        self.client = client
        self.model = model
        self.max_tokens = max_tokens
        self.state = state or IntakeState()
        self.messages: list[dict[str, Any]] = [{"role": "assistant", "content": GREETING}]

    def greeting(self) -> str:
        return GREETING

    def _api_messages(self) -> list[dict[str, Any]]:
        # The Messages API must start with a user turn; the greeting is UI-only.
        msgs = list(self.messages)
        while msgs and msgs[0]["role"] == "assistant":
            msgs.pop(0)
        return msgs

    def send(self, user_message: str) -> TurnResult:
        self.state.turn_count += 1
        new_flags = _apply_rule_flags(self.state, user_message)
        self.messages.append({"role": "user", "content": user_message})

        calls: list[ToolCall] = []
        reply_parts: list[str] = []

        for _ in range(MAX_TOOL_ROUNDS):
            response = self.client.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                system=build_system_prompt(self.state),
                tools=TOOLS,
                messages=self._api_messages(),
            )
            content = [_block_to_dict(b) for b in response.content]
            self.messages.append({"role": "assistant", "content": content})
            reply_parts = [b["text"] for b in content if b["type"] == "text" and b["text"].strip()]

            if response.stop_reason != "tool_use":
                break

            results = []
            flags_before = len(self.state.red_flags)
            for block in content:
                if block["type"] != "tool_use":
                    continue
                result, is_error = execute_tool(self.state, block["name"], block["input"])
                calls.append(ToolCall(block["name"], block["input"], result, is_error))
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block["id"],
                        "content": result,
                        "is_error": is_error,
                    }
                )
            new_flags += [f.description for f in self.state.red_flags[flags_before:]]
            self.messages.append({"role": "user", "content": results})
        else:
            reply_parts.append(
                "Thanks - I've noted that. " + next_focus(self.state).suggested_question
            )

        reply = "\n\n".join(reply_parts).strip() or next_focus(self.state).suggested_question
        urgent = urgent_message_for(new_flags) if new_flags else None
        return TurnResult(reply=reply, tool_calls=calls, new_red_flags=new_flags, urgent_message=urgent)


# ---------------------------------------------------------------------------
# Offline engine (no API key)
# ---------------------------------------------------------------------------

_NEGATIVE = re.compile(r"^\s*(no|nope|none|nothing|nil|n/?a|not really|no thanks?)\b", re.I)


def _derive_symptom_name(text: str) -> str:
    proto = match_protocol(text)
    if proto:
        if proto.key == "joint_pain":
            lowered = text.lower()
            joint = next(t for t in proto.triggers if t in lowered)
            return f"{joint} pain"
        return proto.key.replace("_", " ")
    words = re.findall(r"[a-zA-Z']+", text.lower())
    stop = {"i", "have", "a", "an", "my", "the", "been", "having", "got", "some", "im", "i'm", "with"}
    keep = [w for w in words if w not in stop]
    return " ".join(keep[:3]) or "presenting complaint"


def _parse_severity(text: str) -> int | None:
    m = re.search(r"\b(10|[0-9])\b", text)
    return int(m.group(1)) if m else None


def _split_items(text: str) -> list[str]:
    parts = re.split(r",|;|\band\b|\n", text)
    return [p.strip(" .") for p in parts if p.strip(" .")]


class OfflineIntakeEngine:
    """Rule-driven interviewer: same state, planner and tools, no LLM."""

    def __init__(self, state: IntakeState | None = None) -> None:
        self.state = state or IntakeState()

    def greeting(self) -> str:
        return GREETING

    def _call(self, calls: list[ToolCall], name: str, args: dict[str, Any]) -> None:
        result, is_error = execute_tool(self.state, name, args)
        calls.append(ToolCall(name, args, result, is_error))

    def send(self, user_message: str) -> TurnResult:
        self.state.turn_count += 1
        new_flags = _apply_rule_flags(self.state, user_message)
        calls: list[ToolCall] = []
        text = user_message.strip()
        focus = next_focus(self.state)
        negative = bool(_NEGATIVE.match(text))

        if focus.stage == "chief_complaint":
            self._call(
                calls,
                "set_chief_complaint",
                {"complaint": text, "symptom_name": _derive_symptom_name(text)},
            )
        elif focus.stage == "opqrst":
            name = self.state.primary_symptom().name  # type: ignore[union-attr]
            if focus.target == "severity":
                value: Any = _parse_severity(text)
                if value is None:
                    return TurnResult(
                        reply="Sorry, could you give me a number from 0 to 10?",
                        new_red_flags=new_flags,
                        urgent_message=urgent_message_for(new_flags) if new_flags else None,
                    )
            elif focus.target == "radiation" and negative:
                value = "none - does not spread"
            elif focus.target in ("provocation", "palliation") and negative:
                value = "nothing identified"
            else:
                value = text
            self._call(calls, "update_symptom", {"symptom_name": name, focus.target: value})
        elif focus.stage == "protocol":
            self._call(calls, "record_follow_up", {"tag": focus.target, "answer": text})
        elif focus.stage == "history":
            if negative:
                args = {"category": focus.target, "items": [], "none_reported": True}
            else:
                args = {"category": focus.target, "items": _split_items(text)}
            self._call(calls, "record_history", args)
        elif focus.stage == "wrap_up":
            if not negative:
                self._call(calls, "record_patient_question", {"question": text})
            self._call(calls, "complete_interview", {})

        nxt = next_focus(self.state)
        if nxt.stage == "done":
            reply = (
                "Thank you - that's everything I need. I've prepared a summary for "
                "your doctor, who will go through it with you at your appointment."
            )
        else:
            reply = f"Thanks. {nxt.suggested_question}"

        urgent = urgent_message_for(new_flags) if new_flags else None
        if urgent:
            reply = f"**{urgent}**\n\n{reply}"
        return TurnResult(reply=reply, tool_calls=calls, new_red_flags=new_flags, urgent_message=urgent)


def make_engine(prefer_claude: bool = True, **kwargs: Any) -> IntakeEngine:
    """Return a Claude engine when a key is available, else the offline engine."""
    if prefer_claude and os.getenv("ANTHROPIC_API_KEY"):
        return ClaudeIntakeEngine(**kwargs)
    return OfflineIntakeEngine(state=kwargs.get("state"))


def state_json(engine: IntakeEngine) -> str:
    return json.dumps(engine.state.model_dump(), indent=2)
