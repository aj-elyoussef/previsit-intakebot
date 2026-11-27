import json

import pytest

from intakebot.state import IntakeState
from intakebot.tools import TOOLS, execute_tool


def run(state, name, **kwargs):
    result, is_error = execute_tool(state, name, kwargs)
    return json.loads(result), is_error


def test_tool_schemas_are_well_formed():
    names = {t["name"] for t in TOOLS}
    assert {"set_chief_complaint", "update_symptom", "record_history", "flag_red_flag"} <= names
    for tool in TOOLS:
        assert tool["input_schema"]["type"] == "object"
        assert tool["description"]


def test_chief_complaint_sets_primary_symptom():
    s = IntakeState()
    res, err = run(s, "set_chief_complaint", complaint="Bad headache", symptom_name="Headache")
    assert not err
    assert s.chief_complaint == "Bad headache"
    assert s.primary_symptom().name == "headache"
    assert res["next_focus"]["target"] == "onset"


def test_update_symptom_merges_partial_fields():
    s = IntakeState()
    run(s, "set_chief_complaint", complaint="knee pain", symptom_name="knee pain")
    run(s, "update_symptom", symptom_name="knee pain", onset="2 weeks ago", severity=6)
    res, _ = run(s, "update_symptom", symptom_name="knee pain", quality="dull",
                 associated_symptoms=["swelling"])
    sym = s.get_symptom("knee pain")
    assert (sym.onset, sym.severity, sym.quality) == ("2 weeks ago", 6, "dull")
    assert sym.associated_symptoms == ["swelling"]
    assert res["next_focus"]["target"] == "provocation"


def test_invalid_severity_is_returned_as_tool_error():
    s = IntakeState()
    run(s, "set_chief_complaint", complaint="pain", symptom_name="pain")
    res, err = run(s, "update_symptom", symptom_name="pain", severity=14)
    assert err and "error" in res
    assert s.get_symptom("pain").severity is None


def test_unknown_tool_and_bad_category():
    s = IntakeState()
    assert execute_tool(s, "nope", {})[1] is True
    res, err = run(s, "record_history", category="star_sign", items=["leo"])
    assert err


def test_history_none_reported_and_dedupe():
    s = IntakeState()
    run(s, "record_history", category="allergies", items=[], none_reported=True)
    run(s, "record_history", category="medications", items=["Metformin", "metformin"])
    assert s.history_done("allergies")
    assert s.medications == ["Metformin"]


def test_red_flag_deduplicated():
    s = IntakeState()
    run(s, "flag_red_flag", description="Chest pain with sweating")
    res, _ = run(s, "flag_red_flag", description="chest pain with sweating")
    assert len(s.red_flags) == 1
    assert res["message"] == "red flag already recorded"


def test_state_round_trips_through_json():
    s = IntakeState()
    run(s, "set_chief_complaint", complaint="cough", symptom_name="cough")
    run(s, "update_demographics", age=42, sex="female")
    restored = IntakeState.model_validate_json(s.model_dump_json())
    assert restored == s


@pytest.mark.parametrize("age", [-1, 200])
def test_demographics_validation(age):
    s = IntakeState()
    _, err = run(s, "update_demographics", age=age)
    assert err
