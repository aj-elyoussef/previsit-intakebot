"""Streamlit front-end for PreVisit-IntakeBot.

Run:  streamlit run app.py
"""

from __future__ import annotations

import json
import os

import streamlit as st

try:  # optional: load ANTHROPIC_API_KEY from a local .env file
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from intakebot.branching import next_focus
from intakebot.engine import DEFAULT_MODEL, ClaudeIntakeEngine, OfflineIntakeEngine
from intakebot.soap import render_soap_note

st.set_page_config(page_title="PreVisit-IntakeBot", page_icon="🩺", layout="wide")

HAS_KEY = bool(os.getenv("ANTHROPIC_API_KEY"))


# ---------------------------------------------------------------------------
# Session setup
# ---------------------------------------------------------------------------


def new_session(mode: str) -> None:
    if mode == "Claude (tool calling)":
        st.session_state.engine = ClaudeIntakeEngine(model=st.session_state.get("model", DEFAULT_MODEL))
    else:
        st.session_state.engine = OfflineIntakeEngine()
    st.session_state.chat = [{"role": "assistant", "content": st.session_state.engine.greeting()}]
    st.session_state.tool_log = []
    st.session_state.mode = mode


with st.sidebar:
    st.title("🩺 PreVisit-IntakeBot")
    st.caption("Conversational OPQRST intake → structured SOAP note")

    modes = ["Claude (tool calling)", "Offline demo (no API key)"]
    default_idx = 0 if HAS_KEY else 1
    mode = st.radio("Engine", modes, index=default_idx, disabled=not HAS_KEY,
                    help="Set ANTHROPIC_API_KEY to enable the Claude engine.")
    if HAS_KEY:
        st.session_state.model = st.text_input("Model", value=DEFAULT_MODEL)
    else:
        st.info("No `ANTHROPIC_API_KEY` found - running the deterministic offline demo.")

    if "engine" not in st.session_state or st.session_state.get("mode") != mode:
        new_session(mode)

    if st.button("🔄 Start new intake", use_container_width=True):
        new_session(mode)
        st.rerun()

engine = st.session_state.engine
state = engine.state

# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------

st.warning(
    "**Portfolio demo - not a medical device.** Do not enter real patient data. "
    "In an emergency call **000** (Australia) or your local emergency number.",
    icon="⚠️",
)

chat_col, state_col = st.columns([3, 2], gap="large")

with chat_col:
    st.subheader("Patient chat")
    for msg in st.session_state.chat:
        with st.chat_message(msg["role"], avatar="🩺" if msg["role"] == "assistant" else "🙂"):
            st.markdown(msg["content"])

    disabled = state.interview_complete
    prompt = st.chat_input(
        "Interview complete - generate the SOAP note →" if disabled else "Type your answer…",
        disabled=disabled,
    )
    if prompt:
        st.session_state.chat.append({"role": "user", "content": prompt})
        with st.spinner("Thinking…"):
            try:
                result = engine.send(prompt)
            except Exception as exc:  # surface API/auth errors in the UI
                st.error(f"Engine error: {exc}")
                st.stop()
        reply = result.reply
        if result.urgent_message and result.urgent_message not in reply:
            reply = f"🚨 **{result.urgent_message}**\n\n{reply}"
        st.session_state.chat.append({"role": "assistant", "content": reply})
        st.session_state.tool_log.extend(
            {"tool": c.name, "input": c.input, "error": c.is_error} for c in result.tool_calls
        )
        st.rerun()

with state_col:
    st.subheader("Live intake state")

    if state.red_flags:
        st.error(
            "**Red flags detected**\n\n" + "\n".join(f"- {f.description}" for f in state.red_flags),
            icon="🚨",
        )

    st.progress(state.progress(), text=f"Interview progress: {int(state.progress() * 100)}%")
    focus = next_focus(state)
    st.markdown(f"**Next focus:** `{focus.stage}` → {focus.label}")

    primary = state.primary_symptom()
    if primary:
        cols = st.columns(4)
        for i, (k, v) in enumerate(
            [
                ("O", primary.onset), ("P", primary.provocation), ("P", primary.palliation),
                ("Q", primary.quality), ("R", primary.region), ("R", primary.radiation),
                ("S", primary.severity), ("T", primary.timing),
            ]
        ):
            cols[i % 4].markdown(f"{'✅' if v not in (None, '') else '⬜'} **{k}**")

    tab_json, tab_tools, tab_soap = st.tabs(["Symptom JSON", "Tool calls", "SOAP note"])
    with tab_json:
        st.json(state.model_dump(), expanded=2)
        st.download_button(
            "Download JSON",
            json.dumps(state.model_dump(), indent=2),
            file_name="intake_state.json",
            mime="application/json",
        )
    with tab_tools:
        if st.session_state.tool_log:
            for entry in reversed(st.session_state.tool_log[-30:]):
                icon = "❌" if entry["error"] else "🛠️"
                st.markdown(f"{icon} `{entry['tool']}`")
                st.code(json.dumps(entry["input"], indent=1), language="json")
        else:
            st.caption("Tool calls will appear here as the interview progresses.")
    with tab_soap:
        note = render_soap_note(state)
        st.markdown(note)
        st.download_button(
            "Download SOAP note (.md)", note, file_name="soap_note.md", mime="text/markdown"
        )
