"""Tool definitions (Anthropic tool-use schema) and their handlers.

Every tool mutates the shared :class:`IntakeState` and returns a compact
JSON result that includes the *next focus* from the branching planner.
That feedback loop is what lets the model branch dynamically: after each
write it is told exactly which OPQRST slot or history item is still open.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from pydantic import ValidationError

from intakebot.branching import next_focus
from intakebot.state import OPQRST_FIELDS, HistoryCategory, IntakeState

_STR = {"type": "string"}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "set_chief_complaint",
        "description": (
            "Record the patient's main reason for the visit, in their own words, "
            "and register it as the primary symptom. Call once, early."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "complaint": {**_STR, "description": "Chief complaint in the patient's words."},
                "symptom_name": {
                    **_STR,
                    "description": "Short lowercase label, e.g. 'headache', 'knee pain'.",
                },
            },
            "required": ["complaint", "symptom_name"],
        },
    },
    {
        "name": "update_symptom",
        "description": (
            "Create or update a symptom using OPQRST fields. Only include fields the "
            "patient actually reported in this turn. Use the same symptom_name to "
            "update an existing symptom. Severity is an integer 0-10."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "symptom_name": _STR,
                "onset": {**_STR, "description": "When/how it started."},
                "provocation": {**_STR, "description": "What makes it worse."},
                "palliation": {**_STR, "description": "What makes it better."},
                "quality": {**_STR, "description": "Character, e.g. sharp, dull, burning."},
                "region": {**_STR, "description": "Location on the body."},
                "radiation": {
                    **_STR,
                    "description": "Where it spreads, or 'none' if it does not spread.",
                },
                "severity": {"type": "integer", "minimum": 0, "maximum": 10},
                "timing": {**_STR, "description": "Constant/intermittent, duration, pattern."},
                "associated_symptoms": {"type": "array", "items": _STR},
            },
            "required": ["symptom_name"],
        },
    },
    {
        "name": "record_follow_up",
        "description": (
            "Record the answer to a complaint-specific follow-up question. Use the "
            "`target` tag given in next_focus (e.g. 'chest_pain#0')."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "tag": _STR,
                "answer": {**_STR, "description": "Concise summary of the patient's answer."},
            },
            "required": ["tag", "answer"],
        },
    },
    {
        "name": "record_history",
        "description": (
            "Record items for one history category. If the patient says they have "
            "none, set none_reported=true with an empty items list."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "category": {"type": "string", "enum": [c.value for c in HistoryCategory]},
                "items": {"type": "array", "items": _STR},
                "none_reported": {"type": "boolean", "default": False},
            },
            "required": ["category", "items"],
        },
    },
    {
        "name": "update_demographics",
        "description": "Record age, sex and/or the name the patient prefers to be called.",
        "input_schema": {
            "type": "object",
            "properties": {
                "age": {"type": "integer", "minimum": 0, "maximum": 120},
                "sex": _STR,
                "preferred_name": _STR,
            },
        },
    },
    {
        "name": "flag_red_flag",
        "description": (
            "Raise a clinical red flag that may need urgent care (e.g. chest pain with "
            "breathlessness, stroke signs, thoughts of self-harm). After calling this, "
            "advise the patient to seek urgent care."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"description": _STR},
            "required": ["description"],
        },
    },
    {
        "name": "record_patient_question",
        "description": "Store a question the patient wants to ask their doctor.",
        "input_schema": {
            "type": "object",
            "properties": {"question": _STR},
            "required": ["question"],
        },
    },
    {
        "name": "complete_interview",
        "description": (
            "Mark the interview complete. Only call once the chief complaint, OPQRST "
            "for the main symptom and history categories are covered, and the patient "
            "has nothing else to add."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
]


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------


def _set_chief_complaint(state: IntakeState, complaint: str, symptom_name: str) -> str:
    state.chief_complaint = complaint.strip()
    # Make sure the primary symptom sits at index 0.
    existing = state.get_symptom(symptom_name)
    if existing is None:
        state.upsert_symptom(symptom_name)
        sym = state.symptoms.pop()
        state.symptoms.insert(0, sym)
    else:
        state.symptoms.remove(existing)
        state.symptoms.insert(0, existing)
    return f"chief complaint set; primary symptom '{state.symptoms[0].name}'"


def _update_symptom(state: IntakeState, symptom_name: str, **fields: Any) -> str:
    allowed = set(OPQRST_FIELDS) | {"associated_symptoms"}
    clean = {k: v for k, v in fields.items() if k in allowed}
    sym = state.upsert_symptom(symptom_name, **clean)
    return f"'{sym.name}' updated; missing: {sym.missing_fields() or 'none'}"


def _record_follow_up(state: IntakeState, tag: str, answer: str) -> str:
    primary = state.primary_symptom()
    if primary is None:
        raise ValueError("no primary symptom yet - call set_chief_complaint first")
    state.upsert_symptom(primary.name, notes=[f"protocol:{tag}", answer.strip()])
    return f"follow-up {tag} recorded"


def _record_history(
    state: IntakeState, category: str, items: list[str], none_reported: bool = False
) -> str:
    state.add_history(category, items, none_reported=none_reported)
    return f"{category} recorded"


def _update_demographics(state: IntakeState, **fields: Any) -> str:
    data = state.demographics.model_dump()
    data.update({k: v for k, v in fields.items() if v not in (None, "")})
    state.demographics = type(state.demographics).model_validate(data)
    return "demographics updated"


def _flag_red_flag(state: IntakeState, description: str) -> str:
    added = state.add_red_flag(description, source="model")
    return "red flag raised" if added else "red flag already recorded"


def _record_patient_question(state: IntakeState, question: str) -> str:
    state.patient_questions.append(question.strip())
    return "question saved for clinician"


def _complete_interview(state: IntakeState) -> str:
    state.interview_complete = True
    return "interview marked complete"


HANDLERS: dict[str, Callable[..., str]] = {
    "set_chief_complaint": _set_chief_complaint,
    "update_symptom": _update_symptom,
    "record_follow_up": _record_follow_up,
    "record_history": _record_history,
    "update_demographics": _update_demographics,
    "flag_red_flag": _flag_red_flag,
    "record_patient_question": _record_patient_question,
    "complete_interview": _complete_interview,
}


def execute_tool(state: IntakeState, name: str, tool_input: dict[str, Any]) -> tuple[str, bool]:
    """Run a tool against the state.

    Returns ``(json_result, is_error)``. Errors are returned to the model as
    tool results rather than raised, so it can correct itself.
    """
    handler = HANDLERS.get(name)
    if handler is None:
        return json.dumps({"error": f"unknown tool '{name}'"}), True
    try:
        message = handler(state, **(tool_input or {}))
    except (ValidationError, ValueError, TypeError) as exc:
        return json.dumps({"error": str(exc)[:500]}), True
    result = {"ok": True, "message": message, "next_focus": next_focus(state).as_dict()}
    return json.dumps(result), False
