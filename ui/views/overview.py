"""Overview page: four numbers and how the system works. Uses only the /meta endpoint."""

import streamlit as st

from ui import common

client = common.get_client()
common.header("Overview", "Where things stand right now, and how a case moves through the system.")

meta = common.call(client.meta)
by_status = meta.get("drafts_by_status") or {}

cards = st.columns(4)
with cards[0].container(border=True):
    st.metric("Issues found", meta["issues_total"])
    st.caption(f"{common.plural(meta['issues_errors'], 'error')}, "
               f"{common.plural(meta['issues_warnings'], 'warning')}. See the Issues page.")
with cards[1].container(border=True):
    st.metric("Imports still in the yard", meta["risk_scores"])
    st.caption("Each has a risk band. See the Risk page.")
with cards[2].container(border=True):
    st.metric("Drafts waiting for review", by_status.get("pending", 0))
    st.caption("A reply is written. A person approves, edits or rejects it.")
with cards[3].container(border=True):
    st.metric("Cases that need a person", by_status.get("needs_human", 0))
    st.caption("The agent stopped, so a person writes the answer.")

if not meta.get("llm_configured"):
    st.warning("The language model is not configured (no key or model name in .env). Emails "
               "still arrive, but each one goes to a person because no draft can be written.")

st.subheader("How it works")
steps = [
    ("1. Read", "EDI files from the terminal are parsed and loaded."),
    ("2. Check", "Plain rules find data errors. No language model is involved."),
    ("3. Work out", "Timelines, free time and storage charges are calculated in tested code."),
    ("4. Estimate", "A small model puts each import still in the yard in a risk band."),
    ("5. Reply", "The agent drafts an answer from those facts. A person approves it first."),
]
for column, (title, text) in zip(st.columns(5), steps, strict=True):
    with column.container(border=True):
        st.markdown(f"**{title}**")
        st.write(text)

st.caption("Customers' emails are untrusted text. Every number in a draft must come from a tool "
           "result, and no reply is ever sent to a customer.")
common.footer(meta["data_as_of"])
