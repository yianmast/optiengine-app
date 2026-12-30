from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pandas as pd
import streamlit as st

from optiengine.candidates import Override
from optiengine.config import SERVICES, RunInputs
from optiengine.data import REQUIRED, read_orders, validate_orders
from optiengine.engine import run_plan
from optiengine.report import result_to_dict, snapshot, used_miles
from ui.common import (describe, get_roads, get_settings, get_store, rule_form, run_rule_list, run_rules,
                       show_flash, version)
from ui.results import grid, show_results

SAMPLES = Path(__file__).resolve().parents[1] / "sample_orders"
SAMPLE_FILES = {
    "Sample 1: week of January 18, 2027": "orders_week_1_2027-01-18.csv",
    "Sample 2: week of January 25, 2027": "orders_week_2_2027-01-25.csv",
    "Sample 3: week of February 1, 2027": "orders_week_3_2027-02-01.csv",
    "Sample 4: pool points, week of January 25, 2027": "orders_pool_demo_2027-01-25.csv",
    "Sample 5: a bit of everything, week of February 8, 2027": "orders_mixed_1_2027-02-08.csv",
    "Sample 6: a bit of everything, week of February 15, 2027": "orders_mixed_2_2027-02-15.csv",
    "Sample 7: a bit of everything, week of February 22, 2027": "orders_mixed_3_2027-02-22.csv",
}

store = get_store()
show_flash()
st.title("Load plan")


def use_orders(name: str, raw: pd.DataFrame, digest: str, save: bool) -> None:
    """Switch to an order file. Run-only choices belong to one file, so they reset."""
    if st.session_state.get("orders_digest") == digest:
        return
    if save:
        rows = raw.astype(object).where(raw.notna(), None).to_dict("records")
        store.add_document("order_files", name, {"rows": rows, "digest": digest})
    st.session_state.update(orders=raw, orders_name=name, orders_digest=digest, plan=None,
                            run_rules={"restrictions": [], "delivery_rules": []})
    version("overrides", bump=True)


DEMO_SAMPLE = "Sample 5: a bit of everything, week of February 8, 2027"
DEMO_RULES = {
    "delivery_rules": [
        {"scope": "account", "scope_value": "Customer ABQ", "rule": "strict"},
        {"scope": "account", "scope_value": "Customer ZJ", "rule": "strict"}],
    "restrictions": [
        {"scope": "account", "scope_value": "Customer LQ", "effect": "deny", "carrier_id": "CARR_C",
         "service": "*"},
        {"scope": "account", "scope_value": "Customer BH", "effect": "deny", "carrier_id": "TL_APEX",
         "service": "*"}],
}


def start_demo() -> None:
    """Fill in the form as a planner would, then run. The rules apply to this run only."""
    name = SAMPLE_FILES[DEMO_SAMPLE]
    use_orders(name, read_orders(SAMPLES / name), name, save=False)
    version("overrides", bump=True)
    st.session_state.update(zone="Zone 1", tl_fuel=0.5, ltl_fuel=25.0, source="Sample orders",
                            sample=DEMO_SAMPLE, run_now=True, demo=True, plan=None,
                            run_rules={k: [dict(r) for r in v] for k, v in DEMO_RULES.items()})


intro = st.empty()
if not st.session_state.get("plan"):
    with intro.container(border=True):
        left, right = st.columns([4, 1], vertical_alignment="center")
        left.markdown("**New here?** Plan a sample week in one click: 51 orders to the western US, two accounts "
                      "with strict delivery dates and two that refuse a carrier.")
        right.button("Try the demo", type="primary", on_click=start_demo, width="stretch")

# ---------- 1. inputs ----------
zones = store.table("shipping_zones").groupby("zone")["state"].apply(", ".join)
with st.container(border=True):
    a, b, c = st.columns(3)
    zone = a.selectbox("Shipping zone", list(zones.index), index=None, placeholder="Choose a zone",
                       key="zone")
    tl_fuel = b.number_input("TL fuel ($ per mile)", min_value=0.0, value=None, step=0.01,
                             format="%.2f", placeholder="Required", key="tl_fuel")
    ltl_fuel = c.number_input("LTL fuel (% of linehaul)", min_value=0.0, value=None, step=0.1,
                              format="%.2f", placeholder="Required", key="ltl_fuel")
    if zone:
        st.caption(f"{zone}: {zones[zone]}")

    source = st.radio("Orders", ["Upload a file", "Saved file", "Sample orders"], horizontal=True,
                      key="source")
    try:
        if source == "Upload a file":
            up = st.file_uploader("Order file (CSV or Excel)", type=["csv", "xlsx"],
                                  help="Columns: OrderID, Dest Zip, Pallets, Weight, ShipDate, "
                                       "PreferedDelivery, Account, Customer")
            if up:
                digest = hashlib.sha256(up.getvalue()).hexdigest()
                use_orders(up.name, read_orders(up, up.name), digest, save=True)
        elif source == "Saved file":
            files = store.list_documents("order_files")
            if not files:
                st.info("No saved files yet. Files you upload are saved here for later runs.")
            chosen = st.selectbox("Saved order file", files, index=None, key="saved_file",
                                  placeholder="Choose a file", disabled=not files,
                                  format_func=lambda f: f"{f['name']} ({f['created_at'][:16]})")
            if chosen:
                doc = store.document("order_files", chosen["id"])
                use_orders(chosen["name"], pd.DataFrame(doc["rows"], columns=REQUIRED),
                           doc["digest"], save=False)
        else:
            name = SAMPLE_FILES[st.selectbox("Sample", list(SAMPLE_FILES), key="sample")]
            use_orders(name, read_orders(SAMPLES / name), name, save=False)
    except ValueError as e:
        st.error(str(e))

raw = st.session_state.get("orders")
if raw is None:
    st.info("Choose a zone, enter both fuel costs and add an order file to start.")
    st.stop()

# ---------- 2. checks ----------
st.write(f"**{st.session_state['orders_name']}** · {len(raw)} orders")
if not zone:
    st.info("Choose a shipping zone to check these orders.")
    st.stop()

data = store.dataset()
checked = validate_orders(raw, data, zone)
if len(checked.new_customers):
    store.upsert("customers", checked.new_customers.assign(confirmed=False))
    version("customers", bump=True)
    data = store.dataset()
st.caption(f"{len(checked.orders)} ready to plan in {zone} · {len(checked.other_zones)} in other "
           f"zones · {len(checked.rejected)} with errors")
if len(checked.rejected):
    with st.expander(f"{len(checked.rejected)} order(s) with errors will not be planned",
                     expanded=True):
        grid(checked.rejected)
if checked.warnings:
    with st.expander(f"{len(checked.warnings)} warning(s)"):
        for w in checked.warnings:
            st.write(w)

# ---------- 3. this run only ----------
with st.expander("Constraints for this run only"):
    st.markdown("**Specific orders**")
    st.caption("Force a service, or a strict or flexible delivery date, for single orders. "
               "FTL can be forced at any size. LTL and PTL still follow the pallet bands.")
    edited = st.data_editor(
        pd.DataFrame({"Order": pd.Series(dtype="str"), "Service": pd.Series(dtype="str"),
                      "Delivery date": pd.Series(dtype="str")}),
        num_rows="dynamic", width="stretch", key=f"overrides_{version('overrides')}",
        column_config={
            "Order": st.column_config.SelectboxColumn(
                options=[o.order_id for o in checked.orders], required=True),
            "Service": st.column_config.SelectboxColumn(options=SERVICES),
            "Delivery date": st.column_config.SelectboxColumn(options=["Strict", "Flexible"])})
    st.markdown("**Accounts, locations and carriers**")
    run_rule_list("plan")
    rule_form(store, "plan_rule", default_run_only=True)

overrides = {}
for row in edited.dropna(subset=["Order"]).to_dict("records"):
    date_rule = row["Delivery date"]
    overrides[row["Order"]] = Override(
        service=row["Service"] if pd.notna(row["Service"]) and row["Service"] else None,
        strict=None if pd.isna(date_rule) or not date_rule else date_rule == "Strict")

# ---------- 4. run ----------
ready = tl_fuel is not None and ltl_fuel is not None
if not ready:
    st.info("Enter both fuel costs to run the plan.")
run_now = st.session_state.pop("run_now", False)
clicked = st.button("Optimize", type="primary", disabled=not ready or not checked.orders)
if clicked:
    st.session_state["demo"] = False
if clicked or run_now:
    settings = get_settings(store)
    rules = {t: store.table(t).to_dict("records") + run_rules()[t]
             for t in ("restrictions", "delivery_rules")}
    roads = get_roads(store)
    inputs = {"zone": zone, "tl_fuel_per_mile": tl_fuel, "ltl_fuel_pct": ltl_fuel}
    try:
        with st.spinner("Finding the cheapest plan…"):
            result = run_plan(raw, data, RunInputs(**inputs), settings, overrides=overrides,
                              restrictions=rules["restrictions"],
                              delivery_rules=rules["delivery_rules"], roads=roads)
    except RuntimeError as e:
        st.error(str(e))
        st.stop()
    content = {
        "inputs": inputs, "settings": settings.to_dict(), "rules": rules,
        "overrides": {k: vars(v) for k, v in overrides.items()},
        "orders": raw.astype(object).where(raw.notna(), None).to_dict("records"),
        "reference": snapshot(data, raw),
        "road_miles": used_miles(roads, sorted({o.zip for o in checked.orders}), settings.origin_zip)}
    name = f"{zone} · {st.session_state['orders_name']}"
    run_id = None
    if run_now:
        # Visitors run the same demo again and again: keep one copy unless its inputs changed.
        mark = hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()[:8]
        name = f"Demo {mark} · {name}"
        run_id = next((d["id"] for d in store.list_documents("runs") if d["name"].endswith(name)), None)
    if run_id is None:
        run_id = store.add_document("runs", name, content | {"result": result_to_dict(result)})
    st.session_state.update(plan=(result, inputs, {"id": run_id, "name": name}), last_run=run_id)
    intro.empty()

# ---------- 5. results ----------
if st.session_state.get("plan"):
    result, inputs, run = st.session_state["plan"]
    st.divider()
    if st.session_state.get("demo"):
        with st.container(border=True):
            st.markdown("**Demo plan.** Fuel prices are examples. These rules were applied:")
            st.markdown("\n".join(f"- {describe(r)}" for rows in DEMO_RULES.values() for r in rows))
            c = st.columns(3)
            c[0].markdown("See the **Map** and **Why this plan** tabs below.")
            c[1].page_link("ui/sensitivity.py", label="See what those rules cost", icon=":material/insights:")
            c[2].page_link("ui/about.py", label="See how the model works", icon=":material/menu_book:")
    waiting = int((~store.table("customers")["confirmed"]).sum())
    if waiting:
        st.info(f"{waiting} new customer location(s) were added from order files. "
                "Confirm them under Constraints, Customers.")
    show_results(result, inputs, "plan", run)
