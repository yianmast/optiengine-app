from __future__ import annotations

import streamlit as st

from optiengine.report import fuel_chart, savings_chart, sensitivity_report
from optiengine.sensitivity import Case, combine, fuel_curve, rank_changes, standard_changes
from ui.common import get_store
from ui.results import label

store = get_store()
st.title("What could save more")
st.write("Each change below is applied to your plan and the whole week is optimized again. The saving is "
         "the difference between the two best plans.")

runs = store.list_documents("runs")
if not runs:
    st.info("Optimize a load plan first. Then come back here to see what would make it cheaper.")
    st.page_link("ui/load_plan.py", label="Go to Load plan", icon=":material/local_shipping:")
    st.stop()

MONEY = st.column_config.NumberColumn(format="dollar")
PERCENT = st.column_config.NumberColumn(format="percent")
FORMATS = {"savings": MONEY, "new_cost": MONEY, "total_cost": MONEY, "savings_pct": PERCENT,
           "change": st.column_config.TextColumn(width="large"),
           "note": st.column_config.TextColumn(width="large"),
           "how": st.column_config.TextColumn(width="large")}


def grid(df, **formats):
    st.dataframe(df.rename(columns=label), width="stretch", hide_index=True,
                 column_config={label(k): v for k, v in (FORMATS | formats).items()})


a, b = st.columns([3, 1])
latest = [r["id"] for r in runs].index(last) if (last := st.session_state.get("last_run")) in {
    r["id"] for r in runs} else 0
run = a.selectbox("Plan", runs, latest, format_func=lambda r: f"{r['created_at'][:16]} UTC · {r['name']}")
cut = b.number_input("Carrier discount to test (%)", 1, 25, 5) / 100

state = st.session_state.setdefault("sensitivity", {})
key = (run["id"], cut)
if state.get("run") != run["id"]:
    case = Case.from_saved(store.document("runs", run["id"]))
    with st.spinner("Reopening the plan…"):
        base = case.solve()
    state.clear()
    state.update(run=run["id"], case=case, base=base)
case, base = state["case"], state["base"]
total = base.summary["total_cost"]
st.caption(f"{base.summary['zone']} · {base.summary['orders_assigned']} orders · plan cost ${total:,.0f} · "
           f"TL fuel ${case.inputs.tl_fuel_per_mile:.2f}/mile · LTL fuel {case.inputs.ltl_fuel_pct:.2f}%")

# ---------- one change at a time ----------
changes = standard_changes(case, cut)
if st.button(f"Test {len(changes)} changes", type="primary"):
    bar = st.progress(0.0)
    state["rank"] = rank_changes(case, base, changes, lambda done, name: bar.progress(done, name))
    state["rank_key"] = key
    state.pop("together", None)
    bar.empty()
ranked = state.get("rank") if state.get("rank_key") == key else None

if ranked is not None:
    helps = ranked[ranked["savings"] > 0]
    st.subheader("One change at a time")
    if helps.empty:
        st.info("None of these changes makes this plan cheaper.")
    else:
        top = helps.iloc[0]
        st.markdown(f"**Biggest saving:** {top['change']}, \\${top['savings']:,.0f} "
                    f"({top['savings_pct']:.1%} of this plan).")
        st.plotly_chart(savings_chart(helps), width="stretch", config={"displayModeBar": False})
    who = st.pills("Show only", sorted(ranked["who"].unique()), selection_mode="multi")
    grid(ranked[ranked["who"].isin(who)] if who else ranked)
    st.caption("Savings are for this week's orders. A change that does nothing this week may matter in "
               "another. Costs of making a change, such as repacking or new agreements, are not included.")

    # ---------- several together ----------
    st.subheader("Several changes together")
    names = {c.name: c for c in changes}
    picked = st.multiselect("Changes to combine", list(helps["change"]), list(helps["change"][:3]))
    if st.button("Test together", disabled=len(picked) < 2):
        with st.spinner("Optimizing…"):
            state["together"] = (picked, combine(case, base, [names[n] for n in picked]))
    if state.get("together"):
        chosen, both = state["together"]
        apart = float(ranked.set_index("change").loc[chosen, "savings"].sum())
        st.caption("Tested: " + " · ".join(chosen))
        if both["savings"] is None:
            st.warning(both["note"])
        else:
            c = st.columns(3)
            c[0].metric("Saved together", f"${both['savings']:,.0f}", f"{both['savings'] / total:.1%}")
            c[1].metric("Sum of each alone", f"${apart:,.0f}")
            c[2].metric("New plan cost", f"${both['new_cost']:,.0f}")
            gap = apart - both["savings"]
            if abs(gap) < 0.02 * apart:
                st.write("These changes barely affect each other, so their savings add up.")
            elif gap > 0:
                st.write(f"These changes overlap: \\${gap:,.0f} of the separate savings comes from the same "
                         "shipments, so it cannot be counted twice.")
            else:
                st.write(f"These changes help each other: together they save \\${-gap:,.0f} more than "
                         "the sum of each alone.")
            if both["note"]:
                st.caption(both["note"])

# ---------- fuel ----------
st.subheader("If fuel prices move")
st.write("The plan is optimized again at each fuel price, so it can switch methods as prices change.")
if st.button("Test fuel prices"):
    bar = st.progress(0.0)
    state["fuel"] = fuel_curve(case, progress=lambda done, name: bar.progress(done, name))
    bar.empty()
curve = state.get("fuel")
if curve is not None:
    st.plotly_chart(fuel_chart(curve), width="stretch", config={"displayModeBar": False})
    for fuel, unit in (("TL fuel", "$ per mile"), ("LTL fuel", "% of linehaul")):
        with st.expander(f"{fuel}: orders by method at each price"):
            part = curve[curve["fuel"] == fuel].drop(columns="fuel").rename(
                columns={"value": f"{fuel} ({unit})"})
            st.dataframe(part.rename(columns=lambda c: c if c.isupper() or "(" in c else label(c)),
                         width="stretch", hide_index=True,
                         column_config={"Change": PERCENT, "Total cost": MONEY})

if ranked is not None or curve is not None:
    st.download_button("Download results (Excel)", sensitivity_report(ranked, curve),
                       f"sensitivity_{base.summary['zone'].lower().replace(' ', '_')}.xlsx")
