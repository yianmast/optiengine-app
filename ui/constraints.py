from __future__ import annotations

import dataclasses

import pandas as pd
import streamlit as st

from optiengine.config import ANY, SERVICES
from ui.common import (get_settings, get_store, rule_form, run_rule_list, save, show_flash,
                       table_editor, version)

store = get_store()
show_flash()
st.title("Constraints")

customers = store.table("customers")
waiting = customers[~customers["confirmed"]]
tab_rules, tab_customers, tab_pools, tab_settings = st.tabs(
    ["Rules", f"Customers ({len(waiting)} to confirm)" if len(waiting) else "Customers",
     "Pool points", "Capacity, dates and pricing"])

with tab_rules:
    st.caption("Everything is allowed unless a rule blocks it. A location rule overrides its "
               "account. Rules for everyone cannot be overridden.")
    with st.container(border=True):
        rule_form(store, "rule")
    carriers = sorted(set(store.table("tl_lane_rates")["carrier_id"])
                      | set(store.table("carrier_contracts")["carrier_id"]))
    text = st.column_config.TextColumn
    pick = st.column_config.SelectboxColumn
    st.subheader("Carrier and service rules")
    st.caption("An asterisk (*) means all.")
    table_editor(store, "restrictions", store.table("restrictions"), config={
        "scope": pick("Applies to", options=["account", "location", "all"], required=True),
        "scope_value": text("Name"),
        "effect": pick("Rule", options=["deny", "allow"], required=True),
        "carrier_id": pick("Carrier", options=[ANY, *carriers], required=True),
        "service": pick("Service", options=[ANY, *SERVICES], required=True)})
    st.subheader("Delivery date rules")
    st.caption("Strict: must arrive exactly on the requested date. "
               "Everyone else is flexible by default.")
    table_editor(store, "delivery_rules", store.table("delivery_rules"), config={
        "scope": pick("Applies to", options=["account", "location"], required=True),
        "scope_value": text("Name", required=True),
        "rule": pick("Delivery date", options=["strict", "flexible"], required=True)})
    st.subheader("This run only")
    run_rule_list("constraints")

with tab_customers:
    if len(waiting):
        with st.container(border=True):
            st.subheader("New customers to confirm")
            st.caption("Added from order files. Correct any details, tick the ones that are right, "
                       "then confirm.")
            review = st.data_editor(
                waiting.reset_index(drop=True), width="stretch", hide_index=True,
                key=f"confirm_{version('customers')}",
                column_config={"confirmed": st.column_config.CheckboxColumn("Confirm")})
            if st.button("Confirm selected", type="primary"):
                save(store, "customers",
                     pd.concat([customers[customers["confirmed"]], review], ignore_index=True),
                     "Customers updated")
    find = st.text_input("Search accounts, locations or ZIPs").strip().lower()
    known = customers[customers["confirmed"]]
    if find:
        hit = known.drop(columns="confirmed").astype(str).apply(
            lambda c: c.str.lower().str.contains(find, regex=False)).any(axis=1)
        view = known[hit]
    else:
        view = known
    st.caption(f"{len(view)} of {len(known)} locations. Add a row at the bottom to create an "
               "account or location.")
    table_editor(store, "customers", view.drop(columns="confirmed").reset_index(drop=True),
                 rest=customers.drop(index=view.index), height=420, config={
                     "account": st.column_config.TextColumn("Account", required=True),
                     "location": st.column_config.TextColumn("Location", required=True),
                     "zip": st.column_config.TextColumn("ZIP", required=True, validate=r"^\d{5}$")})

with tab_pools:
    st.caption("States served is a comma-separated list, for example TX, LA, AR, OK.")
    table_editor(store, "pool_points", store.table("pool_points"), config={
        "pool_point": st.column_config.TextColumn("Pool point", required=True),
        "city": st.column_config.TextColumn("City", required=True),
        "zip": st.column_config.TextColumn("ZIP", required=True, validate=r"^\d{5}$"),
        "states_served": st.column_config.TextColumn("States served", required=True)})

with tab_settings:
    s = get_settings(store)
    classes = sorted(store.table("ltl_base_rates")["freight_class"].unique())
    new = {}
    with st.form("settings"):
        st.subheader("Services and capacity")
        c = st.columns(4)
        new["ltl_max_pallets"] = c[0].number_input("LTL up to (pallets)", 1, 30, s.ltl_max_pallets)
        new["ptl_max_pallets"] = c[1].number_input("PTL up to (pallets)", 1, 30, s.ptl_max_pallets)
        new["truck_max_pallets"] = c[2].number_input("Truck pallets", 1, 60, s.truck_max_pallets)
        new["truck_max_weight"] = c[3].number_input("Truck weight (lb)", 1.0, 80000.0,
                                                    s.truck_max_weight, step=500.0)
        new["combine_same_location"] = st.checkbox(
            "Combine orders for the same location into one LTL or PTL shipment",
            s.combine_same_location)
        st.subheader("PTL price")
        st.latex(r"\text{PTL}=\text{FTL all-in}\times\max\left(\text{multiplier}\times\max\left("
                 r"\frac{\text{ft per pallet}\times\text{pallets}}{\text{trailer ft}},"
                 r"\frac{\text{weight}}{\text{weight basis}}\right),\ \text{minimum share}\right)")
        c = st.columns(5)
        new["ptl_multiplier"] = c[0].number_input("Multiplier", 0.0, 5.0, s.ptl_multiplier, 0.01)
        new["ptl_ft_per_pallet"] = c[1].number_input("Feet per pallet", 0.0, 10.0,
                                                     s.ptl_ft_per_pallet, 0.1)
        new["ptl_trailer_ft"] = c[2].number_input("Trailer feet", 1.0, 100.0, s.ptl_trailer_ft, 1.0)
        new["ptl_weight_basis"] = c[3].number_input("Weight basis (lb)", 1.0, 80000.0,
                                                    s.ptl_weight_basis, 500.0)
        new["ptl_min_pct_of_ftl"] = c[4].number_input("Minimum share of FTL", 0.0, 1.0,
                                                      s.ptl_min_pct_of_ftl, 0.01)
        st.subheader("Multistop")
        c = st.columns(4)
        new["max_stops"] = c[0].number_input("Locations per truck", 2, 4, s.max_stops)
        new["max_detour_miles"] = c[1].number_input("Detour miles per added stop", 0.0, 500.0,
                                                    s.max_detour_miles, 5.0)
        new["stop_fee"] = c[2].number_input("Fee per extra stop ($)", 0.0, 1000.0, s.stop_fee, 5.0)
        new["road_factor"] = c[3].number_input(
            "Road factor", 1.0, 2.0, s.road_factor, 0.05,
            help="Straight-line miles times this number estimates road miles.")
        st.subheader("Dates")
        c = st.columns(4)
        new["flex_business_days"] = c[0].number_input("Delivery flexibility (± business days)", 0,
                                                      10, s.flex_business_days)
        new["max_ship_delay_business_days"] = c[1].number_input(
            "Latest ship delay (business days)", 0, 10, s.max_ship_delay_business_days)
        new["pool_handling_business_days"] = c[2].number_input(
            "Pool handling (business days)", 0, 10, s.pool_handling_business_days)
        new["pool_outbound_transit_days"] = c[3].number_input(
            "Pool to customer (calendar days)", 0, 10, s.pool_outbound_transit_days)
        st.subheader("General")
        c = st.columns(4)
        new["freight_class"] = c[0].selectbox("LTL freight class", classes,
                                              classes.index(s.freight_class), format_func="{:g}".format)
        new["solver_time_limit"] = c[1].number_input("Solver time limit (seconds)", 5, 600,
                                                     s.solver_time_limit)
        if st.form_submit_button("Save settings", type="primary"):
            if new["ptl_max_pallets"] <= new["ltl_max_pallets"]:
                st.error("The PTL limit must be higher than the LTL limit.")
            else:
                values = dataclasses.replace(s, **new).to_dict()
                save(store, "app_settings",
                     pd.DataFrame([{"name": k, "value": str(v)} for k, v in values.items()]),
                     "Settings saved")
