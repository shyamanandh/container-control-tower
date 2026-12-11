"""Run the agent on one email from the command line (needs GEMINI_API_KEY + GEMINI_MODEL in .env).

  python -m agent.cli "Hi, where is DRFU5211954?"
  python -m agent.cli --file email.txt [--decide approve|edit|reject --note "..." --text "..."]

The first run downloads the small embedding model for the knowledge base (see README).
It prints the status and the draft; with --decide it then records a decision on the drafts row.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from agent.decisions import get_draft, log_decision
from agent.graph import Deps, build_graph, run_email
from agent.llm import get_llm
from agent.rag import build_store, search_rules
from core import db
from core.policy import load_policy


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("email", nargs="?", help="the email text")
    ap.add_argument("--file", help="read the email from a file")
    ap.add_argument("--decide", choices=["approve", "edit", "reject"])
    ap.add_argument("--note")
    ap.add_argument("--text", help="new text for --decide edit")
    args = ap.parse_args()
    email = Path(args.file).read_text("utf-8") if args.file else args.email
    if not email:
        sys.exit("give the email text or --file")
    policy = load_policy()
    with db.connect() as conn:
        build_store()  # cheap; makes sure the KB index exists
        graph = build_graph(Deps(conn, get_llm(), policy, search=search_rules))
        result = run_email(graph, email)
        draft = get_draft(conn, result["draft_id"])
        print(f"draft {draft['id']}: status={draft['status']} intent={draft['intent']} "
              f"reason={draft['route_reason']} confidence={draft['confidence']}")
        print(draft["text"] or "(no draft: a person must handle this)")
        if args.decide:
            done = log_decision(conn, draft["id"], args.decide, args.note, args.text)
            print(f"decision recorded: {done['status']}")


if __name__ == "__main__":
    main()
