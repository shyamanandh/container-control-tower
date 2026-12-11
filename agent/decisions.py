"""The drafts table: create a draft, and record a human decision.

The drafts row is the SOURCE OF TRUTH. A decision works from the row alone (even after a restart,
with no graph and no memory), and the graph's log_decision node calls the very same function.

Statuses: needs_human (no safe draft; a person must write or reject), pending (waiting for
approval), approved, edited, rejected. `text` is the ORIGINAL draft and never changes;
`final_text` is what is "sent" (sending = a log line only). Every status change is also written
to draft_events with a time and the reviewer's note.
"""

from __future__ import annotations

import logging
from datetime import datetime

import psycopg
from psycopg.types.json import Jsonb

log = logging.getLogger("agent.send")

STATUSES = ("needs_human", "pending", "approved", "edited", "rejected")
DECISION_STATUS = {"approve": "approved", "edit": "edited", "reject": "rejected"}
# decision -> statuses it may start from. A needs_human draft has no safe text, so it cannot
# simply be approved: a person must edit (write the reply) or reject it.
ALLOWED_FROM = {"approve": ("pending",), "edit": ("pending", "needs_human"),
                "reject": ("pending", "needs_human")}


class DecisionError(Exception):
    """The decision is not allowed (unknown draft, already decided, empty edit, ...)."""


def create_draft(
    conn: psycopg.Connection, *, trigger: str, email_text: str | None, intent: str | None,
    containers: list[str], text: str, confidence: float | None, status: str,
    route_reason: str | None, state: dict, as_of: datetime | None,
) -> int:
    if status not in ("needs_human", "pending"):
        raise ValueError(f"a new draft starts as needs_human or pending, not {status!r}")
    with conn.transaction():
        draft_id = conn.execute(
            "INSERT INTO drafts (trigger, text, confidence, status, email_text, intent, "
            "container_nos, route_reason, state, as_of) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (trigger, text, confidence, status, email_text, intent, Jsonb(containers),
             route_reason, Jsonb(state), as_of),
        ).fetchone()[0]
        conn.execute("INSERT INTO draft_events (draft_id, status, reviewer_note) "
                     "VALUES (%s, %s, %s)", (draft_id, status, route_reason))
    return draft_id


def get_draft(conn: psycopg.Connection, draft_id: int) -> dict | None:
    cur = conn.execute("SELECT * FROM drafts WHERE id = %s", (draft_id,))
    row = cur.fetchone()
    if row is None:
        return None
    draft = dict(zip([c.name for c in cur.description], row, strict=True))
    draft["history"] = [
        {"status": s, "at": at, "reviewer_note": note}
        for s, at, note in conn.execute(
            "SELECT status, at, reviewer_note FROM draft_events WHERE draft_id = %s "
            "ORDER BY id", (draft_id,))
    ]
    return draft


def log_decision(
    conn: psycopg.Connection, draft_id: int, decision: str,
    reviewer_note: str | None = None, edited_text: str | None = None,
) -> dict:
    """Record approve / edit / reject; returns the updated row. DecisionError if not allowed."""
    if decision not in DECISION_STATUS:
        raise DecisionError(f"unknown decision {decision!r} (use approve, edit or reject)")
    if decision == "edit" and not (edited_text and edited_text.strip()):
        raise DecisionError("an edit needs the new text")
    status = DECISION_STATUS[decision]
    with conn.transaction():
        # One atomic UPDATE: it only matches a draft still in an allowed starting status,
        # so two reviewers cannot both decide the same draft.
        updated = conn.execute(
            "UPDATE drafts SET status = %s, reviewer_note = %s, decided_at = now(), "
            "updated_at = now(), final_text = CASE WHEN %s = 'approve' THEN text "
            "WHEN %s = 'edit' THEN %s ELSE NULL END "
            "WHERE id = %s AND status = ANY(%s) RETURNING id",
            (status, reviewer_note, decision, decision, edited_text, draft_id,
             list(ALLOWED_FROM[decision])),
        ).fetchone()
        if updated is None:
            current = conn.execute("SELECT status FROM drafts WHERE id = %s",
                                   (draft_id,)).fetchone()
            if current is None:
                raise DecisionError(f"draft {draft_id} does not exist")
            raise DecisionError(f"draft {draft_id} is {current[0]}: cannot {decision} it")
        conn.execute("INSERT INTO draft_events (draft_id, status, reviewer_note) "
                     "VALUES (%s, %s, %s)", (draft_id, status, reviewer_note))
    draft = get_draft(conn, draft_id)
    if status in ("approved", "edited"):  # "sending" = logging only
        log.info("SEND (log only) draft %s -> %s", draft_id, draft["final_text"])
    return draft
