"""Approvals page: test-email box and the review queue.

Everything that came from a customer email or the language model is shown as PLAIN TEXT
(st.text / st.json / text areas), never as markdown or HTML.
"""

import pandas as pd
import streamlit as st

from ui import common

client = common.get_client()
st.title("Approvals")

if "flash" in st.session_state:
    kind, text = st.session_state.pop("flash")
    (st.success if kind == "ok" else st.error)(text)

# ----------------------------------------------------------------------------- test email box
st.subheader("Try a customer email")
st.text("The agent reads it, looks up the facts and writes a draft for a person to review. "
        "Nothing is sent. A run takes 15 to 80 seconds.")
with st.form("email_form"):
    email = st.text_area("Customer email (plain text)", height=140, max_chars=5000)
    run = st.form_submit_button("Run agent")
if run:
    if not email.strip():
        st.warning("Type or paste an email first.")
    else:
        started, problem = common.try_call(client.submit_email, email)
        if problem:
            st.error(problem)
        else:
            detail = common.wait_for_run(client, started["id"])
            if detail["status"] in ("processing", "unknown"):
                st.session_state["flash"] = ("err", f"Draft #{started['id']} is not finished yet. "
                                                   "Check the Processing tab and refresh.")
            else:
                st.session_state["flash"] = ("ok", f"Draft #{started['id']} is ready: "
                                                   f"{detail['status']}.")
            st.rerun()

# ----------------------------------------------------------------------------- the queue
head, refresh = st.columns([6, 1])
if refresh.button("Refresh"):
    st.rerun()
tabs = {"Needs human": ["needs_human"], "Pending": ["pending"], "Processing": ["processing"],
        "Decided": ["approved", "edited", "rejected"]}
lists = {}
for title, statuses in tabs.items():
    items = []
    for status in statuses:
        res = common.call(client.approvals, status=status, limit=100)
        items += res["items"]
        meta_time = res["data_as_of"]
    lists[title] = sorted(items, key=lambda i: i["id"], reverse=True)
common.as_of_banner(meta_time)


def label(item) -> str:
    boxes = ", ".join(item["container_nos"]) or "no container"
    return f"#{item['id']} | {item['trigger']} | {boxes} | {item['status']}"


def show_reviewer_only(detail) -> None:
    risk = detail["review"].get("risk") or {}
    with st.expander("Reviewer only: risk score and reasons"):
        st.text("For the team. Do not put the score in a customer reply.")
        if not risk:
            st.text("No risk score for the containers in this item.")
        for no, info in risk.items():
            st.text(f"{no}: score {info['score']} (usual rate {info['base_rate']}), "
                    f"band: {info['band'] or 'none'}")
            if info["top_reasons"]:
                reasons = pd.DataFrame(info["top_reasons"])
                reasons["value"] = reasons["value"].astype(str)  # mixed types break the table
                st.dataframe(reasons, hide_index=True)


def show_evidence(detail) -> None:
    review = detail["review"]
    with st.expander("Timeline and tool results",
                     expanded=detail["status"] == "needs_human"):
        if review.get("tool_results"):
            st.json(review["tool_results"], expanded=False)
        else:
            st.text("No tool results were stored for this item.")
    with st.expander("Checks and agent notes"):
        st.json({k: review.get(k) for k in (
            "intent_confidence", "halt_detail", "check", "flags", "rejected_candidates",
            "kb_sources", "kb_error", "path")}, expanded=False)
    show_reviewer_only(detail)


def decide(detail, decision, note, edited=None) -> None:
    try:
        res = client.decide(detail["id"], decision, note, edited)
    except Exception as exc:  # noqa: BLE001 - shown to the reviewer, nothing is hidden
        from ui.client import ApiError, ApiUnreachable
        if isinstance(exc, ApiError):
            st.error(f"Could not {decision} draft #{detail['id']}: {exc.message}")
        elif isinstance(exc, ApiUnreachable):
            st.error("API not reachable. Start it with: .venv\\Scripts\\python -m api")
        else:
            raise
        return
    st.session_state["flash"] = ("ok", f"Draft #{detail['id']} is now {res['status']}.")
    st.rerun()


def show_detail(item_id: int) -> None:
    detail = common.call(client.approval, item_id)
    st.divider()
    st.subheader(f"Draft #{detail['id']}: {detail['status']}")
    if detail["route_reason_text"] and detail["status"] in ("needs_human", "pending"):
        st.error(f"Why it needs a person: {detail['route_reason_text']}")
    elif detail["route_reason_text"]:
        st.text(f"Reason: {detail['route_reason_text']}")
    st.text(f"Created {common.nice_time(detail['created_at'])} | trigger: {detail['trigger']} | "
            f"intent: {detail['intent'] or '-'} | confidence: {detail['confidence']} | "
            f"containers: {', '.join(detail['container_nos']) or '-'}")
    if detail["email_text"]:
        st.text("Customer email (plain text):")
        st.text(detail["email_text"])
    st.text("Draft reply:")
    if detail["blocked_draft"]:
        st.error("This draft was BLOCKED by a safety check. It is shown for review only.")
    if detail["draft_text"]:
        st.text(detail["draft_text"])
    else:
        st.warning("No draft was written. A person must write the reply or reject this item.")
    show_evidence(detail)

    status = detail["status"]
    if status in ("approved", "edited", "rejected"):
        st.text(f"Decided {common.nice_time(detail['decided_at'])}. Note: "
                f"{detail['reviewer_note'] or '-'}")
        if detail["final_text"]:
            st.text("Final text (logged as sent):")
            st.text(detail["final_text"])
        return
    if status == "processing":
        st.info("Still processing. Press Refresh in a moment.")
        return
    key = f"{detail['id']}"
    note = st.text_input("Reviewer note", key=f"note_{key}", max_chars=1000)
    start = "" if detail["blocked_draft"] else detail["draft_text"]
    edited = st.text_area("Edited reply (for Edit)", value=start, key=f"edit_{key}",
                          height=160, max_chars=5000)
    a, e, r = st.columns(3)
    if status == "pending" and a.button("Approve", key=f"approve_{key}"):
        decide(detail, "approve", note)
    if e.button("Edit and approve", key=f"edit_btn_{key}"):
        decide(detail, "edit", note, edited)
    if r.button("Reject", key=f"reject_{key}"):
        decide(detail, "reject", note)


for tab, (title, items) in zip(st.tabs([f"{t} ({len(lists[t])})" for t in tabs]),
                               lists.items(), strict=True):
    with tab:
        if not items:
            st.info(f"Nothing in {title}.")
            continue
        chosen = st.selectbox(f"{title}: choose an item", items, format_func=label,
                              key=f"pick_{title}")
        st.text(chosen["email_preview"] or "(no email: this was a risk alert)")
        show_detail(chosen["id"])
