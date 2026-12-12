"""Approvals page: test-email box and the review queue.

Everything that came from a customer email or the language model is shown as PLAIN TEXT
(st.text / st.json / text areas), never as markdown or HTML.
"""

import pandas as pd
import streamlit as st

from ui import common

client = common.get_client()
common.header("Approvals", "Review what the agent wrote. A person decides; nothing is ever sent.")

if "flash" in st.session_state:
    kind, text = st.session_state.pop("flash")
    (st.success if kind == "ok" else st.error)(text)

# ----------------------------------------------------------------------------- test email box
st.subheader("Try a customer email")
st.text("The agent reads it, looks up the facts and writes a draft for a person to review. "
        "Nothing is sent. A run usually takes under a minute.")
with st.form("email_form"):
    email = st.text_area("Customer email (plain text)", height=110, max_chars=5000)
    run = st.form_submit_button("Run agent", type="primary")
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
                                                   "Choose Processing in the list and refresh.")
            else:
                st.session_state["flash"] = ("ok", f"Draft #{started['id']} is ready: "
                                                   f"{detail['status']}.")
            st.rerun()

# ----------------------------------------------------------------------------- the queue
tabs = {"Needs a person": ["needs_human"], "Waiting for review": ["pending"],
        "Processing": ["processing"], "Decided": ["approved", "edited", "rejected"]}
lists, meta_time = {}, None
for title, statuses in tabs.items():
    items = []
    for status in statuses:
        res = common.call(client.approvals, status=status, limit=100)
        items += res["items"]
        meta_time = res["data_as_of"]
    lists[title] = sorted(items, key=lambda i: i["id"], reverse=True)


def label(item) -> str:
    boxes = ", ".join(item["container_nos"]) or "no container"
    return f"#{item['id']} | {item['trigger'].replace('_', ' ')} | {boxes}"


def num2(value) -> str:
    return f"{float(value):.2f}" if value is not None else "n/a"


def show_reviewer_only(detail) -> None:
    risk = detail["review"].get("risk") or {}
    with st.expander("Reviewer only: risk score and reasons"):
        st.text("For the team. Do not put the score in a customer reply.")
        if not risk:
            st.text("No risk score for the containers in this item.")
        for no, info in risk.items():
            st.text(f"{no}: score {num2(info['score'])} (usual rate {num2(info['base_rate'])}), "
                    f"band: {info['band'] or 'none'}")
            if info["top_reasons"]:
                reasons = pd.DataFrame(info["top_reasons"])
                reasons["value"] = reasons["value"].astype(str)  # mixed types break the table
                st.dataframe(reasons, hide_index=True)


def conf_text(detail) -> str:
    """The draft's confidence, else the stored intent confidence, else 'not set'."""
    if detail["confidence"] is not None:
        return f"{detail['confidence']}"
    stored = (detail.get("review") or {}).get("intent_confidence")
    return f"{stored} (intent)" if stored is not None else "not set"


def show_timeline(no: str, tl) -> None:
    st.text(f"{no}")
    if not tl or not tl.get("found"):
        st.text("Container not found in the loaded data.")
        return
    st.table(pd.DataFrame([{
        "State": tl["state"], "Direction": tl["direction"],
        "Start": common.nice_time(tl.get("dwell_start")),
        "End": common.nice_time(tl.get("dwell_end")),
        "Ongoing": "yes" if tl.get("ongoing") else "no"}]).set_index("State"))
    if tl.get("events"):
        st.table(pd.DataFrame([{"Time": common.nice_time(e["timestamp"]),
                                "Event": e["event_type"]} for e in tl["events"]]
                              ).set_index("Time"))


def show_checks(review: dict) -> None:
    """The safety checks as plain sentences: all passed, or one bullet per problem."""
    problems = []
    check = review.get("check")
    if check is not None:
        problems += [str(p) for p in check.get("problems") or []]
    elif review.get("halt_detail"):
        problems.append(str(review["halt_detail"]))  # stopped before the draft check ran
    if review.get("flags"):
        problems.append("The email scan flagged: " + ", ".join(str(f) for f in review["flags"]))
    if review.get("rejected_candidates"):
        found = ", ".join(str(c["text"] if isinstance(c, dict) else c)
                          for c in review["rejected_candidates"])
        problems.append(f"Container numbers that failed validation: {found}")
    if problems:
        st.text("Problems found:")
        for problem in problems:
            st.text(f"\u2022 {problem}")
    elif check is None:
        st.text("No draft check was run for this item.")
    else:
        st.text("All checks passed")


def show_evidence(detail) -> None:
    review = detail["review"]
    with st.expander("Timeline", expanded=detail["status"] == "needs_human"):
        timelines = {no: r.get("timeline") for no, r in (review.get("tool_results") or {}).items()}
        if not any(timelines.values()):
            st.text("No timeline was stored for this item.")
        for no, tl in timelines.items():
            show_timeline(no, tl)
    with st.expander("Checks"):
        steps = review.get("path_steps") or []
        if steps:
            st.text("Steps: " + " > ".join(
                f"{s['node']} (skipped)" if s["skipped"] else s["node"] for s in steps))
        st.text(f"Intent confidence: {conf_text(detail)}")
        show_checks(review)
        if review.get("kb_sources"):
            st.text("Rule documents used: " + ", ".join(review["kb_sources"]))
        if review.get("kb_error"):
            st.text(f"Rule search problem: {review['kb_error']}")
    with st.expander("Technical details"):
        st.json({"tool_results": review.get("tool_results"), "facts": review.get("facts"),
                 "path": review.get("path")}, expanded=False)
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
    status = detail["status"]
    st.subheader(f"Draft #{detail['id']}")
    common.status_badge(status)
    if detail["route_reason_text"] and status in ("needs_human", "pending"):
        why = detail["route_reason_text"]
        extra = (detail.get("review") or {}).get("halt_detail")
        if extra:
            why += f" Details: {extra[0].upper() + extra[1:]}."
        st.error(f"Why it needs a person: {why}"
                 + (" A person must answer this one." if status == "needs_human" else ""))
    elif detail["route_reason_text"]:
        st.text(f"Reason: {detail['route_reason_text']}")
    st.text(f"Created {common.nice_time(detail['created_at'])} | trigger: {detail['trigger']} | "
            f"intent: {detail['intent'] or '-'} | confidence: {conf_text(detail)} | "
            f"containers: {', '.join(detail['container_nos']) or '-'}")

    left, right = st.columns(2)
    with left.container(border=True):
        st.markdown("**Customer email** (plain text)")
        st.text(detail["email_text"] or "(no email: this was a risk alert)")
    with right.container(border=True):
        st.markdown("**Draft reply**")
        if detail["blocked_draft"]:
            st.error("This draft was BLOCKED by a safety check. It is shown for review only.")
        if detail["draft_text"]:
            st.text(detail["draft_text"])
        else:
            st.warning("No draft was written. A person must write the reply or reject this item.")
    show_evidence(detail)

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
    with st.container(border=True):
        st.subheader("Your decision")
        note = st.text_input("Reviewer note", key=f"note_{key}", max_chars=1000)
        start = "" if detail["blocked_draft"] else detail["draft_text"]
        edited = st.text_area("Edited reply (for Edit)", value=start, key=f"edit_{key}",
                              height=160, max_chars=5000)
        a, e, r = st.columns(3)
        if status == "pending" and a.button("Approve", key=f"approve_{key}", type="primary",
                                            icon=":material/check:", width="stretch"):
            decide(detail, "approve", note)
        if e.button("Edit and approve", key=f"edit_btn_{key}", icon=":material/edit:",
                    width="stretch"):
            decide(detail, "edit", note, edited)
        if r.button("Reject", key=f"reject_{key}", icon=":material/close:", width="stretch"):
            decide(detail, "reject", note)


list_col, detail_col = st.columns([1, 2.4], gap="large")
with list_col:
    head_l, refresh = st.columns([3, 2])
    head_l.subheader("Queue")
    if refresh.button("Refresh", icon=":material/refresh:"):
        st.rerun()
    view = st.radio("Show", list(tabs), key="queue_view",
                    format_func=lambda t: f"{t} ({len(lists[t])})")
    items = lists[view]
    chosen = None
    if items:
        chosen = st.radio(f"{view}: choose an item", items, format_func=label,
                          key=f"pick_{view}")
    else:
        st.info(f"Nothing in {view}.")
with detail_col:
    if chosen is not None:
        show_detail(chosen["id"])
    else:
        st.info("Choose an item on the left to see it here.")
common.footer(meta_time)
