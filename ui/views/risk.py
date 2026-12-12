"""Risk page: import containers still in the yard, with a plain-language risk band."""

import pandas as pd
import streamlit as st

from ui import common

BAND_ORDER = {"higher than usual": 0, "about usual": 1, "lower than usual": 2}
BAND_COLOURS = {"higher than usual": "#C62828", "about usual": "#D9A400",
                "lower than usual": "#2E7D32", "past free time": "#7B8794"}
BAND_STYLE = {"higher than usual": "background-color: #FDE2E1; color: #9B1C1C; font-weight: 600",
              "about usual": "background-color: #FEF3C7; color: #92400E; font-weight: 600",
              "lower than usual": "background-color: #DCFCE7; color: #166534; font-weight: 600"}
PAST_STYLE = "background-color: #E5E7EB; color: #374151; font-weight: 600"

client = common.get_client()
common.header("Risk", "Imports still in the yard, by how likely they are to go over free time.")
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

within = [i for i in result["items"] if i["band"]]  # still within free time
past = [i for i in result["items"] if not i["band"]]
within.sort(key=lambda i: (BAND_ORDER.get(i["band"], 3), -i["score"], i["container_no"]))
shown = within + (past if show_past else [])
hidden = 0 if show_past else len(past)
st.text(f"{common.plural(len(within), 'container')} still within free time"
        + (f"; {hidden} already past free time are hidden." if hidden else "."))

st.subheader("Containers by band")
bands = [*BAND_COLOURS]
tally = {b: sum(1 for i in within if i["band"] == b) for b in bands[:3]}
tally["past free time"] = len(past)
st.bar_chart(pd.DataFrame({b: [tally[b] if b == x else 0 for x in bands] for b in bands},
                          index=bands), color=list(BAND_COLOURS.values()), stack=True)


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
    shades = frame.set_index("Container").style.map(
        lambda v: BAND_STYLE.get(v, PAST_STYLE if str(v).startswith("already past") else ""),
        subset=["Band"])
    st.subheader("Containers")
    st.table(shades)  # a table wraps long text, so nothing is cut off

st.subheader("Draft a risk alert")
st.text("Writes a draft for a person to review on the Approvals page. Nothing is sent. "
        "Only containers still within free time are listed.")
if within:
    choice = st.selectbox("Container", [i["container_no"] for i in within], key="alert_container")
    if st.button("Draft alert", type="primary"):
        started, problem = common.try_call(client.submit_risk_alert, choice)
        if problem:
            st.error(problem)  # directly under the button
        else:
            detail = common.wait_for_run(client, started["id"])
            if detail["status"] == "processing":
                st.warning(f"Draft #{started['id']} is still processing. Check the Approvals page.")
            elif detail["status"] == "unknown":
                st.error(f"Could not read draft #{started['id']}: {detail.get('problem', '')}")
            else:
                st.success(f"Draft #{started['id']} is ready ({detail['status']}). "
                           "Open the Approvals page to review it.")
else:
    st.info("No container within free time to draft an alert for.")
common.footer(result["data_as_of"])
