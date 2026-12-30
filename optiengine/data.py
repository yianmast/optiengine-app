"""Reference data container, order import and validation."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd

from .config import ALL_ZONES

DATA_DIR = Path(__file__).resolve().parents[1] / "data"

TABLES = {
    "customers": ["account", "location", "zip", "confirmed"],
    "transit_times": ["state", "mode", "transit_days"],
    "shipping_zones": ["zone", "state"],
    "pool_points": ["pool_point", "city", "zip", "states_served"],
    "tl_lane_rates": ["carrier_id", "origin_zip", "dest_zip3", "region_zone", "est_miles",
                      "ftl_rate_per_mile", "ftl_min_charge"],
    "ltl_base_rates": ["origin_zip", "dest_zip3", "region_zone", "est_miles", "freight_class",
                       "rate_l5c", "rate_5c", "rate_1m", "rate_2m", "rate_5m", "rate_10m"],
    "carrier_contracts": ["carrier_id", "dest_zip3", "discount_pct", "min_charge", "fak_ceiling"],
}
NUMERIC = {"transit_days", "est_miles", "ftl_rate_per_mile", "ftl_min_charge", "freight_class",
           "rate_l5c", "rate_5c", "rate_1m", "rate_2m", "rate_5m", "rate_10m", "discount_pct",
           "min_charge", "fak_ceiling"}
ZIP_WIDTH = {"zip": 5, "origin_zip": 5, "dest_zip3": 3}
KEYS = {
    "customers": ["location"],
    "transit_times": ["state", "mode"],
    "shipping_zones": ["state"],
    "pool_points": ["pool_point"],
    "tl_lane_rates": ["carrier_id", "origin_zip", "dest_zip3"],
    "ltl_base_rates": ["origin_zip", "dest_zip3", "freight_class"],
    "carrier_contracts": ["carrier_id", "dest_zip3"],
}

ORDER_COLUMNS = {
    "orderid": "order_id", "destzip": "dest_zip", "pallets": "pallets", "weight": "weight",
    "shipdate": "ship_date", "prefereddelivery": "preferred_delivery",
    "preferreddelivery": "preferred_delivery", "account": "account", "customer": "customer",
}
REQUIRED = ["order_id", "dest_zip", "pallets", "weight", "ship_date", "preferred_delivery",
            "account", "customer"]


@dataclass(frozen=True)
class Order:
    order_id: str
    account: str
    customer: str
    zip: str
    state: str
    pallets: int
    weight: float
    ship_date: date
    preferred: date

    @property
    def zip3(self) -> str:
        return self.zip[:3]


def clean_table(name: str, df: pd.DataFrame) -> pd.DataFrame:
    """Normalise headers and types. Raises ValueError with a readable message."""
    df = df.copy()
    df.columns = [str(c).strip().lower().replace(" ", "_") for c in df.columns]
    if name == "customers" and "confirmed" not in df.columns:
        df["confirmed"] = True
    missing = [c for c in TABLES[name] if c not in df.columns]
    if missing:
        raise ValueError(f"{name}: missing column(s) {', '.join(missing)}")
    df = df[TABLES[name]].dropna(how="all")
    for col in df.columns:
        if col == "confirmed":
            df[col] = df[col].map(lambda v: str(v).strip().lower() in ("true", "1", "yes"))
            continue
        if col in NUMERIC:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        else:
            df[col] = df[col].astype("string").str.strip().replace("", pd.NA)
            if col in ZIP_WIDTH:
                w = ZIP_WIDTH[col]
                df[col] = df[col].str.replace(r"\.0$", "", regex=True).str.zfill(w)
                bad = df[~df[col].str.fullmatch(rf"\d{{{w}}}").fillna(False).astype(bool)]
                if len(bad):
                    raise ValueError(f"{name}: invalid {col} in {len(bad)} row(s)")
        if df[col].isna().any():
            raise ValueError(f"{name}: {int(df[col].isna().sum())} blank or invalid {col} value(s)")
        if col in NUMERIC and (df[col] < 0).any():
            raise ValueError(f"{name}: negative {col}")
    if name == "carrier_contracts" and (df["discount_pct"] >= 1).any():
        raise ValueError("carrier_contracts: discount_pct must be a fraction below 1 (0.72 = 72%)")
    dup = df[df.duplicated(KEYS[name], keep=False)]
    if len(dup):
        first = ", ".join(str(v) for v in dup.iloc[0][KEYS[name]])
        raise ValueError(f"{name}: duplicate rows for the same key (first: {first})")
    return df.reset_index(drop=True)


@dataclass
class Dataset:
    customers: pd.DataFrame
    transit_times: pd.DataFrame
    shipping_zones: pd.DataFrame
    pool_points: pd.DataFrame
    tl_lane_rates: pd.DataFrame
    ltl_base_rates: pd.DataFrame
    carrier_contracts: pd.DataFrame
    zips: pd.DataFrame

    @property
    def tl_carriers(self) -> list[str]:
        return sorted(self.tl_lane_rates["carrier_id"].unique())

    @property
    def ltl_carriers(self) -> list[str]:
        return sorted(self.carrier_contracts["carrier_id"].unique())


def load_csv_table(name: str, folder: Path = DATA_DIR) -> pd.DataFrame:
    return clean_table(name, pd.read_csv(folder / f"{name}.csv", dtype=str))


def load_zips(folder: Path = DATA_DIR) -> pd.DataFrame:
    return pd.read_csv(
        folder / "zip_centroids.csv", dtype={"zip": str, "city": str, "state": str}
    ).set_index("zip")


def load_dataset(folder: Path = DATA_DIR) -> Dataset:
    return Dataset(**{t: load_csv_table(t, folder) for t in TABLES}, zips=load_zips(folder))


def read_orders(source, filename: str = "") -> pd.DataFrame:
    """Read an order file as text; validation happens in validate_orders."""
    name = (filename or str(source)).lower()
    raw = (pd.read_excel(source, dtype=str) if name.endswith((".xlsx", ".xls"))
           else pd.read_csv(source, dtype=str))
    raw = raw.dropna(how="all")
    raw.columns = [
        ORDER_COLUMNS.get(str(c).lower().replace(" ", "").replace("_", ""), str(c))
        for c in raw.columns
    ]
    missing = [c for c in REQUIRED if c not in raw.columns]
    if missing:
        raise ValueError("Order file is missing column(s): " + ", ".join(missing))
    return raw[REQUIRED].reset_index(drop=True)


@dataclass
class ValidatedOrders:
    orders: list[Order]          # valid and inside the chosen zone
    rejected: pd.DataFrame       # order_id, reason (zone could be this one or unknown)
    other_zones: pd.DataFrame    # valid orders outside the chosen zone
    new_customers: pd.DataFrame  # account, location, zip
    warnings: list[str]


def validate_orders(raw: pd.DataFrame, data: Dataset, zone: str) -> ValidatedOrders:
    from .dates import roll_weekend

    zone_of = dict(zip(data.shipping_zones["state"], data.shipping_zones["zone"]))
    if zone != ALL_ZONES and zone not in set(zone_of.values()):
        raise ValueError(f"Unknown shipping zone: {zone}")
    known = data.customers.set_index("location")
    duplicated = set(raw.loc[raw["order_id"].duplicated(keep=False), "order_id"].dropna())
    orders, rejected, others, new, warnings = [], [], [], {}, []

    for i, row in raw.iterrows():
        oid = str(row["order_id"]).strip() if pd.notna(row["order_id"]) else f"(row {i + 2})"
        blank = [c for c in REQUIRED if pd.isna(row[c]) or not str(row[c]).strip()]
        problems = [f"missing {', '.join(blank)}"] if blank else []
        if oid in duplicated:
            problems.append("duplicate order ID")

        z = "" if "dest_zip" in blank else str(row["dest_zip"]).strip().removesuffix(".0").zfill(5)
        state = data.zips["state"].get(z) if z else None
        if z and state is None:
            problems.append(f"ZIP {z} not found")

        pallets = pd.to_numeric(row["pallets"], errors="coerce")
        weight = pd.to_numeric(row["weight"], errors="coerce")
        if "pallets" not in blank and not (pallets > 0 and pallets == int(pallets)):
            problems.append("pallets must be a whole number above 0")
        if "weight" not in blank and not weight > 0:
            problems.append("weight must be above 0")
        ship = pd.to_datetime(row["ship_date"], errors="coerce")
        pref = pd.to_datetime(row["preferred_delivery"], errors="coerce")
        if "ship_date" not in blank and pd.isna(ship):
            problems.append("invalid ship date")
        if "preferred_delivery" not in blank and pd.isna(pref):
            problems.append("invalid delivery date")
        if pd.notna(ship) and pd.notna(pref) and pref < ship:
            problems.append("delivery date is before ship date")

        order_zone = zone_of.get(state) if state else None
        if state and order_zone is None:
            problems.append(f"state {state} is not in any shipping zone")
        if order_zone and zone not in (order_zone, ALL_ZONES):
            others.append({"order_id": oid, "zone": order_zone,
                           "note": "; ".join(problems)})
            continue
        if problems:
            rejected.append({"order_id": oid, "reason": "; ".join(problems)})
            continue

        ship_d, pref_d = ship.date(), pref.date()
        if roll_weekend(pref_d) != pref_d:
            warnings.append(f"{oid}: weekend delivery date moved to Monday")
            pref_d = roll_weekend(pref_d)
        account, customer = str(row["account"]).strip(), str(row["customer"]).strip()
        if customer not in known.index:
            if new.setdefault(customer, (account, z)) != (account, z):
                warnings.append(f"{oid}: new customer {customer} appears with different details")
        else:
            master = known.loc[customer]
            if master["zip"] != z:
                warnings.append(f"{oid}: ZIP {z} differs from {customer}'s saved ZIP {master['zip']}")
            if master["account"] != account:
                warnings.append(f"{oid}: account differs from {customer}'s saved account")
        orders.append(Order(oid, account, customer, z, state, int(pallets), float(weight),
                            ship_d, pref_d))

    return ValidatedOrders(
        orders,
        pd.DataFrame(rejected, columns=["order_id", "reason"]),
        pd.DataFrame(others, columns=["order_id", "zone", "note"]),
        pd.DataFrame([{"account": a, "location": c, "zip": z} for c, (a, z) in new.items()],
                     columns=["account", "location", "zip"]),
        warnings,
    )
