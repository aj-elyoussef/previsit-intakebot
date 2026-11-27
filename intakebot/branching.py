"""Dynamic branching logic.

Two deterministic layers sit underneath the LLM:

1. ``next_focus`` decides *what the interview still needs*: missing OPQRST
   slots for the primary symptom, then complaint-specific follow-ups, then
   the standard history categories. The result is injected into every
   model turn and returned in every tool result, so the conversation
   branches on real, typed state instead of on the model's recall.

2. ``scan_red_flags`` is a rules-based safety net that runs on every
   patient message, independently of the model. If it matches, the UI
   shows an urgent-care banner even if the model misses it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from intakebot.state import HISTORY_LABELS, OPQRST_LABELS, IntakeState

# ---------------------------------------------------------------------------
# Complaint-specific protocols
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Protocol:
    key: str
    triggers: tuple[str, ...]
    follow_ups: tuple[str, ...]
    associated_to_screen: tuple[str, ...] = field(default_factory=tuple)


PROTOCOLS: tuple[Protocol, ...] = (
    Protocol(
        key="chest_pain",
        triggers=("chest pain", "chest tightness", "chest pressure", "chest"),
        follow_ups=(
            "Does the discomfort come on with exertion (stairs, walking) and ease with rest?",
            "Have you noticed sweating, nausea or light-headedness with it?",
        ),
        associated_to_screen=("shortness of breath", "sweating", "nausea", "palpitations"),
    ),
    Protocol(
        key="headache",
        triggers=("headache", "migraine", "head pain"),
        follow_ups=(
            "Any changes in your vision, or sensitivity to light or sound?",
            "Any neck stiffness, fever, or was this the worst headache of your life?",
        ),
        associated_to_screen=("nausea", "vision changes", "neck stiffness", "fever"),
    ),
    Protocol(
        key="abdominal_pain",
        triggers=("abdominal", "stomach", "belly", "tummy", "abdomen"),
        follow_ups=(
            "Any changes in your bowel motions, or blood in your stool?",
            "Any nausea, vomiting, or relationship to eating?",
        ),
        associated_to_screen=("nausea", "vomiting", "diarrhoea", "constipation", "fever"),
    ),
    Protocol(
        key="back_pain",
        triggers=("back pain", "lower back", "back"),
        follow_ups=(
            "Any numbness or tingling in the legs, or weakness?",
            "Any new problems controlling your bladder or bowel?",
        ),
        associated_to_screen=("leg numbness", "leg weakness"),
    ),
    Protocol(
        key="cough",
        triggers=("cough", "coughing"),
        follow_ups=(
            "Are you bringing anything up? If so, what colour is it?",
            "Any fever, night sweats, or shortness of breath?",
        ),
        associated_to_screen=("fever", "shortness of breath", "sputum"),
    ),
    Protocol(
        key="joint_pain",
        triggers=("knee", "shoulder", "ankle", "hip", "wrist", "elbow", "joint"),
        follow_ups=(
            "Was there an injury, twist or fall when it started?",
            "Any swelling, locking, giving way or reduced movement?",
        ),
        associated_to_screen=("swelling", "stiffness"),
    ),
)


def match_protocol(text: str | None) -> Protocol | None:
    if not text:
        return None
    lowered = text.lower()
    for proto in PROTOCOLS:
        if any(t in lowered for t in proto.triggers):
            return proto
    return None


# ---------------------------------------------------------------------------
# Next-question planner
# ---------------------------------------------------------------------------

OPQRST_QUESTIONS: dict[str, str] = {
    "onset": "When did it start, and did it come on suddenly or gradually?",
    "provocation": "Is there anything that makes it worse?",
    "palliation": "Is there anything that makes it better - rest, position, medication?",
    "quality": "How would you describe it - sharp, dull, burning, throbbing, pressure?",
    "region": "Where exactly do you feel it?",
    "radiation": "Does it spread or move anywhere else?",
    "severity": "On a scale of 0 to 10, with 10 the worst imaginable, how bad is it right now?",
    "timing": "Is it constant, or does it come and go? How long does each episode last?",
}

HISTORY_QUESTIONS: dict[str, str] = {
    "past_medical_history": "Do you have any ongoing medical conditions or past surgeries?",
    "medications": "Are you taking any medications, supplements or herbal remedies?",
    "allergies": "Do you have any allergies to medications, foods or anything else?",
    "social_history": "Do you smoke, drink alcohol, and what kind of work do you do?",
    "family_history": "Do any medical conditions run in your family?",
}


@dataclass
class Focus:
    """What the interview should cover next."""

    stage: str  # chief_complaint | opqrst | protocol | history | wrap_up | done
    target: str | None
    label: str
    suggested_question: str

    def as_dict(self) -> dict:
        return {
            "stage": self.stage,
            "target": self.target,
            "label": self.label,
            "suggested_question": self.suggested_question,
        }


def _asked_protocol_questions(state: IntakeState) -> set[str]:
    primary = state.primary_symptom()
    if not primary:
        return set()
    return {n.removeprefix("protocol:") for n in primary.notes if n.startswith("protocol:")}


def next_focus(state: IntakeState) -> Focus:
    if state.interview_complete:
        return Focus("done", None, "Interview complete", "")

    if not state.chief_complaint:
        return Focus(
            "chief_complaint",
            None,
            "Chief complaint",
            "What is the main reason for your visit today?",
        )

    primary = state.primary_symptom()
    if primary is None:
        return Focus(
            "opqrst",
            "onset",
            OPQRST_LABELS["onset"],
            OPQRST_QUESTIONS["onset"],
        )

    missing = primary.missing_fields()
    if missing:
        slot = missing[0]
        return Focus("opqrst", slot, OPQRST_LABELS[slot], OPQRST_QUESTIONS[slot])

    proto = match_protocol(primary.name) or match_protocol(state.chief_complaint)
    if proto:
        asked = _asked_protocol_questions(state)
        for i, q in enumerate(proto.follow_ups):
            tag = f"{proto.key}#{i}"
            if tag not in asked:
                return Focus("protocol", tag, f"Targeted follow-up ({proto.key})", q)

    for cat in state.missing_history():
        return Focus("history", cat, HISTORY_LABELS[cat], HISTORY_QUESTIONS[cat])

    return Focus(
        "wrap_up",
        None,
        "Wrap-up",
        "Is there anything else you'd like your doctor to know, or any questions for them?",
    )


def interview_gaps(state: IntakeState) -> list[str]:
    """Human-readable list of what is still missing (for the SOAP note)."""
    gaps: list[str] = []
    if not state.chief_complaint:
        gaps.append("Chief complaint not captured")
    for sym in state.symptoms:
        for slot in sym.missing_fields():
            gaps.append(f"{sym.name}: {OPQRST_LABELS[slot]} not reported")
    for cat in state.missing_history():
        gaps.append(f"{HISTORY_LABELS[cat]} not obtained")
    return gaps


# ---------------------------------------------------------------------------
# Rules-based red-flag scanner (independent of the LLM)
# ---------------------------------------------------------------------------

RED_FLAG_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "Chest pain with breathlessness, sweating or radiation to arm/jaw",
        re.compile(
            r"chest.{0,60}(short(ness)? of breath|can'?t breathe|sweat|left arm|jaw)"
            r"|(short(ness)? of breath|sweat|left arm|jaw).{0,60}chest",
            re.I | re.S,
        ),
    ),
    (
        "Possible stroke signs (facial droop, slurred speech, one-sided weakness)",
        re.compile(
            r"face (is )?droop|facial droop|slurred speech|can'?t (speak|talk) properly"
            r"|(one|left|right)[- ]sided? (weakness|numbness)",
            re.I,
        ),
    ),
    (
        "Sudden severe ('worst ever') headache",
        re.compile(r"worst headache|thunderclap|sudden(ly)? severe headache", re.I),
    ),
    (
        "Severe difficulty breathing",
        re.compile(r"can'?t breathe|struggling to breathe|gasping", re.I),
    ),
    (
        "Possible cauda equina (saddle numbness / new bladder or bowel loss)",
        re.compile(
            r"saddle (area )?numb|numb(ness)? (between|around) (my )?(legs|groin)"
            r"|(lost|losing|no) control of (my )?(bladder|bowel)",
            re.I,
        ),
    ),
    (
        "Heavy bleeding or vomiting blood",
        re.compile(r"vomit(ing)? blood|coughing (up )?blood|won'?t stop bleeding", re.I),
    ),
    (
        "Thoughts of self-harm or suicide",
        re.compile(r"kill myself|suicid|end my life|self[- ]harm|hurt myself", re.I),
    ),
    (
        "Signs of severe allergic reaction",
        re.compile(r"throat (is )?(closing|swelling)|tongue swelling|anaphyla", re.I),
    ),
)

URGENT_MESSAGE = (
    "Some of what you've described may need urgent attention. "
    "If you feel unwell right now, please call 000 (Australia) or your local "
    "emergency number, or go to the nearest emergency department. "
    "Please don't wait for your scheduled appointment."
)


CRISIS_MESSAGE = (
    "You don't have to go through this alone. In Australia you can call "
    "Lifeline on 13 11 14 (24/7), or 000 if you are in immediate danger."
)


def urgent_message_for(flags: list[str]) -> str:
    msg = URGENT_MESSAGE
    if any("self-harm" in f.lower() for f in flags):
        msg += " " + CRISIS_MESSAGE
    return msg


def scan_red_flags(text: str) -> list[str]:
    return [label for label, pattern in RED_FLAG_RULES if pattern.search(text or "")]
