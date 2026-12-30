"""Packing lists for the warehouse: what goes on each truck, and in what order.

Trucks unload from the doors, so freight is loaded last stop first. Position 1 is at the nose;
positions fill two across toward the doors.
"""
from __future__ import annotations

import io
from dataclasses import dataclass
from datetime import date
from html import escape

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .config import LTL, MULTISTOP, PTL
from .engine import PlanResult

LINE_COLS = ["load_order", "stop", "order_id", "customer", "ship_to", "pallets", "weight", "positions",
             "deliver_on", "note"]
STOP_FILL = ["CCE3FD", "FFE0CC", "CCF1E9", "FDEBC2", "F9DCE8"]  # by stop number
STRICT_NOTE = "STRICT DATE"


@dataclass(frozen=True)
class Load:
    """One truck leaving the warehouse."""

    shipment_id: str
    type: str
    carrier: str
    ship_date: date
    destination: str
    stops: int
    pallets: int
    weight: float
    capacity: int
    lines: pd.DataFrame      # LINE_COLS, in loading order
    floor: tuple[int, ...]   # stop number at each position from the nose; empty for a shared trailer
    instruction: str


def _day(d) -> str:
    return f"{d:%a %b} {d.day}, {d.year}"


def _strict(o) -> bool:
    return bool(getattr(o, "strict_date", False) is True)


def _ship_to(o) -> str:
    return f"{o.city}, {o.state} {o.zip}"


def _orders(r: PlanResult) -> pd.DataFrame:
    """Assignments with the city of each delivery."""
    city = r.stops.drop_duplicates("zip").set_index("zip")["city"]
    return r.assignments.assign(city=r.assignments["zip"].map(city))


def truck_loads(r: PlanResult) -> list[Load]:
    """Every truck loaded at the warehouse, except LTL pickups, by ship date."""
    orders, found = _orders(r), []
    ships = r.shipments[(r.shipments["type"] != "Pool outbound") & (r.shipments["service"] != LTL)]
    for s in ships.sort_values(["ship_date", "shipment_id"]).itertuples():
        inbound = s.type == "Pool inbound"
        mine = orders[orders["inbound_shipment_id" if inbound else "shipment_id"] == s.shipment_id]
        stop_of = {oid: st.stop for st in r.stops[r.stops["shipment_id"] == s.shipment_id].itertuples()
                   for oid in st.orders.split(", ")}
        mine = mine.assign(stop=mine["order_id"].map(stop_of))
        if inbound:
            # Everything comes off together. Grouping by the next carrier saves sorting at the pool.
            mine = mine.assign(next=mine["carrier"].str.split(" + ", regex=False).str[-1])
            mine = mine.sort_values(["next", "zip", "order_id"])
            pool = mine["pool_point"].iloc[0]
            instruction = (f"Everything unloads at {pool}. Keep each LTL carrier's freight together, "
                           "in the order listed.")
        else:
            mine = mine.sort_values(["stop", "order_id"], ascending=[False, True])
            instruction = ("LAST IN, FIRST OUT. Load from the top of this list: the last stop goes in "
                           f"first, at the nose. Stop 1 goes in last, at the doors."
                           if s.service == MULTISTOP else
                           "Shared trailer. Keep this freight together; the driver decides where it sits."
                           if s.service == PTL else "One delivery. Load in the order listed.")
        rows, floor, at = [], [], 1
        for n, o in enumerate(mine.itertuples(), 1):
            end = at + o.pallets - 1
            notes = [STRICT_NOTE] if _strict(o) else []
            if inbound:
                notes.append(f"Next: {o.next}")
            rows.append([n, o.stop, o.order_id, o.customer, _ship_to(o), o.pallets, o.weight,
                         "" if s.service == PTL else f"{at}-{end}" if end > at else str(at),
                         o.planned_delivery, " · ".join(notes)])
            floor += [o.stop] * o.pallets
            at = end + 1
        full = pd.notna(s.pallet_utilization) and s.pallet_utilization > 0
        capacity = round(s.pallets / s.pallet_utilization) if full else s.pallets
        found.append(Load(s.shipment_id, s.type, s.carrier, s.ship_date, s.destination, s.stops, s.pallets,
                          s.weight, capacity, pd.DataFrame(rows, columns=LINE_COLS),
                          () if s.service == PTL else tuple(floor), instruction))
    return found


def ltl_pickups(r: PlanResult) -> pd.DataFrame:
    """Orders to stage for LTL carriers, grouped by day and carrier."""
    o = _orders(r)
    o = o[o["service"] == LTL].sort_values(["planned_ship", "carrier", "shipment_id", "order_id"])
    return pd.DataFrame([[x.planned_ship, x.carrier, x.shipment_id, x.order_id, x.customer, _ship_to(x),
                          x.pallets, x.weight, x.planned_delivery, STRICT_NOTE if _strict(x) else ""]
                         for x in o.itertuples()],
                        columns=["ship_date", "carrier", "shipment_id", "order_id", "customer", "ship_to",
                                 "pallets", "weight", "deliver_on", "note"])


def pool_handoffs(r: PlanResult) -> pd.DataFrame:
    """What each pool point does with the freight after it arrives."""
    leaves = r.shipments.set_index("shipment_id")["ship_date"]
    arrives = r.stops.set_index("shipment_id")["arrival"]
    o = _orders(r)
    o = o[o["inbound_shipment_id"].notna()].assign(next=lambda d: d["carrier"].str.split(" + ", regex=False).str[-1])
    o = o.sort_values(["pool_point", "inbound_shipment_id", "next", "zip", "order_id"])
    return pd.DataFrame([[x.pool_point, x.inbound_shipment_id, arrives[x.inbound_shipment_id], x.next,
                          leaves[x.shipment_id], x.shipment_id, x.order_id, x.customer, _ship_to(x), x.pallets,
                          x.weight, x.planned_delivery, STRICT_NOTE if _strict(x) else ""] for x in o.itertuples()],
                        columns=["pool_point", "inbound_truck", "truck_arrives", "ltl_carrier", "ships_out",
                                 "shipment_id", "order_id", "customer", "ship_to", "pallets", "weight",
                                 "deliver_on", "note"])


def trailer_html(load: Load) -> str:
    """The trailer floor from above, nose on the left."""
    def cell(i: int) -> str:
        if i >= load.capacity:
            return "<td style='border:none'></td>"
        stop = load.floor[i] if i < len(load.floor) else None
        fill = f"#{STOP_FILL[(stop - 1) % len(STOP_FILL)]}" if stop else "#ffffff"
        text = f"<b>{i + 1}</b><br>{'Stop ' + str(stop) if stop else 'empty'}"
        return (f"<td style='border:1px solid #c2c2c2;background:{fill};padding:4px 6px;text-align:center;"
                f"font:11px sans-serif;color:#191919;min-width:44px'>{text}</td>")
    side = "<td rowspan='2' style='border:none;font:12px sans-serif;color:#666;padding:0 8px'>{}</td>"
    columns = (load.capacity + 1) // 2
    top = side.format("Nose") + "".join(cell(2 * c) for c in range(columns)) + side.format("Doors")
    bottom = "".join(cell(2 * c + 1) for c in range(columns))
    return (f"<div style='overflow-x:auto' title='{escape(load.shipment_id)}'><table style='border-collapse:"
            f"collapse'><tr>{top}</tr><tr>{bottom}</tr></table></div>")


# ---------- workbook ----------

THIN = Border(*(Side(style="thin", color="999999"),) * 4)
HEAD = PatternFill("solid", fgColor="E7EBEF")
BOLD = Font(bold=True)


def _table(ws, row: int, headers: list[str], rows: list[list], widths: list[int] | None = None) -> int:
    for c, h in enumerate(headers, 1):
        x = ws.cell(row, c, h)
        x.font, x.fill, x.border = BOLD, HEAD, THIN
        x.alignment = Alignment(wrap_text=True, vertical="center")
        if widths:
            ws.column_dimensions[get_column_letter(c)].width = widths[c - 1]
    for line in rows:
        row += 1
        for c, v in enumerate(line, 1):
            x = ws.cell(row, c, _day(v) if isinstance(v, date) else v)
            x.border = THIN
            x.alignment = Alignment(wrap_text=True, vertical="center")
            if isinstance(v, str) and STRICT_NOTE in v:
                x.font = BOLD
            if isinstance(v, float):
                x.number_format = "#,##0"
    return row


def _page(ws, landscape: bool = True) -> None:
    ws.page_setup.orientation = "landscape" if landscape else "portrait"
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_margins.left = ws.page_margins.right = 0.4
    ws.oddFooter.center.text = "&A   page &P of &N"


def _load_sheet(wb: Workbook, load: Load) -> None:
    ws = wb.create_sheet(load.shipment_id)
    _page(ws, landscape=False)
    ws["A1"] = f"Load sheet {load.shipment_id}: {load.type}"
    ws["A1"].font = Font(bold=True, size=16)
    facts = [("Ship date", _day(load.ship_date), "Trailer no."), ("Carrier", load.carrier, "Seal no."),
             ("Final stop", load.destination, "Loaded by"),
             ("Load", f"{load.pallets} pallets, {load.weight:,.0f} lb, {load.stops} stop(s)", "Checked by")]
    for i, (k, v, blank) in enumerate(facts, 3):
        ws.cell(i, 1, k).font = BOLD
        ws.cell(i, 3, v)
        ws.cell(i, 6, blank).font = BOLD
        ws.cell(i, 9).border = ws.cell(i, 10).border = Border(bottom=Side(style="thin"))
    ws["A8"] = load.instruction
    ws["A8"].font = Font(bold=True, size=12)
    ws["A8"].alignment = Alignment(wrap_text=True, vertical="center")
    ws.merge_cells("A8:K8")
    ws.row_dimensions[8].height = 36
    end = _table(ws, 10, ["Load", "Stop", "Order", "Customer", "Ship to", "Pallets", "Weight (lb)",
                          "Floor positions", "Deliver on", "Note", "Loaded"],
                 [[*line, ""] for line in load.lines.itertuples(index=False, name=None)],
                 [7, 7, 15, 17, 25, 9, 11, 11, 18, 18, 9])
    for i, stop in enumerate(load.lines["stop"], 11):
        ws.cell(i, 2).fill = PatternFill("solid", fgColor=STOP_FILL[(stop - 1) % len(STOP_FILL)])
    if load.floor:
        row = end + 2
        ws.cell(row, 1, "Trailer floor from above").font = BOLD
        ws.cell(row + 1, 4, "NOSE (load first)").font = BOLD
        for i in range(load.capacity):
            stop = load.floor[i] if i < len(load.floor) else None
            x = ws.cell(row + 2 + i // 2, 4 + i % 2, f"{i + 1}: stop {stop}" if stop else f"{i + 1}: empty")
            x.border, x.alignment = THIN, Alignment(horizontal="center")
            if stop:
                x.fill = PatternFill("solid", fgColor=STOP_FILL[(stop - 1) % len(STOP_FILL)])
        ws.cell(row + 2 + (load.capacity + 1) // 2, 4, "DOORS (unload first)").font = BOLD


def packing_lists(r: PlanResult) -> bytes:
    """One workbook to print: a schedule, a load sheet per truck, LTL pickups and pool handoffs."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Schedule"
    _page(ws)
    ws["A1"] = f"Warehouse schedule: {r.summary['zone']}"
    ws["A1"].font = Font(bold=True, size=16)
    loads, pickups, handoffs = truck_loads(r), ltl_pickups(r), pool_handoffs(r)
    lines = [[x.ship_date, x.type, x.carrier, x.shipment_id, len(x.lines), x.pallets, float(x.weight),
              x.destination, f"Sheet {x.shipment_id}"] for x in loads]
    lines += [[day, "LTL pickup", carrier, "", len(g), int(g["pallets"].sum()), float(g["weight"].sum()),
               "Various", "Sheet LTL pickups"] for (day, carrier), g in pickups.groupby(["ship_date", "carrier"])]
    _table(ws, 3, ["Ship date", "What", "Carrier", "Shipment", "Orders", "Pallets", "Weight (lb)",
                   "Final stop", "Details"], sorted(lines, key=lambda x: (x[0], x[1], x[2], x[3])),
           [18, 18, 13, 11, 9, 9, 12, 28, 20])
    ws.freeze_panes = "A4"
    for load in loads:
        _load_sheet(wb, load)
    if len(pickups):
        ws = wb.create_sheet("LTL pickups")
        _page(ws)
        _table(ws, 1, ["Ship date", "Carrier", "Shipment", "Order", "Customer", "Ship to", "Pallets", "Weight (lb)",
                       "Deliver on", "Note", "Staged"],
               [[*x, ""] for x in pickups.itertuples(index=False, name=None)],
               [18, 11, 11, 15, 17, 27, 9, 12, 18, 15, 9])
        ws.freeze_panes, ws.print_title_rows = "A2", "1:1"
    if len(handoffs):
        ws = wb.create_sheet("Pool points")
        _page(ws)
        _table(ws, 1, ["Pool point", "Inbound truck", "Truck arrives", "LTL carrier", "Ships out", "Shipment", "Order",
                       "Customer", "Ship to", "Pallets", "Weight (lb)", "Deliver on", "Note"],
               [list(x) for x in handoffs.itertuples(index=False, name=None)],
               [12, 10, 18, 11, 18, 11, 15, 17, 25, 9, 11, 18, 15])
        ws.freeze_panes, ws.print_title_rows = "A2", "1:1"
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
