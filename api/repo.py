"""Database reads for the API (plain SQL, no business rules: those live in core/, agent/)."""

from __future__ import annotations

from pathlib import Path

import psycopg

from agent import tools
from agent.decisions import get_draft
from core.charges import ChargeError, free_time_status
from core.timeline import get_timeline
from ml.features import FEATURES

# Plain words for the reasons a draft is in the human queue (shown to the reviewer).
REASON_TEXT = {
    "no_container_found": "No container number was found in the email.",
    "too_many_containers": "The email names more containers than the agent handles at once.",
    "injection_suspected": "The email looks like it tries to give the agent instructions.",
    "llm_unavailable": "The language model was not available (no key, rate limit or outage).",
    "other_intent": "The email is not a where-is, free-time or charges question.",
    "low_confidence": "The agent was not confident enough in its intent or its draft.",
    "charge_error": "The charge could not be calculated, so no figure is quoted.",
    "free_time_needs_human": "Free time could not be determined, so no answer is given.",
    "check_failed": "The draft failed a safety check and is blocked (shown below for review).",
    "no_data_loaded": "No EDI data has been loaded yet.",
    "agent_error": "The agent run failed with an internal error. The email is saved.",
    "interrupted_by_restart": "The server restarted while the agent was working.",
    "timeout": "The agent run did not finish in time.",
}


def data_as_of(conn: psycopg.Connection):
    return conn.execute("SELECT max(received_at) FROM edi_files").fetchone()[0]


# ------------------------------------------------------------------ issues
def issue_counts(conn: psycopg.Connection) -> dict:
    by_rule = dict(conn.execute(
        "SELECT rule_id, count(*) FROM issues GROUP BY rule_id ORDER BY rule_id").fetchall())
    total, errors, warnings = conn.execute(
        "SELECT count(*), count(*) FILTER (WHERE severity = 'error'), "
        "count(*) FILTER (WHERE severity = 'warning') FROM issues").fetchone()
    return {"total": total, "errors": errors, "warnings": warnings, "by_rule": by_rule}


def list_issues(conn, rules, severity, container, source_file, limit, offset) -> tuple[list, int]:
    where, params = [], []
    if rules:
        where.append("rule_id = ANY(%s)")
        params.append(list(rules))
    if severity:
        where.append("severity = %s")
        params.append(severity)
    if container:
        where.append("container_no LIKE %s")
        params.append(container.upper() + "%")
    if source_file:
        where.append("source_file ILIKE %s")
        params.append("%" + source_file.replace("%", r"\%").replace("_", r"\_") + "%")
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(f"SELECT count(*) FROM issues {clause}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT id, rule_id, severity, container_no, message, source_file FROM issues {clause} "
        "ORDER BY rule_id, container_no, id LIMIT %s OFFSET %s", [*params, limit, offset]
    ).fetchall()
    keys = ("id", "rule_id", "severity", "container_no", "message", "source_file")
    return [dict(zip(keys, r, strict=True)) for r in rows], total


# ------------------------------------------------------------------ risk
def clean_reasons(reasons) -> list[dict]:
    """Keep only reasons whose name is a real model feature (never a made-up one)."""
    out = []
    for r in reasons or []:
        if isinstance(r, dict) and r.get("feature") in FEATURES:
            out.append({"feature": r["feature"], "value": r.get("value"),
                        "effect": float(r.get("effect", 0.0)),
                        "direction": str(r.get("direction", ""))})
    return out


def free_time_ended(conn, policy, container_no: str):
    """The date free time ended if the container is already past it, else None."""
    as_of = data_as_of(conn)
    if as_of is None:
        return None
    try:
        ft = free_time_status(get_timeline(container_no, as_of, conn), policy)
    except (ChargeError, AttributeError):
        return None
    return ft.free_time_ends_on if ft is not None and ft.free_time_expired else None


def list_risk(conn, policy, model_dir: Path, band, customer, container, min_score,
              limit, offset) -> tuple[list, int]:
    as_of = data_as_of(conn)
    base = tools.load_base_rate(model_dir)
    rows = conn.execute(
        "SELECT r.container_no, c.customer, c.vessel_id, c.iso_type, r.score, r.top_reasons, "
        "r.model_version FROM risk_scores r LEFT JOIN containers c USING (container_no) "
        "ORDER BY r.score DESC, r.container_no").fetchall()
    items = []
    for no, cust, vessel, iso, score, reasons, version in rows:
        expired = ended = None
        try:
            ft = free_time_status(get_timeline(no, as_of, conn), policy) if as_of else None
            if ft is not None:
                expired, ended = ft.free_time_expired, ft.free_time_ends_on
        except (ChargeError, AttributeError):
            pass
        note = None
        label = tools.risk_band(score, base, policy) if base else None
        if expired:
            label, note = None, f"already past free time (it ended on {ended})"
        elif base is None:
            note = "no base rate available, so no band is shown"
        items.append({
            "container_no": no, "customer": cust, "vessel_id": vessel, "iso_type": iso,
            "score": float(score), "band": label, "free_time_expired": expired,
            "free_time_ended_on": str(ended) if ended else None, "note": note,
            "top_reasons": clean_reasons(reasons), "model_version": version})
    if band:
        items = [i for i in items if i["band"] == band]
    if customer:
        items = [i for i in items if (i["customer"] or "").lower().startswith(customer.lower())]
    if container:
        items = [i for i in items if i["container_no"].startswith(container.upper())]
    if min_score is not None:
        items = [i for i in items if i["score"] >= min_score]
    return items[offset:offset + limit], len(items)


# ------------------------------------------------------------------ approvals
def _item(row: dict) -> dict:
    email = row.get("email_text")
    reason = row.get("route_reason")
    return {
        "id": row["id"], "trigger": row["trigger"], "status": row["status"],
        "intent": row.get("intent"), "container_nos": row.get("container_nos") or [],
        "route_reason": reason, "route_reason_text": REASON_TEXT.get(reason or "", reason),
        "confidence": row.get("confidence"), "has_draft": bool(row.get("text")),
        "email_preview": (email[:140] + ("..." if len(email) > 140 else "")) if email else None,
        "created_at": row["created_at"], "updated_at": row["updated_at"],
    }


def list_approvals(conn, status, limit, offset) -> tuple[list, int]:
    where, params = ("WHERE status = %s", [status]) if status else ("", [])
    total = conn.execute(f"SELECT count(*) FROM drafts {where}", params).fetchone()[0]
    cur = conn.execute(
        "SELECT id, trigger, status, intent, container_nos, route_reason, confidence, text, "
        f"email_text, created_at, updated_at FROM drafts {where} ORDER BY id DESC "
        "LIMIT %s OFFSET %s", [*params, limit, offset])
    names = [c.name for c in cur.description]
    return [_item(dict(zip(names, r, strict=True))) for r in cur.fetchall()], total


def path_steps(row: dict, state: dict, results: dict) -> list[dict]:
    """Each agent step that ran, marked `skipped` if it did nothing (so a history that stops at
    'draft' never suggests a draft was written when it was not)."""
    did = {
        "scan": row["trigger"] == "email",
        "classify": state.get("intent_confidence") is not None,
        "gather": bool(results),
        "draft": bool(row.get("text")),
        "self_check": state.get("check") is not None,
    }
    return [{"node": n, "skipped": did.get(n, True) is False} for n in state.get("path") or []]


def approval_detail(conn, draft_id: int) -> dict | None:
    row = get_draft(conn, draft_id)
    if row is None:
        return None
    state = row.get("state") or {}
    results = state.get("results") or {}
    # Reviewer-only: the risk score and SHAP reasons. They are split out of the tool results.
    tool_results = {no: {k: v for k, v in r.items() if k != "risk"} for no, r in results.items()}
    risk = {}
    for no, r in results.items():
        info = r.get("risk")
        if info and info.get("available"):
            risk[no] = {"score": info.get("score"), "band": info.get("band"),
                        "base_rate": info.get("base_rate"),
                        "top_reasons": clean_reasons(info.get("top_reasons")),
                        "model_version": info.get("model_version")}
    detail = _item(row)
    review_steps = path_steps(row, state, results)
    detail.update({
        "email_text": row.get("email_text"), "draft_text": row.get("text") or "",
        "final_text": row.get("final_text"), "reviewer_note": row.get("reviewer_note"),
        "as_of": row.get("as_of"), "decided_at": row.get("decided_at"),
        "blocked_draft": (row["status"] == "needs_human"
                          and row.get("route_reason") == "check_failed" and bool(row.get("text"))),
        "history": row.get("history", []),
        "review": {
            "intent_confidence": state.get("intent_confidence"),
            "halt_detail": state.get("halt_detail"), "check": state.get("check"),
            "flags": state.get("flags"), "rejected_candidates": state.get("rejected"),
            "facts": state.get("facts"), "tool_results": tool_results, "risk": risk,
            "kb_sources": sorted({c.get("source") for c in (state.get("kb_chunks") or [])
                                  if c.get("cited")}),
            "kb_error": state.get("kb_error"), "path": state.get("path"),
            "path_steps": review_steps,
        },
    })
    return detail


def meta(conn, model_dir: Path, llm_configured: bool) -> dict:
    counts = issue_counts(conn)
    drafts = dict(conn.execute("SELECT status, count(*) FROM drafts GROUP BY status").fetchall())
    version = conn.execute("SELECT max(model_version) FROM risk_scores").fetchone()[0]
    return {
        "data_as_of": data_as_of(conn),
        "files": conn.execute("SELECT count(*) FROM edi_files").fetchone()[0],
        "containers": conn.execute("SELECT count(*) FROM containers").fetchone()[0],
        "issues_total": counts["total"], "issues_errors": counts["errors"],
        "issues_warnings": counts["warnings"],
        "risk_scores": conn.execute("SELECT count(*) FROM risk_scores").fetchone()[0],
        "drafts_by_status": drafts, "model_version": version, "llm_configured": llm_configured,
    }
