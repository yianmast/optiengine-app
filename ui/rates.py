from __future__ import annotations

import pandas as pd
import streamlit as st

from optiengine.data import KEYS, TABLES, clean_table
from ui.common import get_store, save, show_flash, table_editor

store = get_store()
show_flash()
st.title("Rates and network")

if store.persistent and store.is_empty():
    st.warning("The database is empty. Load the sample data to start.")
    if st.button("Load sample data", type="primary"):
        bar = st.progress(0.0)
        store.seed(lambda done, name: bar.progress(done, f"Loading {name.replace('_', ' ')}…"))
        st.rerun()
    st.stop()

NAMES = {"tl_lane_rates": "TL lane rates", "ltl_base_rates": "LTL base rates",
         "carrier_contracts": "Carrier contracts", "transit_times": "Transit times",
         "shipping_zones": "Shipping zones"}
NOTES = {
    "tl_lane_rates": "Linehaul rate per mile by carrier. Fuel is entered for each run.",
    "ltl_base_rates": "Rate per 100 lb by weight break, before the carrier discount.",
    "carrier_contracts": "Discount is a fraction (0.72 = 72%). A class ceiling of 0 means no cap.",
    "transit_times": "Calendar days from the origin. PTL and FTL use the TL rows.",
    "shipping_zones": "Each state belongs to one zone.",
}
name = st.segmented_control("Table", list(NAMES), default="tl_lane_rates",
                            format_func=NAMES.get, required=True)
st.caption(NOTES[name])
df = store.table(name)

view, rest = df, None
if "dest_zip3" in df:
    zip3 = st.text_input("Destination ZIP, first 3 digits", max_chars=3,
                         placeholder="Enter 3 digits to edit rows, for example 606").strip()
    if len(zip3) == 3:
        view, rest = df[df["dest_zip3"] == zip3], df[df["dest_zip3"] != zip3]
    else:
        st.dataframe(df, width="stretch", hide_index=True, height=360)
        st.caption(f"{len(df):,} rows")
        view = None
if view is not None:
    table_editor(store, name, view.reset_index(drop=True), rest)

st.subheader("Upload a file")
st.caption("Columns: " + ", ".join(TABLES[name]))
up = st.file_uploader("CSV or Excel", type=["csv", "xlsx"], key=f"upload_{name}")
if up:
    try:
        new = pd.read_excel(up, dtype=str) if up.name.endswith("xlsx") else pd.read_csv(up, dtype=str)
        new = clean_table(name, new)
    except ValueError as e:
        st.error(str(e))
    else:
        mode = st.radio("What should the file do?",
                        ["Add new rows and update matching ones", "Replace the whole table"])
        replace = mode.startswith("Replace")
        if replace:
            st.warning(f"This removes any of the {len(df):,} current rows that are not in the file.")
        st.dataframe(new.head(20), width="stretch", hide_index=True)
        if st.button(f"Save {len(new):,} rows", type="primary"):
            full = new if replace else pd.concat([df, new]).drop_duplicates(KEYS[name], keep="last")
            save(store, name, full, f"{NAMES[name]} updated")
