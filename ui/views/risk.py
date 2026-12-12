"""Risk page: import containers still in the yard, with a plain-language risk band."""

import pandas as pd
import streamlit as st

from ui import common

BAND_ORDER = {"higher than usual": 0, "about usual": 1, "lower than usual": 2}

client = common.get_client()
st.title("Risk")
st.text("The band compares each container with the usual rate in the training data. The model "
        "is a weak signal and is for the team only: never quote it to a customer.")

f1, f2, f3 = st.columns(3)
band = f1.selectbox("Band", ["any", "higher than usual", "about usual", "lower than usual"])
customer = f2.text_input("Customer starts with", max_chars=80)
container = f3.text_input("Container starts with", max_chars=11)
show_past = st.checkbox("Show containers already past free time")
result = common.call(
    client.risk, band=None if band == "any" else band, customer=customer.strip() or None,
    container=container.strip() or None, limit=200)
common.as_of_banner(result["data_as_of"])

within = [i for i in result["items"] if i["band"]]  # still within free time
past = [i for i in result["items"] if not i["band"]]
within.sort(key=lambda i: (BAND_ORDER.get(i["band"], 3), -i["score"], i["container_no"]))
shown = within + (past if show_past else [])
hidden = 0 if show_past else len(past)
st.text(f"{len(within)} container(s) still within free time"
        + (f"; {hidden} already past free time are hidden." if hidden else "."))


def reasons_text(item) -> str:
    """Top 3 reasons in full: 'customer: Lumen Electronics, moment_hour: 19, ...'."""
    return ", ".join(f"{r['feature']}: {r['value']}" for r in item["top_reasons"][:3]) or "-"


def band_text(item) -> str:
    if item["band"]:
        return item["band"]
    since = item["free_time_ended_on"]
    return f"already past free time since {since}" if since else "already past free time"


if not shown:
    st.info("No containers match.")
else:
    frame = pd.DataFrame([{
        "Container": i["container_no"], "Customer": i["customer"] or "-",
        "Vessel": i["vessel_id"] or "-", "Type": i["iso_type"] or "-",
        "Band": band_text(i), "Top reasons": reasons_text(i)} for i in shown])
    st.table(frame.set_index("Container"))  # a table wraps long text, so nothing is cut off

st.subheader("Draft a risk alert")
st.text("Writes a draft for a person to review on the Approvals page. Nothing is sent. "
        "Only containers still within free time are listed.")
if within:
    choice = st.selectbox("Container", [i["container_no"] for i in within], key="alert_container")
    if st.button("Draft alert"):
        started, problem = common.try_call(client.submit_risk_alert, choice)
        if problem:
            st.error(problem)  # directly under the button
        else:
            detail = common.wait_for_run(client, started["id"])
            if detail["status"] == "processing":
                st.warning(f"Draft #{started['id']} is still processing. Check the Approvals page.")
            elif detail["status"] == "unknown":
                st.error(f"Could not read draft #{started['id']}.")
            else:
                st.success(f"Draft #{started['id']} is ready ({detail['status']}). "
                           "Open the Approvals page to review it.")
else:
    st.info("No container within free time to draft an alert for.")
