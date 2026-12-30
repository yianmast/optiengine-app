"""Exports, saved-run format, map and chart. No Streamlit in here."""
from __future__ import annotations

import io
import json
from dataclasses import fields
from html import escape
from math import asinh, atan2, degrees, hypot, radians, tan

import folium
import pandas as pd
import plotly.graph_objects as go
from openpyxl.styles import Alignment, PatternFill

from .config import FTL, LTL, MULTISTOP, POOL, PTL
from .data import TABLES, Dataset, clean_table, load_zips
from .engine import PlanResult

FRAMES = [f.name for f in fields(PlanResult) if f.name not in ("summary", "warnings")]
FAMILY = {LTL: "Direct", PTL: "Direct", FTL: "Direct", MULTISTOP: "Multistop", POOL: "Pool"}
COLOR = {"Direct": "#257de0", "Multistop": "#f47230", "Pool": "#00b894"}
INK, MUTED, GRID = "#000000", "#666666", "#e7e7e7"
BRAND, NEUTRAL, SECOND = "#14532d", "#a3a9a5", "#f47230"


# ---------- saved runs ----------

def result_to_dict(r: PlanResult) -> dict:
    frames = {n: json.loads(getattr(r, n).astype(object).to_json(
        orient="split", index=False, date_format="iso", default_handler=str)) for n in FRAMES}
    return {"summary": r.summary, "warnings": r.warnings, **frames}


def result_from_dict(d: dict) -> PlanResult:
    frames = {}
    for n in FRAMES:
        saved = d.get(n, {"data": [], "columns": []})  # runs saved by older versions
        df = pd.DataFrame(saved["data"], columns=saved["columns"])
        for c in df.columns:
            if c in ("ship_date", "arrival", "requested_ship", "planned_ship",
                     "preferred_delivery", "planned_delivery"):
                df[c] = pd.to_datetime(df[c]).dt.date
        frames[n] = df
    return PlanResult(summary=d["summary"], warnings=d["warnings"], **frames)


def used_miles(roads, zips: list[str], origin: str) -> list:
    """Truck miles between a run's stops: [from, to, miles]."""
    return [[a, b, roads.miles(a, b)] for a in [origin, *zips] for b in zips if a != b]


def snapshot(data: Dataset, raw_orders: pd.DataFrame) -> dict:
    """The reference rows this run could have used, so it can be repeated exactly."""
    zip3 = set(raw_orders["dest_zip"].dropna().astype(str).str.zfill(5).str[:3])
    zip3 |= set(data.pool_points["zip"].str[:3])
    out = {}
    for t in TABLES:
        df = getattr(data, t)
        if "dest_zip3" in df:
            df = df[df["dest_zip3"].isin(zip3)]
        if t == "customers":
            df = df[df["location"].isin(raw_orders["customer"])]
        out[t] = df.astype(object).to_dict("records")
    return out


def dataset_from_snapshot(s: dict) -> Dataset:
    return Dataset(**{t: clean_table(t, pd.DataFrame(s[t], columns=TABLES[t])) for t in TABLES},
                   zips=load_zips())


# ---------- downloads ----------

MONEY = {"linehaul", "fuel", "price", "tl_share", "price_with_tl", "cost_in_plan", "cheapest_alone_cost",
         "next_best_cost", "pool_tl_share", "pool_ltl_cost", "pool_total_cost",
         "tl_linehaul", "tl_fuel", "tl_cost", "ltl_delivery_cost", "cost_if_separate", "savings", "group_cost", "group_cost_if_separate",
         "group_savings", "total_cost", "difference_from_chosen", "allocated_cost",
         "baseline_cost", "cost", "stop_fees", "new_cost"}


def _workbook(sheets: dict[str, pd.DataFrame]) -> bytes:
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        for name, df in sheets.items():
            df.to_excel(writer, sheet_name=name, index=False)
            ws = writer.sheets[name]
            ws.freeze_panes = "B2"
            ws.auto_filter.ref = ws.dimensions
            for column, cells in zip(df.columns, ws.columns):
                longest = max(len(str(c.value)) if c.value is not None else 0 for c in cells)
                wide = column in ("why", "note", "reason", "how")
                ws.column_dimensions[cells[0].column_letter].width = min(longest + 3, 90 if wide else 45)
                for c in cells[1:]:
                    if column in MONEY:
                        c.number_format = "$#,##0.00"
                    if column in ("truck_fill", "savings_pct", "percent_change"):
                        c.number_format = "0%"
                    if wide:
                        c.alignment = Alignment(wrap_text=True, vertical="top")
            if "status" in df:
                for i, status in enumerate(df["status"], 2):
                    if status == "Chosen":
                        for c in ws[i]:
                            c.fill = PatternFill("solid", fgColor="DCEFE3")
    return buffer.getvalue()


def _explanation(r: PlanResult) -> dict[str, pd.DataFrame]:
    return {"Plan alternatives": r.strategies, "Pool trucks": r.pool_trucks,
            "Why chosen": r.decisions, "All prices": r.prices}


def price_comparison(results: list[PlanResult]) -> bytes:
    """Why each option was chosen, for one or several zones."""
    return _workbook({
        name: pd.concat([_explanation(r)[name].astype(object).assign(zone=r.summary["zone"])
                         for r in results], ignore_index=True)
        for name in _explanation(results[0])})


def to_excel(r: PlanResult) -> bytes:
    return _workbook({
        "Summary": pd.DataFrame([(k, v) for k, v in r.summary.items()], columns=["item", "value"]),
        "Shipments": r.shipments, "Order assignment": r.assignments, "Routes and stops": r.stops,
        "Unassigned": r.unassigned, "Baseline vs optimized": r.comparison,
        **_explanation(r), "Other zones": r.other_zones,
    })


def sensitivity_report(ranked: pd.DataFrame | None, curve: pd.DataFrame | None) -> bytes:
    sheets = {}
    if ranked is not None:
        sheets["What saves more"] = ranked
    if curve is not None:
        sheets["Fuel prices"] = curve.rename(columns={"change": "percent_change"})
    return _workbook(sheets)


# ---------- visuals ----------

def _arrow(m: folium.Map, a, b, color: str, tooltip: str, at: float = 0.5) -> None:
    """A small arrowhead on the way from a to b, turned to match the map projection."""
    def north(lat):
        return degrees(asinh(tan(radians(lat))))
    if tuple(a) == tuple(b):
        return
    angle = -degrees(atan2(north(b[0]) - north(a[0]), b[1] - a[1]))
    point = [a[0] + (b[0] - a[0]) * at, a[1] + (b[1] - a[1]) * at]
    folium.Marker(point, icon=folium.DivIcon(icon_size=(14, 14), icon_anchor=(7, 7), html=(
        f'<svg width="14" height="14" viewBox="0 0 14 14" style="transform:rotate({angle:.0f}deg);'
        f'display:block"><path d="M1 2 L14 7 L1 12 L4 7 Z" fill="{color}" stroke="#fff" '
        'stroke-width="1"/></svg>')), tooltip=tooltip).add_to(m)


def _card(title: str, facts: list[tuple[str, str]], table: str = "") -> str:
    rows = "".join(f"<tr><td style='color:{MUTED};padding-right:10px'>{escape(k)}</td>"
                   f"<td>{escape(v)}</td></tr>" for k, v in facts)
    return (f"<div style='font:12px sans-serif;color:{INK}'><b style='font-size:13px'>{escape(title)}"
            f"</b><table>{rows}</table>{table}</div>")


def _names(ids: list[str], limit: int = 8) -> str:
    more = f" and {len(ids) - limit} more" if len(ids) > limit else ""
    return ", ".join(ids[:limit]) + more


def _day(d) -> str:
    return f"{d:%a, %b} {d.day}"


def _shipment_card(sid: str, ship: pd.Series, orders: list[str]) -> str:
    cost = [f"${ship['linehaul']:,.2f} linehaul", f"${ship['fuel']:,.2f} fuel"]
    if ship["stop_fees"]:
        cost.append(f"${ship['stop_fees']:,.2f} stop fees")
    return _card(f"{sid} · {ship['type']}", [
        ("Order" if len(orders) == 1 else f"Orders ({len(orders)})", _names(orders)),
        ("Mode", "TL to the pool point" if ship["type"] == "Pool inbound"
         else "LTL from the pool point" if ship["type"] == "Pool outbound" else ship["service"]),
        ("Carrier", ship["carrier"]),
        ("From", ship["origin"]), ("To", ship["destination"]),
        ("Ships", _day(ship["ship_date"])),
        ("Load", f"{ship['pallets']} pallets · {ship['weight']:,.0f} lb"),
        ("Miles", f"{ship['miles']:,.0f}"),
        ("Cost", f"${ship['total_cost']:,.2f} ({' + '.join(cost)})")])


def _stop_card(place: str, orders: pd.DataFrame, limit: int | None = None) -> str:
    """Everything delivered to one ZIP, however many shipments bring it."""
    head = "".join(f"<th style='text-align:left;padding:2px 8px 2px 0;color:{MUTED}'>{h}</th>" for h in
                   ("Order", "Customer", "Mode", "Carrier", "Load", "Arrives", "Requested", "Cost"))
    body = ""
    for o in orders.head(limit or len(orders)).itertuples():
        mode = f"POOL ({o.pool_point})" if o.service == POOL else o.service
        cells = (o.order_id, o.customer, mode, o.carrier, f"{o.pallets} plt · {o.weight:,.0f} lb",
                 _day(o.planned_delivery), _day(o.preferred_delivery), f"${o.allocated_cost:,.2f}")
        body += "<tr>" + "".join(f"<td style='padding:2px 8px 2px 0;white-space:nowrap'>"
                                 f"{escape(str(c))}</td>" for c in cells) + "</tr>"
    if limit and len(orders) > limit:
        body += f"<tr><td colspan='8'>and {len(orders) - limit} more: click to see all</td></tr>"
    return _card(place, [], f"<table><tr>{head}</tr>{body}</table>")


def shipment_routes(r: PlanResult, families: list[str]) -> dict[str, list[str]]:
    """ZIPs each shown shipment passes, from its origin to its last stop. Shared trucks first."""
    ships = r.shipments.set_index("shipment_id")
    stops = r.stops.sort_values("stop").groupby("shipment_id")["zip"].apply(list)
    order = {"Multistop": 0, "Pool": 1, "Direct": 2}
    shown = [i for i in ships.index if FAMILY[ships.loc[i, "service"]] in families]
    shown.sort(key=lambda i: order[FAMILY[ships.loc[i, "service"]]])
    return {i: [ships.loc[i, "origin"].split()[-1], *stops[i]] for i in shown}


def plan_map(r: PlanResult, data_zips: pd.DataFrame, families: list[str] | None = None,
             roads=None) -> folium.Map:
    """Draw the plan. With roads (a RoadBook) lines follow truck routes where they are known;
    otherwise they are straight."""
    families = families or list(COLOR)
    m = folium.Map(tiles="OpenStreetMap", control_scale=True, zoom_animation=False)
    bounds = []

    def at(z):
        row = data_zips.loc[z]
        point = [float(row["lat"]), float(row["lon"])]
        bounds.append(point)
        return point

    ships = r.shipments.set_index("shipment_id")
    routes = shipment_routes(r, families)
    stops_of = dict(list(r.stops.sort_values("stop").groupby("shipment_id")))
    for sid in reversed(routes):  # shared trucks last, so they stay on top
        ship, stops = ships.loc[sid], stops_of[sid]
        family = FAMILY[ship["service"]]
        color = COLOR[family]
        path = [at(ship["origin"].split()[-1]), *(at(z) for z in stops["zip"])]
        card = _shipment_card(sid, ship, [o for ids in stops["orders"] for o in ids.split(", ")])
        road = roads.shape(routes[sid]) if roads else None
        line = road or path
        folium.PolyLine(line, color=color, weight=2 if family == "Direct" else 4,
                        opacity=0.45 if family == "Direct" else 0.85,
                        dash_array="6 8" if roads and not road else None).add_to(m)
        # An invisible wide line makes the thin one easy to point at.
        folium.PolyLine(line, color=color, weight=14, opacity=0,
                        tooltip=folium.Tooltip(card, sticky=True)).add_to(m)
        if road:
            middle = road[len(road) // 2:len(road) // 2 + 2]
            if len(middle) == 2:
                _arrow(m, road[max(0, len(road) // 2 - 3)], middle[1], color, card)
        else:
            for a, b in zip(path, path[1:]):
                if hypot(b[0] - a[0], b[1] - a[1]) < 0.5:
                    continue  # a short hop: the arrow would hide the stops
                _arrow(m, a, b, color, card, 0.5 if family != "Direct" else 0.8)

    # One marker per ZIP, so orders at the same place do not hide each other.
    shown = r.assignments[r.assignments["service"].map(FAMILY).isin(families)]
    for z, orders in shown.groupby("zip"):
        first = min(orders["service"].map(FAMILY), key=["Multistop", "Pool", "Direct"].index)
        place = f"{data_zips.loc[z, 'city']}, {data_zips.loc[z, 'state']} {z}"
        folium.CircleMarker(
            at(z), radius=4 + min(8, orders["pallets"].sum() ** 0.5 * 1.8), color="#ffffff", weight=2,
            fill=True, fill_color=COLOR[first], fill_opacity=0.95,
            tooltip=_stop_card(place, orders, limit=10),
            popup=folium.Popup("<div style='max-height:260px;overflow:auto'>"
                               f"{_stop_card(place, orders)}</div>", max_width=760)).add_to(m)

    if "Pool" in families:
        inbound = r.shipments[r.shipments["type"] == "Pool inbound"]
        for place, trucks in inbound.groupby("destination"):
            name = r.stops.set_index("shipment_id").loc[trucks["shipment_id"].iloc[0], "location"]
            card = _card(f"Pool point: {name}", [
                ("Where", place), ("TL trucks in", f"{len(trucks)} ({_names(list(trucks['shipment_id']))})"),
                ("Orders", str(trucks["orders"].sum())),
                ("Load", f"{trucks['pallets'].sum()} pallets · {trucks['weight'].sum():,.0f} lb"),
                ("TL cost", f"${trucks['total_cost'].sum():,.2f}")])
            folium.Marker(at(place.split()[-1]), tooltip=card,
                          icon=folium.Icon(color="green", icon="home")).add_to(m)
    if len(ships):
        origin = ships.loc[ships["type"] != "Pool outbound", "origin"].iloc[0]
        folium.Marker(at(origin.split()[-1]), tooltip=f"Origin: {origin}",
                      icon=folium.Icon(color="black", icon="flag")).add_to(m)
    if bounds:
        m.fit_bounds([[min(p[0] for p in bounds), min(p[1] for p in bounds)],
                      [max(p[0] for p in bounds), max(p[1] for p in bounds)]], padding=(20, 20))
    else:
        m.location, m.options["zoom"] = [39.5, -98.35], 4
    return m


def _style(fig: go.Figure, height: int) -> go.Figure:
    fig.update_layout(height=height, plot_bgcolor="#ffffff", paper_bgcolor="#ffffff",
                      margin=dict(l=10, r=10, t=10, b=10), font=dict(color=MUTED), showlegend=False)
    return fig


def savings_chart(helps: pd.DataFrame) -> go.Figure:
    """Ranked bars, best change on top."""
    df = helps.iloc[::-1]
    fig = go.Figure(go.Bar(
        x=df["savings"], y=df["change"], orientation="h", width=0.55,
        marker=dict(color=BRAND, cornerradius=4),
        text=[f"${v:,.0f}" for v in df["savings"]], textposition="outside", cliponaxis=False,
        textfont=dict(color=INK), customdata=df[["who", "savings_pct"]],
        hovertemplate="%{y}<br>Saves $%{x:,.2f} (%{customdata[1]:.1%})<br>%{customdata[0]}<extra></extra>"))
    fig.update_xaxes(tickprefix="$", gridcolor=GRID, zeroline=False,
                     range=[0, float(df["savings"].max()) * 1.12])
    fig.update_yaxes(tickfont=dict(color=INK), automargin=True)
    return _style(fig, 70 + 34 * len(df))


def fuel_chart(curve: pd.DataFrame) -> go.Figure:
    """Plan cost as each fuel price moves; the lines are named at their ends."""
    fig = go.Figure()
    for (name, unit), color in ((("TL fuel", "/mile"), BRAND), (("LTL fuel", "%"), SECOND)):
        df = curve[curve["fuel"] == name]
        shown = [f"${v:,.2f}/mile" if unit == "/mile" else f"{v:,.1f}%" for v in df["value"]]
        fig.add_scatter(x=df["change"], y=df["total_cost"], mode="lines+markers+text", name=name,
                        line=dict(color=color, width=2), marker=dict(size=8, color=color),
                        text=[""] * (len(df) - 1) + [f" {name}"], textposition="middle right",
                        textfont=dict(color=INK), cliponaxis=False, customdata=shown,
                        hovertemplate=name + " %{customdata} (%{x:+.0%})<br>Plan cost $%{y:,.0f}<extra></extra>")
    fig.update_xaxes(title="Change in fuel price", tickformat="+.0%", showgrid=False,
                     linecolor="#c2c2c2", zeroline=False, tickvals=sorted(curve["change"].unique()))
    fig.update_yaxes(title="Plan cost", tickprefix="$", tickformat=",.0f", gridcolor=GRID, zeroline=False)
    _style(fig, 360)
    fig.update_layout(margin=dict(l=10, r=80, t=10, b=10))
    return fig


def cost_chart(r: PlanResult) -> go.Figure:
    services = [s for s in FAMILY if s in set(r.comparison["service"])]
    fig = go.Figure()
    for name, color in (("Baseline", NEUTRAL), ("Optimized", BRAND)):
        cost = r.comparison[r.comparison["plan"] == name].set_index("service")["cost"]
        values = [float(cost.get(s, 0)) for s in services]
        fig.add_bar(name=name, x=services, y=values, marker=dict(color=color, cornerradius=4),
                    text=[f"${v:,.0f}" if v else "" for v in values], textposition="outside",
                    textfont=dict(color=INK), cliponaxis=False,
                    hovertemplate="%{x}<br>" + name + ": $%{y:,.2f}<extra></extra>")
    fig.update_layout(
        barmode="group", bargap=0.5, bargroupgap=0.06, height=320, plot_bgcolor="#ffffff",
        paper_bgcolor="#ffffff", margin=dict(l=10, r=10, t=30, b=10), font=dict(color=MUTED),
        legend=dict(orientation="h", y=1.15, x=0),
        yaxis=dict(tickprefix="$", gridcolor=GRID, zeroline=False), xaxis=dict(linecolor="#c2c2c2"))
    return fig
