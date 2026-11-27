"""Engine tests. The Claude engine is tested against a scripted fake client
that mimics the Anthropic SDK response shape, so no network is needed."""

from types import SimpleNamespace

from intakebot.engine import ClaudeIntakeEngine, OfflineIntakeEngine
from intakebot.soap import render_soap_note


def text_block(text):
    return SimpleNamespace(type="text", text=text)


def tool_block(id_, name, input_):
    return SimpleNamespace(type="tool_use", id=id_, name=name, input=input_)


class FakeClient:
    """Returns pre-scripted responses and records every request."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.requests = []
        self.messages = self

    def create(self, **kwargs):
        self.requests.append(kwargs)
        content, stop = self._responses.pop(0)
        return SimpleNamespace(content=content, stop_reason=stop)


def test_claude_engine_tool_loop_updates_state():
    client = FakeClient(
        [
            (
                [
                    text_block("Sorry to hear that."),
                    tool_block("t1", "set_chief_complaint",
                               {"complaint": "headache for 3 days", "symptom_name": "headache"}),
                    tool_block("t2", "update_symptom",
                               {"symptom_name": "headache", "onset": "3 days ago, gradual"}),
                ],
                "tool_use",
            ),
            ([text_block("What makes it worse?")], "end_turn"),
        ]
    )
    engine = ClaudeIntakeEngine(client=client)
    result = engine.send("I've had a headache for 3 days, came on slowly")

    assert result.reply == "What makes it worse?"
    assert [c.name for c in result.tool_calls] == ["set_chief_complaint", "update_symptom"]
    assert engine.state.primary_symptom().onset == "3 days ago, gradual"

    # Second request must carry tool_results matched to tool_use ids.
    second = client.requests[1]
    tool_results = second["messages"][-1]["content"]
    assert {r["tool_use_id"] for r in tool_results} == {"t1", "t2"}
    # First API message must be a user turn (greeting is UI-only).
    assert second["messages"][0]["role"] == "user"
    # Live state is injected into the system prompt.
    assert '"chief_complaint": "headache for 3 days"' in second["system"]
    assert '"target": "provocation"' in second["system"]


def test_claude_engine_rule_based_red_flag_fires_even_if_model_misses_it():
    client = FakeClient([([text_block("Can you tell me more?")], "end_turn")])
    engine = ClaudeIntakeEngine(client=client)
    result = engine.send("crushing chest pain and sweating")
    assert result.new_red_flags
    assert result.urgent_message and "000" in result.urgent_message
    assert engine.state.red_flags[0].source == "rules"


def test_claude_engine_tool_error_is_fed_back_not_raised():
    client = FakeClient(
        [
            ([tool_block("t1", "update_symptom", {"symptom_name": "pain", "severity": 99})], "tool_use"),
            ([text_block("Could you give me a number from 0 to 10?")], "end_turn"),
        ]
    )
    engine = ClaudeIntakeEngine(client=client)
    result = engine.send("it's like a 99")
    assert result.tool_calls[0].is_error
    assert client.requests[1]["messages"][-1]["content"][0]["is_error"] is True


def test_offline_engine_full_interview_produces_complete_soap():
    e = OfflineIntakeEngine()
    script = [
        "I've got pain in my left shoulder",
        "Started a week ago lifting a box, suddenly",
        "Reaching overhead",
        "Rest and ibuprofen",
        "Sharp",
        "Front of the shoulder",
        "no",
        "seven",  # not a digit -> re-ask
        "7",
        "Comes and goes, a few minutes at a time",
        "Yes I felt a pull lifting the box",
        "No swelling but it's hard to lift my arm",
        "none",
        "ibuprofen when needed",
        "no",
        "Smoker, 10 a day, warehouse worker",
        "Dad has arthritis",
        "no",
    ]
    for msg in script:
        e.send(msg)

    s = e.state
    assert s.interview_complete
    sym = s.primary_symptom()
    assert sym.name == "shoulder pain"
    assert sym.severity == 7
    assert sym.missing_fields() == []
    assert s.progress() == 1.0

    note = render_soap_note(s)
    for heading in ("## S - Subjective", "## O - Objective", "## A - Assessment", "## P - Plan"):
        assert heading in note
    assert "Severity 7/10" in note
    assert "No known allergies" in note
    assert "Information gaps" not in note
    assert "Was there an injury, twist or fall" in note


def test_soap_lists_gaps_and_red_flags_for_partial_interview():
    e = OfflineIntakeEngine()
    e.send("chest pain when I walk and I get short of breath")
    note = render_soap_note(e.state)
    assert "RED FLAGS" in note
    assert "Information gaps to clarify" in note
    assert "Onset not reported" in note
