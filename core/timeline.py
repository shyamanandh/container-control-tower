"""Container timelines: order a container's events, derive its state and its dwell time.

EVERY function takes an `as_of` time and ignores events after it. The risk model (Phase 6)
relies on this: a prediction made at time T must never see anything that happened after T.

States
  export:  expected (on the load list) -> gated_in -> loaded        (not_loaded = exception)
  import:  discharged -> gated_out
  unknown: no event is visible yet at as_of

Dwell
  import: discharge -> gate-out        (still in the yard: discharge -> as_of, ongoing)
  export: gate-in   -> loaded          (not loaded yet:    gate-in   -> as_of, ongoing)
  If the start event is missing or not visible yet, there is no dwell (None).
Counting dwell in *days* for charges is NOT done here: see core/charges.py::days_used.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta

import psycopg
from pydantic import BaseModel

from core import db

STATE_OF = {
    "load_listed": "expected",
    "gate_in": "gated_in",
    "loaded": "loaded",
    "not_loaded": "not_loaded",  # the exception state
    "discharged": "discharged",
    "gate_out": "gated_out",
}
# Order inside one container's life; used to break ties between events with the same time.
RANK = {
    "load_listed": 0, "gate_in": 1, "loaded": 2, "not_loaded": 3,  # export
    "discharged": 0, "gate_out": 1,  # import
}
EXPORT_EVENTS = {"load_listed", "gate_in", "loaded", "not_loaded"}
IMPORT_EVENTS = {"discharged", "gate_out"}


class TimelineEvent(BaseModel):
    event_type: str
    timestamp: datetime
    source_file: str | None = None


class Timeline(BaseModel):
    container_no: str
    direction: str | None  # export | import | None if it cannot be told
    iso_type: str | None = None
    customer: str | None = None
    vessel_id: str | None = None
    as_of: datetime
    state: str  # expected | gated_in | loaded | not_loaded | discharged | gated_out | unknown
    events: list[TimelineEvent]  # only events up to as_of, oldest first
    dwell_start: datetime | None = None
    dwell_end: datetime | None = None  # the end event, or as_of while ongoing
    ongoing: bool = False  # True = the container is still waiting (no end event yet)
    dwell: timedelta | None = None
    dwell_days: float | None = None  # dwell in fractional days, for analysis (never for money)


def infer_direction(event_types: Iterable[str]) -> str | None:
    """Direction is not written in the EDI, so it is inferred from what happened."""
    for kind in event_types:
        if kind in EXPORT_EVENTS:
            return "export"
        if kind in IMPORT_EVENTS:
            return "import"
    return None


def _first(events: list[TimelineEvent], kind: str, not_before: datetime | None = None):
    for e in events:  # events are sorted, so the first match is the earliest
        if e.event_type == kind and (not_before is None or e.timestamp >= not_before):
            return e
    return None


def build_timeline(
    container_no: str,
    direction: str | None,
    events: Iterable[TimelineEvent],
    as_of: datetime,
    *,
    iso_type: str | None = None,
    customer: str | None = None,
    vessel_id: str | None = None,
) -> Timeline:
    """Build a timeline from raw events (any order). Events after `as_of` are ignored."""
    visible = sorted(
        (e for e in events if e.timestamp <= as_of and e.event_type in STATE_OF),
        key=lambda e: (e.timestamp, RANK[e.event_type]),
    )
    direction = direction or infer_direction(e.event_type for e in visible)
    state = STATE_OF[visible[-1].event_type] if visible else "unknown"

    start = end = None
    if direction == "import":
        start = _first(visible, "discharged")
        end = _first(visible, "gate_out", not_before=start.timestamp) if start else None
    elif direction == "export":
        start = _first(visible, "gate_in")
        end = _first(visible, "loaded", not_before=start.timestamp) if start else None

    dwell_start = start.timestamp if start else None
    dwell_end = (end.timestamp if end else as_of) if start else None
    dwell = dwell_end - dwell_start if start else None
    return Timeline(
        container_no=container_no, direction=direction, iso_type=iso_type, customer=customer,
        vessel_id=vessel_id, as_of=as_of, state=state, events=visible,
        dwell_start=dwell_start, dwell_end=dwell_end, ongoing=bool(start and end is None),
        dwell=dwell, dwell_days=dwell.total_seconds() / 86400 if dwell is not None else None,
    )


# ------------------------------------------------------------------ database access
def get_timeline(
    container_no: str, as_of: datetime, conn: psycopg.Connection | None = None
) -> Timeline | None:
    """Timeline of one container as known at `as_of` (for the agent). None = unknown container."""
    own = conn is None
    conn = conn or db.connect()
    try:
        info = conn.execute(
            "SELECT direction, iso_type, customer, vessel_id "
            "FROM containers WHERE container_no = %s",
            (container_no,),
        ).fetchone()
        rows = conn.execute(
            "SELECT event_type, timestamp, source_file FROM events "
            "WHERE container_no = %s AND timestamp <= %s ORDER BY timestamp, id",
            (container_no, as_of),
        ).fetchall()
        if info is None and not conn.execute(
            "SELECT 1 FROM events WHERE container_no = %s LIMIT 1", (container_no,)
        ).fetchone():
            return None
    finally:
        if own:
            conn.close()
    direction, iso_type, customer, vessel_id = info or (None, None, None, None)
    events = [TimelineEvent(event_type=k, timestamp=t, source_file=f) for k, t, f in rows]
    return build_timeline(container_no, direction, events, as_of, iso_type=iso_type,
                          customer=customer, vessel_id=vessel_id)


def get_all_timelines(conn: psycopg.Connection, as_of: datetime) -> dict[str, Timeline]:
    """Timelines of every container as known at `as_of`, in two queries (for Phase 6)."""
    events: dict[str, list[TimelineEvent]] = {}
    for no, kind, ts, file in conn.execute(
        "SELECT container_no, event_type, timestamp, source_file FROM events "
        "WHERE timestamp <= %s ORDER BY timestamp, id", (as_of,)
    ):
        events.setdefault(no, []).append(TimelineEvent(event_type=kind, timestamp=ts,
                                                        source_file=file))
    timelines = {}
    for no, direction, iso_type, customer, vessel_id in conn.execute(
        "SELECT container_no, direction, iso_type, customer, vessel_id FROM containers "
        "ORDER BY container_no"
    ):
        timelines[no] = build_timeline(no, direction, events.get(no, []), as_of,
                                       iso_type=iso_type, customer=customer, vessel_id=vessel_id)
    return timelines
