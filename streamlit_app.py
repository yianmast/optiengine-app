from pathlib import Path

import streamlit as st

from ui.common import get_store

ASSETS = Path(__file__).parent / "assets"
st.set_page_config(page_title="OptiEngine", page_icon=str(ASSETS / "icon.svg"), layout="wide")
st.logo(str(ASSETS / "logo.svg"), size="large")
st.html("""<style>
/* The page you are on, in the top bar */
[data-testid="stTopNavLink"][aria-current="page"] { background-color: #14532d; }
[data-testid="stTopNavLink"][aria-current="page"] * { color: #ffffff !important; }
</style>""")

plan = st.Page("ui/load_plan.py", title="Load plan", icon=":material/route:", default=True)
constraints = st.Page("ui/constraints.py", title="Constraints", icon=":material/rule:")
rates = st.Page("ui/rates.py", title="Rates and network", icon=":material/payments:")
saved = st.Page("ui/saved_plans.py", title="Saved plans", icon=":material/history:")

sensitivity = st.Page("ui/sensitivity.py", title="What could save more", icon=":material/insights:")
about = st.Page("ui/about.py", title="How it works", icon=":material/menu_book:")

store = get_store()
if store.persistent and store.is_empty():
    st.navigation([rates], position="top").run()  # first start: load the sample data
else:
    st.navigation([plan, sensitivity, constraints, rates, saved, about], position="top").run()
