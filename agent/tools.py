"""The agent's tools: plain Python over the database. NONE of them calls an LLM.

Every number in a draft comes from one of these results (or from policy.yaml through
calc_charges). A tool never raises for a normal problem: it returns {"ok": False, ...}.
`needs_human: True` means the graph must not draft an answer and must send the case to a person.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import psycopg

from core.charges import ChargeError, calc_charges, free_time_status
from core.timeline import get_timeline
from ml.train import MODEL_DIR, MODEL_VERSION


def snapshot_time(conn: psycopg.Connection) -> datetime | None:
    """The data snapshot time (newest file received). This is the default as_of: never the clock."""
    return conn.execute("SELECT max(received_at) FROM edi_files").fetchone()[0]


# ------------------------------------------------------------------ get_timeline
def get_timeline_tool(conn: psycopg.Connection, container_no: str, as_of: datetime) -> dict:
    tl = get_timeline(container_no, as_of, conn)
    if tl is None:
        return {"ok": True, "found": False, "container_no": container_no}
    return {
        "ok": True, "found": True, "container_no": container_no, "direction": tl.direction,
        "state": tl.state, "ongoing": tl.ongoing, "as_of": as_of.isoformat(),
        "dwell_start": tl.dwell_start.isoformat() if tl.dwell_start else None,
        "dwell_end": tl.dwell_end.isoformat() if tl.dwell_end else None,
        "events": [{"event_type": e.event_type, "timestamp": e.timestamp.isoformat()}
                   for e in tl.events],
    }


# ------------------------------------------------------------------ calc_charges
def calc_charges_tool(
    conn: psycopg.Connection, container_no: str, as_of: datetime, policy: dict
) -> dict:
    tl = get_timeline(container_no, as_of, conn)
    if tl is None:
        return {"ok": False, "found": False, "needs_human": False,
                "error": "unknown container", "container_no": container_no}
    try:
        result = calc_charges(tl, policy)
    except ChargeError as exc:  # unknown size class, missing type, bad policy, ...
        return {"ok": False, "found": True, "needs_human": True, "container_no": container_no,
                "error": f"charge cannot be calculated: {exc}"}
    return {"ok": True, "found": True, "needs_human": False, **result.model_dump(mode="json")}


# ------------------------------------------------------------------ free_time
def free_time_tool(
    conn: psycopg.Connection, container_no: str, as_of: datetime, policy: dict
) -> dict:
    """Free days used / remaining / end date. Computed here, never by the model."""
    tl = get_timeline(container_no, as_of, conn)
    if tl is None:
        return {"ok": False, "found": False, "needs_human": False,
                "error": "unknown container", "container_no": container_no}
    try:
        result = free_time_status(tl, policy)
    except ChargeError as exc:
        return {"ok": False, "found": True, "needs_human": True, "container_no": container_no,
                "error": f"free time cannot be determined: {exc}"}
    return {"ok": True, "found": True, "needs_human": False, **result.model_dump(mode="json")}


# ------------------------------------------------------------------ get_risk
def risk_band(score: float, base_rate: float, policy: dict) -> str:
    """Relative to the base rate: 'lower than usual' / 'about usual' / 'higher than usual'."""
    bands = policy["agent"]["risk_bands"]
    ratio = score / base_rate
    if ratio < float(bands["lower_below_ratio"]):
        return "lower than usual"
    if ratio > float(bands["higher_above_ratio"]):
        return "higher than usual"
    return "about usual"


def load_base_rate(model_dir: Path = MODEL_DIR) -> float | None:
    """The share of past imports that went over free time (saved with the model)."""
    try:
        meta = json.loads((model_dir / f"{MODEL_VERSION}_meta.json").read_text("utf-8"))
        return float(meta["base_rate"])
    except (OSError, KeyError, ValueError):
        return None


def get_risk_tool(
    conn: psycopg.Connection, container_no: str, policy: dict, model_dir: Path = MODEL_DIR
) -> dict:
    row = conn.execute(
        "SELECT score, top_reasons, model_version FROM risk_scores WHERE container_no = %s",
        (container_no,),
    ).fetchone()
    if row is None:
        return {"ok": True, "available": False, "container_no": container_no}
    score, reasons, version = row
    try:
        meta = json.loads((model_dir / f"{MODEL_VERSION}_meta.json").read_text("utf-8"))
        base = float(meta["base_rate"])
    except (OSError, KeyError, ValueError):
        return {"ok": True, "available": False, "container_no": container_no,
                "note": "risk model metadata (base rate) is missing"}
    return {"ok": True, "available": True, "container_no": container_no, "score": score,
            "base_rate": base, "band": risk_band(score, base, policy),
            "top_reasons": reasons, "model_version": version}
