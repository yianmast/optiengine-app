from __future__ import annotations

import streamlit as st

from optiengine.report import result_from_dict
from ui.common import describe, get_store
from ui.results import show_results

store = get_store()
st.title("Saved plans")
runs = store.list_documents("runs")
if not runs:
    st.info("Plans are saved here each time you optimize.")
    st.stop()
if not store.persistent:
    st.caption("No database is connected, so these plans last until you close this browser tab.")
run = st.selectbox("Plan", runs, format_func=lambda r: f"{r['created_at'][:16]} UTC · {r['name']}")
doc = store.document("runs", run["id"])
rules = [r for rows in doc["rules"].values() for r in rows]
with st.expander(f"Rules used ({len(rules)}) and order overrides ({len(doc['overrides'])})"):
    for r in rules:
        st.write(describe(r))
    for order, o in doc["overrides"].items():
        date_rule = {True: "strict date", False: "flexible date", None: None}[o["strict"]]
        st.write(f"{order}: " + ", ".join(x for x in (o["service"], date_rule) if x))
show_results(result_from_dict(doc["result"]), doc["inputs"], f"run_{run['id']}", run)
