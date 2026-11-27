import pytest

from intakebot.branching import match_protocol, next_focus, scan_red_flags, urgent_message_for
from intakebot.state import OPQRST_FIELDS, IntakeState


def test_starts_with_chief_complaint():
    assert next_focus(IntakeState()).stage == "chief_complaint"


def test_walks_opqrst_in_order_then_protocol_then_history():
    s = IntakeState(chief_complaint="headache")
    s.upsert_symptom("headache")
    seen = []
    for slot in OPQRST_FIELDS:
        f = next_focus(s)
        seen.append(f.target)
        s.upsert_symptom("headache", **{slot: 5 if slot == "severity" else "x"})
    assert seen == list(OPQRST_FIELDS)

    f = next_focus(s)
    assert f.stage == "protocol" and f.target == "headache#0"
    s.upsert_symptom("headache", notes=["protocol:headache#0", "no"])
    assert next_focus(s).target == "headache#1"
    s.upsert_symptom("headache", notes=["protocol:headache#1", "no"])
    assert next_focus(s).stage == "history"


def test_skips_answered_slots():
    s = IntakeState(chief_complaint="cough")
    s.upsert_symptom("cough", onset="3 days", provocation="lying down", palliation="honey")
    assert next_focus(s).target == "quality"


def test_unknown_complaint_has_no_protocol_and_goes_to_history():
    s = IntakeState(chief_complaint="itchy rash")
    s.upsert_symptom("rash", **{f: (3 if f == "severity" else "x") for f in OPQRST_FIELDS})
    assert match_protocol("rash") is None
    assert next_focus(s).stage == "history"


def test_wrap_up_and_done():
    s = IntakeState(chief_complaint="rash")
    s.upsert_symptom("rash", **{f: (3 if f == "severity" else "x") for f in OPQRST_FIELDS})
    s.denied_history = [
        "past_medical_history", "medications", "allergies", "social_history", "family_history"
    ]
    assert next_focus(s).stage == "wrap_up"
    s.interview_complete = True
    assert next_focus(s).stage == "done"


@pytest.mark.parametrize(
    "text",
    [
        "I have chest pain and I'm really short of breath",
        "my face is drooping and I have slurred speech",
        "it's the worst headache of my life",
        "I've lost control of my bladder since the back pain started",
        "sometimes I want to end my life",
    ],
)
def test_red_flag_rules_fire(text):
    assert scan_red_flags(text)


@pytest.mark.parametrize("text", ["sore knee after running", "mild cough for 2 days"])
def test_red_flag_rules_do_not_fire_on_routine_text(text):
    assert scan_red_flags(text) == []


def test_crisis_line_added_for_self_harm():
    flags = scan_red_flags("I keep thinking about self-harm")
    assert "13 11 14" in urgent_message_for(flags)


def test_identical_follow_up_answers_are_both_kept():
    from intakebot.engine import OfflineIntakeEngine
    from intakebot.soap import render_soap_note

    e = OfflineIntakeEngine()
    for msg in ["headache", "today", "light", "dark room", "throbbing", "forehead", "no", "5",
                "constant", "no", "no"]:
        e.send(msg)
    note = render_soap_note(e.state)
    assert note.count("- _No._") == 2
