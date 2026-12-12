"""Small helpers shared by the pages."""

from __future__ import annotations

import time
from datetime import datetime

import streamlit as st

from ui.client import ApiClient, ApiError, ApiUnreachable

POLL_SECONDS = 2.0  # how often a running agent job is checked
POLL_LIMIT_SECONDS = 150.0  # stop waiting after this long (the server has its own timeout)


def get_client():
    """The API client. Tests put a fake one in session_state['_client']."""
    if "_client" in st.session_state:
        return st.session_state["_client"]
    if "_real_client" not in st.session_state:
        st.session_state["_real_client"] = ApiClient()
    return st.session_state["_real_client"]


def call(fn, *args, **kwargs):
    """Run an API call. Shows a clear message and stops the page if it cannot be completed."""
    try:
        return fn(*args, **kwargs)
    except ApiUnreachable:
        st.error("API not reachable. Start it in another PowerShell window with: "
                 ".venv\\Scripts\\python -m api")
        st.stop()
    except ApiError as exc:
        st.error(f"The API said: {exc.message} (status {exc.status})")
        st.stop()


def try_call(fn, *args, **kwargs):
    """Like call() but returns (result, None) or (None, message) so a page can carry on."""
    try:
        return fn(*args, **kwargs), None
    except ApiUnreachable:
        return None, "API not reachable. Start it with: .venv\\Scripts\\python -m api"
    except ApiError as exc:
        return None, f"The API said: {exc.message} (status {exc.status})"


def nice_time(value) -> str:
    if not value:
        return "-"
    try:
        return datetime.fromisoformat(str(value)).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return str(value)


def size_in_words(n_bytes: int) -> str:
    return f"{n_bytes / 1_048_576:g} MB" if n_bytes >= 1_048_576 else f"{n_bytes // 1024} KB"


def plural(n: int, word: str) -> str:
    """'1 free day', '2 free days'. The word is the singular form; an 's' is added unless n is 1."""
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


# The ONLY place HTML is allowed: one fixed style block with no data in it (a test checks that
# every unsafe_allow_html call in ui/ is a plain string literal).
def inject_css() -> None:
    st.markdown(
        "<style>"
        ".block-container {padding-top: 2.2rem; max-width: 1400px;}"
        "div[data-testid='stMetric'] {background: #F1F5F9; border-radius: 8px; "
        "padding: 14px 18px;}"
        "div.stButton > button, div[data-testid='stFormSubmitButton'] > button "
        "{min-height: 3rem; font-size: 1.05rem; font-weight: 600;}"
        "section[data-testid='stSidebar'] {border-right: 1px solid #E2E8F0;}"
        "</style>",
        unsafe_allow_html=True)


def header(title: str, intro: str | None = None) -> None:
    inject_css()
    st.title(title)
    if intro:
        st.caption(intro)


def footer(data_as_of) -> None:
    """The line at the bottom of every page."""
    when = nice_time(data_as_of) if data_as_of else "no data loaded yet"
    st.divider()
    st.caption("Synthetic data. Sample policy. Nothing is ever sent. "
               f"Data as of {when}, demo snapshot.")


STATUS_COLOURS = {"needs_human": "red", "pending": "orange", "processing": "blue",
                  "approved": "green", "edited": "green", "rejected": "gray"}
STATUS_WORDS = {"needs_human": "needs a person", "pending": "waiting for review",
                "processing": "processing", "approved": "approved", "edited": "edited",
                "rejected": "rejected"}


def status_badge(status: str) -> None:
    st.badge(STATUS_WORDS.get(status, status), color=STATUS_COLOURS.get(status, "gray"))


def wait_for_run(client, draft_id: int) -> dict:
    """Poll one draft until it is no longer 'processing' (or we give up waiting).

    Shows a spinner while it waits and nothing afterwards: the page shows the result once.
    """
    started = time.monotonic()
    with st.spinner(f"The agent is working on draft #{draft_id} (this can take up to a minute)..."):
        while True:
            detail, problem = try_call(client.approval, draft_id)
            if problem:
                return {"status": "unknown", "id": draft_id, "problem": problem}
            if detail["status"] != "processing":
                return detail
            if time.monotonic() - started > POLL_LIMIT_SECONDS:
                return detail
            time.sleep(POLL_SECONDS)


def show_upload_report(report: dict) -> None:
    """Show what the upload did, file by file. Refusals are red, with the API's reason."""
    for r in report["results"]:
        name, status, reason = r["filename"], r["status"], r.get("reason")
        if status == "conflict":
            st.error(f"{name}: a file with this name is already loaded, with different content. "
                     'To replace it, tick "Replace files that are already loaded under the same '
                     'name" and upload it again.')
        elif status == "rejected":
            st.error(f"{name}: rejected. {reason or ''}")
        elif status == "unchanged":
            st.info(f"{name}: unchanged (the same file is already loaded).")
        else:
            counts = ", ".join(f"{k}: {v}" for k, v in sorted(r["issues_by_rule"].items()))
            st.success(f"{name}: {status} ({r.get('events')} events, "
                       f"{r.get('containers')} containers). Issues from this file: "
                       f"{counts or 'none'}.")
    if report["applied"]:
        if not report["risk_refreshed"]:
            st.warning("The data was loaded but the risk scores could not be refreshed.")
        st.text(f"Data as of: {nice_time(report['data_as_of_before'])} -> "
                f"{nice_time(report['data_as_of_after'])}. Issues in total: "
                f"{report['issues_total']}.")
