"""Issues page: validation problems found in the loaded EDI files, plus the upload box."""

import pandas as pd
import streamlit as st

from ui import common

client = common.get_client()
st.title("Issues")

top = common.call(client.issues, limit=1)  # whole-table counts (they ignore the filters)
common.as_of_banner(top["data_as_of"])
counts = top["counts"]
a, b, c = st.columns(3)
a.metric("Issues", counts["total"])
b.metric("Errors", counts["errors"])
c.metric("Warnings", counts["warnings"])  # a real count of severity = 'warning'
if counts["by_rule"]:
    st.text("By rule: " + ", ".join(f"{k} {v}" for k, v in sorted(counts["by_rule"].items())))

st.subheader("Upload EDI files")
limits = common.call(client.meta)
st.text(f"Each file can be at most {common.size_in_words(limits['max_upload_bytes'])}, and up to "
        f"{limits['max_upload_files']} files at a time. For a whole folder use the bulk loader: "
        "python -m core.loader --dir <folder>")
with st.form("upload_form", clear_on_submit=False):
    files = st.file_uploader("EDI files (.edi)", type=["edi"], accept_multiple_files=True)
    replace = st.checkbox("Replace files that are already loaded under the same name")
    go = st.form_submit_button("Upload")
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
st.text(f"{result['matching']} matching issue(s). Page {int(page)} of {pages_total}.")
if result["items"]:
    frame = pd.DataFrame(result["items"]).rename(columns={
        "id": "ID", "rule_id": "Rule", "severity": "Severity", "container_no": "Container",
        "message": "Message", "source_file": "File"})
    st.dataframe(frame, hide_index=True, width="stretch")
else:
    st.info("No issues match.")
