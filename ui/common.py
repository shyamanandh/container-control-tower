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


def as_of_banner(data_as_of) -> None:
    if data_as_of:
        st.caption(f"Data as of {nice_time(data_as_of)}, demo snapshot")
    else:
        st.caption("Data as of: no data loaded yet, demo snapshot")


def wait_for_run(client, draft_id: int) -> dict:
    """Poll one draft until it is no longer 'processing' (or we give up waiting)."""
    started = time.monotonic()
    with st.status(f"The agent is working on draft #{draft_id} (this can take up to a minute)...",
                   expanded=True) as box:
        while True:
            detail, problem = try_call(client.approval, draft_id)
            if problem:
                box.update(label=problem, state="error")
                return {"status": "unknown", "id": draft_id}
            if detail["status"] != "processing":
                box.update(label=f"Draft #{draft_id} is ready ({detail['status']}).",
                           state="complete", expanded=False)
                return detail
            if time.monotonic() - started > POLL_LIMIT_SECONDS:
                box.update(label="Still working. Open the Processing tab and refresh later.",
                           state="running")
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
