"""Issues page: validation problems found in the loaded EDI files, plus the upload box."""

import pandas as pd
import streamlit as st

from ui import common

RULE_MEANING = {
    "R1": "Container number is not valid (wrong shape or wrong check digit).",
    "R2": "Weight is missing or outside the allowed range.",
    "R3": "Size/type code is not a valid ISO code.",
    "R4": "The same container appears twice in one message.",
    "R5": "Export container is on the load list but has no gate-in.",
    "R7": "Export container was gated in but not loaded after the vessel left.",
    "PARSE": "The file could not be read, so none of its rows were loaded.",
}
SEVERITY_STYLE = {"error": "background-color: #FDE2E1; color: #9B1C1C; font-weight: 600",
                  "warning": "background-color: #FEF3C7; color: #92400E; font-weight: 600"}

client = common.get_client()
common.header("Issues", "Data errors the rules found in the loaded EDI files.")

top = common.call(client.issues, limit=1)  # whole-table counts (they ignore the filters)
counts = top["counts"]
a, b, c = st.columns(3)
a.metric("Issues", counts["total"])
b.metric("Errors", counts["errors"])
c.metric("Warnings", counts["warnings"])  # a real count of severity = 'warning'

if counts["by_rule"]:
    st.subheader("Issues by rule")
    by_rule = pd.DataFrame({"Issues": counts["by_rule"]}).sort_index()
    st.bar_chart(by_rule, color="#0B6E99", horizontal=False)

st.subheader("Upload EDI files")
limits = common.call(client.meta)
st.text(f"Each file can be at most {common.size_in_words(limits['max_upload_bytes'])}, and up to "
        f"{limits['max_upload_files']} files at a time. For a whole folder use the bulk loader: "
        "python -m core.loader --dir <folder>")
with st.form("upload_form", clear_on_submit=False):
    files = st.file_uploader("EDI files (.edi)", type=["edi"], accept_multiple_files=True)
    replace = st.checkbox("Replace files that are already loaded under the same name")
    go = st.form_submit_button("Upload", type="primary")
if go:
    if not files:
        st.warning("Choose at least one .edi file first.")
    else:
        report = common.call(client.upload, [(f.name, f.getvalue()) for f in files], replace)
        common.show_upload_report(report)
        st.session_state["issues_page"] = 1

st.subheader("Filter")
f1, f2, f3, f4 = st.columns(4)
rules = f1.multiselect("Rule", sorted(counts["by_rule"]))
severity = f2.selectbox("Severity", ["any", "error", "warning"])
container = f3.text_input("Container starts with", max_chars=11)
source = f4.text_input("File name contains", max_chars=100)
size = st.selectbox("Rows per page", [25, 50, 100], index=1)
page = st.number_input("Page", min_value=1, value=1, step=1, key="issues_page")

result = common.call(
    client.issues, rule=rules or None, severity=None if severity == "any" else severity,
    container=container.strip() or None, source_file=source.strip() or None,
    limit=size, offset=(int(page) - 1) * size)
pages_total = max(1, -(-result["matching"] // size))
st.text(f"{common.plural(result['matching'], 'matching issue')}. "
        f"Page {int(page)} of {pages_total}. Click a row to see its details.")
if result["items"]:
    frame = pd.DataFrame(result["items"]).rename(columns={
        "id": "ID", "rule_id": "Rule", "severity": "Severity", "container_no": "Container",
        "message": "Message", "source_file": "File"})
    styled = frame.style.map(lambda v: SEVERITY_STYLE.get(v, ""), subset=["Severity"])
    picked = st.dataframe(styled, hide_index=True, width="stretch", key="issues_table",
                          on_select="rerun", selection_mode="single-row")
    rows = picked.selection.rows if picked is not None else []
    if rows and rows[0] < len(frame):
        issue = result["items"][rows[0]]
        with st.container(border=True):
            st.subheader(f"Issue #{issue['id']}")
            st.badge(issue["severity"], color="red" if issue["severity"] == "error" else "orange")
            st.text(f"Rule {issue['rule_id']}: "
                    f"{RULE_MEANING.get(issue['rule_id'], 'no description')}")
            st.text(f"Container: {issue['container_no'] or '-'}")
            st.text(f"File: {issue['source_file'] or '-'}")
            st.text(f"Message: {issue['message']}")
else:
    st.info("No issues match.")
common.footer(top["data_as_of"])
