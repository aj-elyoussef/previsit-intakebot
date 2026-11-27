# Architecture

## Components

| Module | Responsibility |
|---|---|
| `state.py` | Pydantic models: `IntakeState`, `Symptom` (OPQRST), `Demographics`, `RedFlag`. Transactional `upsert_symptom` (validates a copy before mutating). |
| `tools.py` | Eight Anthropic tool schemas plus handlers. `execute_tool` returns `(json, is_error)`, and every success includes `next_focus`. |
| `branching.py` | `next_focus` planner, complaint protocols, `interview_gaps`, regex red-flag rules. |
| `prompts.py` | Base system prompt with rules, plus live state and next focus injected each round. |
| `engine.py` | `ClaudeIntakeEngine` (tool-use loop, max 8 rounds per turn) and `OfflineIntakeEngine`. |
| `soap.py` | Pure function `render_soap_note(state)` that turns state into Markdown. |

## Tool-use loop (per patient turn)

```mermaid
sequenceDiagram
    participant U as Patient
    participant E as Engine
    participant R as Red-flag rules
    participant C as Claude
    participant T as Tool handlers
    participant S as IntakeState

    U->>E: message
    E->>R: scan(message)
    R-->>S: add rule-based flags
    loop until stop_reason != tool_use (max 8)
        E->>C: system(state + next_focus), tools, messages
        C-->>E: text + tool_use blocks
        E->>T: execute each tool_use
        T->>S: validated merge
        T-->>E: tool_result {ok, next_focus} or {error}
        E->>C: tool_results (matched by tool_use_id)
    end
    E-->>U: next question (+ urgent banner if flagged)
```

## Branching order

1. Chief complaint
2. OPQRST slots for the primary symptom, in order, skipping any already answered
3. Complaint-specific protocol follow-ups (matched by keyword)
4. History: PMH, then medications, allergies, social, family
5. Wrap-up, then `complete_interview`

## Failure handling

- **Invalid tool input:** returned as `is_error: true`. Claude retries or asks the patient again. State is unchanged.
- **Runaway loops:** capped at `MAX_TOOL_ROUNDS`. The engine falls back to the planner's suggested question.
- **Missed emergencies:** regex rules run outside the model on every message.
- **No API key:** `make_engine` returns the offline engine.
