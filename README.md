# 🩺 PreVisit-IntakeBot

**A conversational patient history and symptom collector that turns a free-text chat into a structured SOAP note.**

PreVisit-IntakeBot runs a structured medical interview with the patient before a clinic visit. It works through the **OPQRST** clinical framework, asks follow-up questions based on what the patient reports, and gives the physician a clean **SOAP-format** pre-visit note.

![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Anthropic SDK](https://img.shields.io/badge/Anthropic-tool%20use-d97757)
![Streamlit](https://img.shields.io/badge/UI-Streamlit-ff4b4b)
![Pydantic](https://img.shields.io/badge/state-Pydantic%20v2-e92063)
![Tests](https://img.shields.io/badge/tests-pytest-green)
![License](https://img.shields.io/badge/license-MIT-lightgrey)

> ⚠️ **Portfolio project, not a medical device.** It does not diagnose and is not clinically validated. Do not use it with real patient data.

---

## ✨ What it demonstrates

| Capability | How it is implemented |
|---|---|
| **Stateful conversation management** | One typed `IntakeState` (Pydantic) is the single source of truth. Claude can only change it through **tool calls**, and each call is validated before it is merged. |
| **Dynamic branching logic** | A deterministic planner (`next_focus`) works out the next missing OPQRST slot, any complaint-specific follow-ups (chest pain, headache, abdominal, back, cough, joint) and any history gaps. It feeds that back to Claude in **every tool result and system prompt**. |
| **Unstructured chat to structured documentation** | A free-text conversation becomes validated JSON, which is then rendered **deterministically** into a SOAP note. Every line in the note traces back to a tool call. |
| **Safety by design** | A rules-based red-flag scanner runs on every patient message, **separately from the LLM**, and raises an urgent-care banner (000 / Lifeline 13 11 14). The model is told not to diagnose. Assessment and Plan are left to the clinician. |
| **Testability** | An **offline engine** (no API key) uses the same planner and tool handlers. The Claude loop is tested against a scripted fake client, so CI needs no network. |

---

## 🏗️ Architecture

```mermaid
flowchart LR
    P([Patient]) -->|free text| UI[Streamlit chat UI]
    UI --> RF[Rules-based<br/>red-flag scanner]
    UI --> ENG[ClaudeIntakeEngine]
    ENG -->|system prompt +<br/>live state + next focus| C[(Claude<br/>Messages API)]
    C -->|tool_use| TH[Tool handlers]
    TH -->|validated merge| S[(IntakeState<br/>Pydantic JSON)]
    S --> BR[Branching planner<br/>next_focus]
    BR -->|tool_result + next focus| C
    RF --> S
    S --> SOAP[Deterministic<br/>SOAP renderer]
    SOAP --> DOC([SOAP note .md<br/>+ JSON export])
```

**One turn of the interview**

1. The patient message is checked by the **red-flag regex rules**.
2. Claude receives the conversation, the **current state JSON** and the **NEXT FOCUS** from the planner.
3. Claude calls tools such as `set_chief_complaint`, `update_symptom` and `record_history`. It can make several calls in one turn when the patient volunteers several details at once.
4. Each tool validates its input, updates the state and returns `next_focus`. Invalid input (for example `severity=14`) comes back as an `is_error` tool result, so Claude can correct itself without crashing the app.
5. The loop repeats until Claude replies in text with the next single, plain-language question.

More detail is in [`docs/architecture.md`](docs/architecture.md).

---

## 🧰 Tool interface (Claude tool calling)

| Tool | Purpose |
|---|---|
| `set_chief_complaint` | Records the main reason for the visit and registers the primary symptom |
| `update_symptom` | Merges partial OPQRST fields (onset, provocation, palliation, quality, region, radiation, severity 0–10, timing, associated symptoms) |
| `record_follow_up` | Stores answers to complaint-specific follow-up questions (e.g. `chest_pain#0`) |
| `record_history` | Records PMH, medications, allergies, social and family history, including "none reported" |
| `update_demographics` | Records age, sex and preferred name |
| `flag_red_flag` | Raises an urgent clinical concern |
| `record_patient_question` | Saves questions the patient wants to ask the doctor |
| `complete_interview` | Ends the interview |

---

## 🚀 Quick start

```bash
git clone https://github.com/<your-username>/previsit-intakebot.git
cd previsit-intakebot

python -m venv .venv
# macOS/Linux:
source .venv/bin/activate
# Windows:
.venv\Scripts\activate

pip install -r requirements.txt

# Optional: enables the Claude engine (otherwise the offline demo runs)
cp .env.example .env        # then paste your key into .env

streamlit run app.py
```

Open http://localhost:8501. The sidebar shows the engine in use. **No API key? It still works:** the app falls back to the deterministic offline demo.

**Terminal version:**

```bash
python cli.py            # Claude if a key is set
python cli.py --offline  # rule-based demo
```

**Run the tests:**

```bash
pip install pytest
pytest -q
```

---

## 🖥️ The UI

- **Left:** patient chat
- **Right:** live intake state
  - progress bar and current *next focus*
  - OPQRST checklist (✅ / ⬜)
  - red-flag banner
  - tabs for **Symptom JSON**, **Tool calls** (an audit trail of every tool call Claude made) and the **SOAP note**, with Markdown/JSON download

<!-- Add a screenshot after your first run: save it as docs/screenshot.png and uncomment the line below -->
<!-- ![Screenshot](docs/screenshot.png) -->

---

## 📄 Example output

See [`examples/sample_soap_note.md`](examples/sample_soap_note.md) and the matching [`examples/sample_intake_state.json`](examples/sample_intake_state.json).

```text
38-year-old male presents with knee pain. Onset: about 2 weeks ago after a long run,
came on gradually. Location: inside of the knee; radiation: none - does not spread.
Described as dull ache. Severity 6/10. ...
```

---

## 📁 Project structure

```
previsit-intakebot/
├── app.py                  # Streamlit UI
├── cli.py                  # Terminal interface
├── intakebot/
│   ├── state.py            # Pydantic IntakeState / Symptom (OPQRST) models
│   ├── tools.py            # Anthropic tool schemas + validated handlers
│   ├── branching.py        # next_focus planner, complaint protocols, red-flag rules
│   ├── prompts.py          # System prompt with live state injection
│   ├── engine.py           # Claude tool-use loop + offline engine
│   └── soap.py             # Deterministic SOAP renderer
├── tests/                  # pytest suite (fake Anthropic client, no network)
├── examples/               # Sample SOAP note + JSON state
├── docs/architecture.md
└── .github/workflows/ci.yml
```

---

## 🧠 Design decisions

- **Tools instead of free-form JSON.** Claude never writes the state directly. Typed tools with Pydantic validation mean malformed output turns into a recoverable tool error rather than a corrupted record.
- **Deterministic planner beside the LLM.** The model handles language. Python decides what is missing. This makes branching predictable and testable, and stops the model "forgetting" to ask about allergies.
- **Deterministic SOAP rendering.** The note is built from state, not generated, so it cannot contain findings the patient never reported.
- **O / A / P left to the clinician.** A pre-visit tool only collects patient-reported subjective data. The Plan section lists **information gaps** and **patient questions** for the visit.
- **Two independent safety layers.** Regex red-flag rules run on every message whatever the model does, and the model can raise flags as well.

## 🔭 Possible extensions

- Export to HL7 FHIR `QuestionnaireResponse` / `Condition` resources
- Multilingual intake (Arabic, Mandarin)
- Clinician dashboard with a queue of completed intakes
- Evaluation harness with synthetic patient personas

## ⚙️ Configuration

| Variable | Default | Description |
|---|---|---|
| `ANTHROPIC_API_KEY` | – | Enables the Claude engine |
| `INTAKEBOT_MODEL` | `claude-sonnet-5-5` | Any Claude model that supports tool use |

## 📜 License

MIT © 2026 Ahmad Jamal El-Youssef. See [LICENSE](LICENSE).

## 👤 Author

**Ahmad Jamal El-Youssef (AJ)**, Independent Researcher
