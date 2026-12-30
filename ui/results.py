"""Shows a finished plan. Used by Load Plan and Saved Plans."""
from __future__ import annotations

import streamlit as st
from streamlit_folium import st_folium

from optiengine.data import load_zips
from optiengine.engine import PlanResult
from optiengine.report import (COLOR, cost_chart, plan_map, price_comparison, shipment_routes,
                               to_excel)
from optiengine.warehouse import packing_lists, trailer_html, truck_loads
from ui.common import get_roads, get_store

load_zips = st.cache_data(load_zips)
ROUTES_AT_ONCE = 35  # the free plan allows 40 a minute
MONEY = st.column_config.NumberColumn(format="dollar")
COLUMNS = {
    **{c: MONEY for c in ("linehaul", "fuel", "stop_fees", "total_cost", "allocated_cost",
                          "baseline_cost", "cost", "price", "tl_share", "price_with_tl", "cost_in_plan",
                          "cheapest_alone_cost", "next_best_cost", "pool_tl_share", "pool_ltl_cost",
                          "pool_total_cost", "tl_linehaul", "tl_fuel", "tl_cost",
                          "ltl_delivery_cost", "cost_if_separate", "savings",
                          "group_cost", "group_cost_if_separate", "group_savings",
                          "difference_from_chosen")},
    "strict_date": st.column_config.CheckboxColumn(),
    "why": st.column_config.TextColumn(width="large"),
    "note": st.column_config.TextColumn(width="large"),
    "pallet_utilization": st.column_config.NumberColumn(format="percent"),
    "weight_utilization": st.column_config.NumberColumn(format="percent"),
    "truck_fill": st.column_config.NumberColumn(format="percent"),
    "weight": st.column_config.NumberColumn(format="localized"),
}


def label(name: str) -> str:
    words = name.replace("_", " ").capitalize().split()
    fixed = {"id": "ID", "tl": "TL", "Tl": "TL", "ltl": "LTL", "Ltl": "LTL", "zip": "ZIP", "Zip": "ZIP"}
    return " ".join(fixed.get(w, w) for w in words)


def grid(df, **kw):
    st.dataframe(df.rename(columns=label), width="stretch", hide_index=True,
                 column_config={label(k): v for k, v in COLUMNS.items()}, **kw)


def load_routes(r: PlanResult, families: list[str], key: str):
    """Get the road lines for this map, a limited number at a time to respect the free plan."""
    roads = get_roads(get_store())
    missing = roads.missing_shapes(list(shipment_routes(r, families).values()))
    more = st.session_state.pop(f"{key}_more", False)
    first = st.session_state.get(f"{key}_loaded") != r.summary
    if missing and roads.service and (first or more):
        bar = st.progress(0.0, f"Loading {min(len(missing), ROUTES_AT_ONCE)} truck routes…")
        roads.fetch_shapes(missing[:ROUTES_AT_ONCE], bar.progress)
        bar.empty()
        st.session_state[f"{key}_loaded"] = r.summary
        if roads.error:
            st.warning(roads.error)
        missing = roads.missing_shapes(list(shipment_routes(r, families).values()))
    if missing:
        st.caption(f"{len(missing)} route(s) are not loaded and show as dashed straight lines.")
        if roads.service and st.button("Load more routes", key=f"{key}_more_button"):
            st.session_state[f"{key}_more"] = True
            st.rerun()
    return roads


def show_reasons(r: PlanResult, key: str) -> None:
    if r.decisions.empty:
        st.info("This plan was saved before price comparisons were added. Run it again to see them.")
        return
    st.subheader("What other plans would cost")
    grid(r.strategies)
    if len(r.pool_trucks):
        st.subheader("Pool trucks")
        st.caption("TL cost is the truck from the origin to the pool point. LTL delivery cost is every "
                   "order from the pool point to its customer.")
        grid(r.pool_trucks)
    st.subheader("Why each order ships this way")
    order = st.selectbox("Order", list(r.decisions["order_id"]), key=f"{key}_why_order", index=None,
                         placeholder="Choose an order to see every price compared")
    if order:
        d = r.decisions[r.decisions["order_id"] == order].iloc[0]
        st.markdown(f"**{d['chosen']}** · {d['customer']} · {d['destination']} · "
                    f"{d['pallets']} pallets · {d['weight']:,.0f} lb")
        st.write(d["why"].replace("$", r"\$"))
        grid(r.prices[r.prices["order_id"] == order].drop(
            columns=["order_id", "customer", "destination", "pallets", "weight"]))
    else:
        grid(r.decisions[["order_id", "customer", "destination", "pallets", "chosen", "carrier",
                          "cost_in_plan", "cheapest_alone_cost", "why"]])


ACCEPTED = "Accepted · "


def show_accept(r: PlanResult, key: str, run: dict) -> None:
    """Accept the plan, then hand it to the warehouse."""
    done = st.session_state.setdefault("accepted", set())
    if run["name"].startswith(ACCEPTED):
        done.add(run["id"])
    if run["id"] not in done:
        st.write("Accept the plan to create packing lists for the warehouse.")
        if r.summary["orders_unassigned"]:
            st.warning(f"{r.summary['orders_unassigned']} order(s) are not in this plan and will not be on any "
                       "packing list.")
        if st.button("Accept plan", type="primary", key=f"{key}_accept"):
            get_store().rename_document("runs", run["id"], ACCEPTED + run["name"])
            done.add(run["id"])
            st.rerun()
        return
    st.success("Plan accepted.")
    st.subheader("Packing lists")
    st.write("One workbook to print: the schedule, a load sheet for every truck, LTL pickups and pool points.")
    name = r.summary["zone"].lower().replace(" ", "_")
    st.download_button("Packing lists (Excel)", packing_lists(r), f"packing_lists_{name}.xlsx",
                       type="primary", key=f"{key}_packing")
    loads = truck_loads(r)
    if not loads:
        st.caption("Everything ships LTL, so there are no trucks to load. See the LTL pickups sheet.")
        return
    loads.sort(key=lambda x: x.type != "Multistop FTL")
    names = {x.shipment_id: f"{x.shipment_id} · {x.type} · {x.carrier} · {x.stops} stop(s) · {x.pallets} pallets"
             for x in loads}
    picked = st.selectbox("Preview a truck", list(names), key=f"{key}_truck", format_func=names.get)
    load = next(x for x in loads if x.shipment_id == picked)
    st.markdown(f"**{load.instruction}**")
    grid(load.lines)
    if load.floor:
        st.html(trailer_html(load))


def show_results(r: PlanResult, inputs: dict, key: str, run: dict) -> None:
    s = r.summary
    st.caption(f"{s['zone']} · TL fuel ${inputs['tl_fuel_per_mile']:.2f}/mile · "
               f"LTL fuel {inputs['ltl_fuel_pct']:.2f}% · Solver: {s['solver_status']} · "
               f"Multistop detours: {s.get('detour_miles', 'estimated')}")
    if s.get("distance_problem"):
        st.warning(f"{s['distance_problem']} Some detours use estimated miles.")
    c = st.columns(5)
    c[0].metric("Total cost", f"${s['total_cost']:,.0f}")
    c[1].metric("Baseline cost", f"${s['baseline_cost']:,.0f}",
                help="Every order shipped alone at its cheapest allowed option.")
    c[2].metric("Savings", f"${s['savings']:,.0f}", f"{s['savings_pct']:.1f}%",
                delta_color="normal" if s["savings"] > 0 else "off")
    c[3].metric("Orders assigned", f"{s['orders_assigned']} of {s['orders_in_zone']}")
    c[4].metric("Shipments", s["shipments"])
    if s["orders_without_baseline"]:
        st.info(f"{s['orders_without_baseline']} order(s) have no stand-alone option, so they are "
                "in the total cost but left out of the baseline and savings.")
    if s["orders_unassigned"]:
        st.warning(f"{s['orders_unassigned']} order(s) could not be assigned. "
                   "See the Unassigned tab for the reasons.")

    tabs = st.tabs(["Final plan", "Map", "Orders", "Routes and stops",
                    f"Unassigned ({s['orders_unassigned']})", "Baseline comparison", "Why this plan", "Accept and download"],
                   key=f"{key}_tabs", on_change="rerun")
    with tabs[0]:
        kinds = r.shipments.groupby("type").agg(
            shipments=("shipment_id", "count"), orders=("orders", "sum"),
            pallets=("pallets", "sum"), weight=("weight", "sum"),
            total_cost=("total_cost", "sum"), pallet_utilization=("pallet_utilization", "mean"),
            weight_utilization=("weight_utilization", "mean")).reset_index()
        grid(kinds)
        st.caption("Utilization is shown for full trucks only.")
        pick = st.multiselect("Show", list(kinds["type"]), key=f"{key}_types",
                              placeholder="All shipment types")
        grid(r.shipments[r.shipments["type"].isin(pick)] if pick else r.shipments)
    with tabs[1]:
        families = st.pills("Show on map", list(COLOR), default=list(COLOR),
                            selection_mode="multi", key=f"{key}_families")
        lines = st.radio("Lines", ["Straight arrows", "Truck routes"], horizontal=True,
                         key=f"{key}_lines")
        st.caption("Blue: direct (LTL, PTL, FTL) · Orange: multistop · Green: pool. "
                   "Point at a line or a stop for its orders and details; click a stop to list them all.")
        # A map drawn inside a hidden tab has no size and zooms to the wrong place.
        if families and tabs[1].open:
            roads = load_routes(r, families, key) if lines == "Truck routes" else None
            st_folium(plan_map(r, load_zips(), families, roads), height=560, width=None,
                      use_container_width=True, returned_objects=[],
                      key=f"{key}_map_{lines}_{'_'.join(sorted(families))}")
            if roads:
                st.caption("Truck routes: © openrouteservice.org by HeiGIT, map data © "
                           "OpenStreetMap contributors.")
        elif not families:
            st.info("Choose at least one group to show.")
    with tabs[2]:
        find = st.text_input("Find an order, customer or shipment", key=f"{key}_find").strip().lower()
        a = r.assignments
        if find:
            text = a[["order_id", "customer", "account", "shipment_id", "inbound_shipment_id", "zip"]]
            a = a[text.astype(str).apply(lambda col: col.str.lower().str.contains(find, regex=False))
                  .any(axis=1)]
        grid(a)
        if len(r.other_zones):
            with st.expander(f"{len(r.other_zones)} order(s) in other zones, not planned"):
                grid(r.other_zones)
    with tabs[3]:
        grid(r.stops)
    with tabs[4]:
        if len(r.unassigned):
            grid(r.unassigned)
        else:
            st.success("Every order in this zone is assigned.")
    with tabs[5]:
        st.plotly_chart(cost_chart(r), width="stretch", key=f"{key}_chart",
                        config={"displayModeBar": False})
        grid(r.comparison)
    name = s["zone"].lower().replace(" ", "_")
    with tabs[6]:
        show_reasons(r, key)
    with tabs[7]:
        show_accept(r, key, run)
        st.subheader("Reports")
        st.download_button("Full report (Excel)", to_excel(r), f"plan_{name}.xlsx",
                           key=f"{key}_xlsx")
        st.download_button("Price comparison (Excel)", price_comparison([r]),
                           f"price_comparison_{name}.xlsx", key=f"{key}_prices")
        st.download_button("Shipment plan (CSV)", r.shipments.to_csv(index=False),
                           f"shipments_{name}.csv", key=f"{key}_ships")
        st.download_button("Order assignment (CSV)", r.assignments.to_csv(index=False),
                           f"orders_{name}.csv", key=f"{key}_orders")
