"""Terminal version of the intake interview.

    python cli.py            # Claude if ANTHROPIC_API_KEY is set, else offline demo
    python cli.py --offline  # force the offline engine

Type 'quit' to exit early. The SOAP note and JSON state are written to ./output/.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from intakebot.engine import make_engine
from intakebot.soap import render_soap_note


def main() -> None:
    parser = argparse.ArgumentParser(description="PreVisit-IntakeBot CLI")
    parser.add_argument("--offline", action="store_true", help="use the offline engine")
    args = parser.parse_args()

    engine = make_engine(prefer_claude=not args.offline)
    print(f"[engine: {type(engine).__name__}]\n")
    print("BOT:", engine.greeting().replace("**", ""), "\n")

    while not engine.state.interview_complete:
        try:
            text = input("YOU: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if text.lower() in {"quit", "exit"}:
            break
        if not text:
            continue
        result = engine.send(text)
        if result.urgent_message and result.urgent_message not in result.reply:
            print(f"\n!!! {result.urgent_message}")
        print("\nBOT:", result.reply.replace("**", ""), "\n")

    out = Path("output")
    out.mkdir(exist_ok=True)
    (out / "soap_note.md").write_text(render_soap_note(engine.state), encoding="utf-8")
    (out / "intake_state.json").write_text(
        json.dumps(engine.state.model_dump(), indent=2), encoding="utf-8"
    )
    print(f"\nSaved {out / 'soap_note.md'} and {out / 'intake_state.json'}")


if __name__ == "__main__":
    main()
