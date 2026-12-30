from __future__ import annotations

import streamlit as st

from ui.common import get_settings, get_store

s = get_settings(get_store())
st.title("How it works")

st.header("The problem")
st.write(f"""
A shipper in the Chicago area sends a few hundred orders a week to customers across the country. Each
order can ship alone, share a truck with nearby customers, or ride a full truck to a regional pool point
and finish as LTL. The cheapest choice for one order depends on what every other order does. A pool
truck, for example, is only worth buying if enough orders fill it.

OptiEngine finds the cheapest combination that respects capacity, delivery dates, customer rules and
carrier restrictions, then explains each decision.
""")

st.header("The approach")
st.graphviz_chart("""
digraph {
  rankdir=LR; bgcolor="transparent";
  node [shape=box, style="rounded,filled", fillcolor="#f4f6f8", color="#c2c2c2", fontname="sans-serif",
        fontsize=11, fontcolor="#191919"];
  edge [color="#666666"];
  a [label="Orders, rates,\\nrules, truck miles"]; b [label="Check\\nevery order"];
  c [label="Build all legal,\\npriced options"]; d [label="Optimize\\n(MILP)"];
  e [label="Plan, map\\nand reasons"]; f [label="Sensitivity:\\nchange and\\nre-optimize"];
  a -> b -> c -> d -> e -> f; f -> c [style=dashed, constraint=false];
}
""")
st.write("""
Rules about dates, distances and restrictions are settled while the options are built. The optimizer then
only chooses between options that are already legal and priced. This keeps the model small, usually a few
hundred to a few thousand options, and most plans solve in about a second.
""")

st.header("The model")
st.markdown("**Decisions**")
st.markdown(r"""
- $x_j \in \{0,1\}$: use shipment option $j$ (direct, same-location or multistop)
- $y_{ol} \in \{0,1\}$: send order $o$ through pool lane $l$ (a pool point, ship date and carrier)
- $n_l \in \mathbb{Z}_{\ge 0}$: number of trucks bought on lane $l$
""")
st.markdown("**Minimize** shipment cost, pool deliveries and pool trucks")
st.latex(r"\min \sum_j c_j\,x_j \;+\; \sum_{o,l} d_{ol}\,y_{ol} \;+\; \sum_l f_l\,n_l")
st.markdown("**Subject to**")
st.latex(r"\sum_{j \ni o} x_j + \sum_l y_{ol} = 1 \quad \forall o \qquad \text{(every order ships once)}")
st.latex(rf"\sum_o p_o\,y_{{ol}} \le {s.truck_max_pallets}\,n_l,\qquad "
         rf"\sum_o w_o\,y_{{ol}} \le {s.truck_max_weight:,.0f}\,n_l \quad \forall l "
         r"\qquad \text{(pallets and pounds)}")
st.latex(r"y_{ol} \le n_l \quad \forall o,l \qquad \text{(no delivery without a truck)}")
st.write("An order with no legal option is reported with its reasons, never dropped. The model is written in "
         "Pyomo and solved to proven optimality with HiGHS. If the time limit stops it first, the app says so.")

st.header("Design decisions")
for title, text in {
    "Pool trucks are counted, not listed": """
Listing every possible pool truckload would mean billions of combinations. Counting trucks per lane avoids
that. Totals alone can be too optimistic, since three 16-pallet orders total 48 pallets but need three
trucks. So each solution is packed into real trucks, and if they do not fit, a constraint is added and the
model is solved again.
""",
    "Options that cannot help are removed first": """
A shared truck that costs at least as much as shipping its orders separately can never improve the plan.
Dropping those options shrinks the model without changing the best cost.
""",
    "Legal routes are grown, not enumerated": """
A legal route stays legal when its last added stop is removed. Longer routes are therefore built only from
shorter legal ones, which makes a fourth stop practical to test.
""",
    "Every saving is measured against a fair baseline": """
The baseline ships each order alone at its cheapest allowed option, under the same rules and dates. Savings
come from combining freight, not from comparing against a weak plan.
""",
    "Zones follow the warehouse": """
The warehouse ships one zone per day, and the zones were sized to its production and picking capacity. Planning
one zone at a time is part of the problem, not a shortcut. The What could save more page measures what that
schedule costs in transportation by also solving every zone together.
""",
    "Sensitivity means solving again": """
Shadow prices from a relaxed model can mislead when trucks are bought whole. Each what-if is a complete new
optimization, so the numbers include every shipment that would change.
""",
    "Missing data is never invented": """
No rate means no option. Distances are truck road miles from OpenRouteService, and the app says so when it
has to estimate one.
""",
}.items():
    with st.expander(title):
        st.write(text)

st.header("How it was checked")
st.markdown("""
- The optimizer is compared with exhaustive search on random small problems.
- Prices, dates and rules are tested against hand-worked examples.
- Each speed-up is tested to give the same answer as the slow method.
- Full weeks are checked order by order for capacity, dates, restrictions and cost totals.
""")

st.header("Limits")
st.markdown("""
- All customers, orders and rates are synthetic.
- Miles run between ZIP centers, not street addresses.
- Holidays, driver hours, dock appointments and extra delivery charges are not modeled.
- Zone sizes are taken as given. Warehouse labor and picking capacity are not modeled.
""")
st.caption("Built with Python, pandas, Pyomo, HiGHS, Streamlit, Plotly, Folium and Supabase.")
