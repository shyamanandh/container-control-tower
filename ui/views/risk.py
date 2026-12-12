"""Risk page: import containers still in the yard, with a plain-language risk band."""

import pandas as pd
import streamlit as st

from ui import common

client = common.get_client()
st.title("Risk")
st.text("The band compares each container with the usual rate in the training data. The model "
        "is a weak signal and is for the team only: never quote it to a customer.")

if "alert_msg" in st.session_state:
    kind, text = st.session_state.pop("alert_msg")
    (st.success if kind == "ok" else st.error)(text)

f1, f2, f3, f4 = st.columns(4)
band = f1.selectbox("Band", ["any", "higher than usual", "about usual", "lower than usual"])
customer = f2.text_input("Customer starts with", max_chars=80)
container = f3.text_input("Container starts with", max_chars=11)
min_score = f4.number_input("Minimum score", min_value=0.0, max_value=1.0, value=0.0, step=0.05)
result = common.call(
    client.risk, band=None if band == "any" else band, customer=customer.strip() or None,
    container=container.strip() or None, min_score=min_score or None, limit=200)
common.as_of_banner(result["data_as_of"])
st.text(f"{result['matching']} scored container(s)"
        + (f", showing the first {len(result['items'])}." if result["matching"] > 200 else "."))
items = result["items"]
if not items:
    st.info("No scored containers match.")
    st.stop()


def reasons_text(item) -> str:
    return "; ".join(f"{r['feature']} = {r['value']} ({r['direction']})"
                     for r in item["top_reasons"][:3]) or "-"


rows = []
for i in items:
    rows.append({
        "Container": i["container_no"], "Customer": i["customer"] or "-",
        "Vessel": i["vessel_id"] or "-", "Type": i["iso_type"] or "-",
        "Band": i["band"] or "(none)", "Score": round(i["score"], 3),
        "Top reasons": reasons_text(i),
        "Note": i["note"] or ""})
st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")

st.subheader("Draft a risk alert")
st.text("Writes a draft for a person to review on the Approvals page. Nothing is sent.")
choice = st.selectbox("Container", [i["container_no"] for i in items], key="alert_container")
if st.button("Draft alert"):
    started, problem = common.try_call(client.submit_risk_alert, choice)
    if problem:
        st.error(problem)
    else:
        detail = common.wait_for_run(client, started["id"])
        if detail["status"] == "processing":
            msg = ("warn", f"Draft #{started['id']} is still processing.")
        elif detail["status"] == "unknown":
            msg = ("err", f"Could not read draft #{started['id']}.")
        else:
            msg = ("ok", f"Draft #{started['id']} is ready ({detail['status']}). "
                         "Open the Approvals page to review it.")
        st.session_state["alert_msg"] = ("ok" if msg[0] == "ok" else "err", msg[1])
        st.rerun()
