"""Container Control Tower: start with  python -m streamlit run ui/app.py"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # so `import ui` works

import streamlit as st  # noqa: E402

st.set_page_config(page_title="Container Control Tower", layout="wide")
pages = [
    st.Page("views/overview.py", title="Overview", default=True),
    st.Page("views/issues.py", title="Issues"),
    st.Page("views/risk.py", title="Risk"),
    st.Page("views/approvals.py", title="Approvals"),
]
st.sidebar.title("Container Control Tower")
st.sidebar.caption("Sample data and a sample free-time policy. Nothing is ever sent.")
st.navigation(pages).run()
