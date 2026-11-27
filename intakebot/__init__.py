"""PreVisit-IntakeBot: conversational patient history & symptom collector.

Turns a free-text, patient-facing chat into a structured intake record
(OPQRST symptom model + history) and renders a SOAP-format pre-visit note
for the treating clinician.
"""

from intakebot.state import IntakeState, Symptom
from intakebot.soap import render_soap_note

__all__ = ["IntakeState", "Symptom", "render_soap_note"]
__version__ = "1.0.0"
