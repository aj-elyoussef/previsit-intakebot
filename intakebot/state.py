"""Live intake state.

The whole interview is backed by a single Pydantic model. The LLM never
edits this object directly: it calls tools (see ``tools.py``) whose
arguments are validated and merged here. That keeps the state auditable,
typed and serialisable to JSON at every turn.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, field_validator

# OPQRST slots tracked for every symptom, in the order a clinician asks them.
OPQRST_FIELDS: tuple[str, ...] = (
    "onset",
    "provocation",
    "palliation",
    "quality",
    "region",
    "radiation",
    "severity",
    "timing",
)

OPQRST_LABELS: dict[str, str] = {
    "onset": "O - Onset",
    "provocation": "P - Provocation (what makes it worse)",
    "palliation": "P - Palliation (what makes it better)",
    "quality": "Q - Quality",
    "region": "R - Region",
    "radiation": "R - Radiation",
    "severity": "S - Severity (0-10)",
    "timing": "T - Timing",
}


class HistoryCategory(str, Enum):
    PAST_MEDICAL = "past_medical_history"
    MEDICATIONS = "medications"
    ALLERGIES = "allergies"
    SOCIAL = "social_history"
    FAMILY = "family_history"


HISTORY_LABELS: dict[str, str] = {
    "past_medical_history": "Past medical history",
    "medications": "Current medications",
    "allergies": "Allergies",
    "social_history": "Social history",
    "family_history": "Family history",
}


class Symptom(BaseModel):
    """One reported symptom, described with the OPQRST framework."""

    name: str = Field(..., description="Short lowercase label, e.g. 'headache'")
    onset: Optional[str] = None
    provocation: Optional[str] = None
    palliation: Optional[str] = None
    quality: Optional[str] = None
    region: Optional[str] = None
    radiation: Optional[str] = None
    severity: Optional[int] = Field(None, ge=0, le=10)
    timing: Optional[str] = None
    associated_symptoms: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _normalise_name(cls, v: str) -> str:
        v = v.strip().lower()
        if not v:
            raise ValueError("symptom name cannot be empty")
        return v

    def missing_fields(self) -> list[str]:
        return [f for f in OPQRST_FIELDS if getattr(self, f) in (None, "")]

    def completeness(self) -> float:
        filled = len(OPQRST_FIELDS) - len(self.missing_fields())
        return filled / len(OPQRST_FIELDS)


class Demographics(BaseModel):
    age: Optional[int] = Field(None, ge=0, le=120)
    sex: Optional[str] = None
    preferred_name: Optional[str] = None


class RedFlag(BaseModel):
    description: str
    source: str = Field("model", description="'rules' or 'model'")
    raised_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )


class IntakeState(BaseModel):
    """Everything collected during the pre-visit interview."""

    demographics: Demographics = Field(default_factory=Demographics)
    chief_complaint: Optional[str] = None
    symptoms: list[Symptom] = Field(default_factory=list)
    past_medical_history: list[str] = Field(default_factory=list)
    medications: list[str] = Field(default_factory=list)
    allergies: list[str] = Field(default_factory=list)
    social_history: list[str] = Field(default_factory=list)
    family_history: list[str] = Field(default_factory=list)
    # History categories the patient explicitly said "none" to.
    denied_history: list[str] = Field(default_factory=list)
    red_flags: list[RedFlag] = Field(default_factory=list)
    patient_questions: list[str] = Field(default_factory=list)
    interview_complete: bool = False
    turn_count: int = 0

    # ---- queries -----------------------------------------------------
    def get_symptom(self, name: str) -> Optional[Symptom]:
        key = name.strip().lower()
        return next((s for s in self.symptoms if s.name == key), None)

    def primary_symptom(self) -> Optional[Symptom]:
        return self.symptoms[0] if self.symptoms else None

    def history_items(self, category: str) -> list[str]:
        return getattr(self, category)

    def history_done(self, category: str) -> bool:
        return bool(self.history_items(category)) or category in self.denied_history

    def missing_history(self) -> list[str]:
        return [c.value for c in HistoryCategory if not self.history_done(c.value)]

    def progress(self) -> float:
        """Rough 0-1 completion score used by the UI progress bar."""
        parts: list[float] = [1.0 if self.chief_complaint else 0.0]
        primary = self.primary_symptom()
        parts.append(primary.completeness() if primary else 0.0)
        hist = list(HistoryCategory)
        parts.append(sum(self.history_done(c.value) for c in hist) / len(hist))
        weights = (0.15, 0.55, 0.30)
        return round(sum(p * w for p, w in zip(parts, weights)), 3)

    # ---- mutations ---------------------------------------------------
    def upsert_symptom(self, name: str, **fields) -> Symptom:
        """Merge fields into a symptom. Transactional: validation happens on a
        copy, so an invalid value (e.g. severity=14) leaves state untouched."""
        existing = self.get_symptom(name)
        data = existing.model_dump() if existing else {"name": name}
        for key, value in fields.items():
            if value is None or value == "" or value == []:
                continue
            if key in ("associated_symptoms", "notes"):
                current = list(data.get(key, []))
                for item in value:
                    # notes are an ordered log (protocol tag, answer, ...) so
                    # repeats like "no" are kept; associated symptoms dedupe.
                    if item and (key == "notes" or item not in current):
                        current.append(item)
                data[key] = current
            elif key in Symptom.model_fields and key != "name":
                data[key] = value
        validated = Symptom.model_validate(data)  # raises before any mutation
        if existing is None:
            self.symptoms.append(validated)
        else:
            self.symptoms[self.symptoms.index(existing)] = validated
        return validated

    def add_history(self, category: str, items: list[str], none_reported: bool = False) -> None:
        HistoryCategory(category)  # raises ValueError on unknown category
        if none_reported:
            if category not in self.denied_history:
                self.denied_history.append(category)
            return
        bucket = self.history_items(category)
        for item in items:
            item = item.strip()
            if item and item.lower() not in (b.lower() for b in bucket):
                bucket.append(item)
        if category in self.denied_history and bucket:
            self.denied_history.remove(category)

    def add_red_flag(self, description: str, source: str = "model") -> bool:
        """Add a red flag; returns False if an identical one already exists."""
        if any(f.description.lower() == description.lower() for f in self.red_flags):
            return False
        self.red_flags.append(RedFlag(description=description, source=source))
        return True
