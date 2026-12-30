"""Pieces shared by the pages."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from optiengine.config import ANY, SERVICES, Settings
from optiengine.data import load_zips
from optiengine.roads import RoadBook, RouteService
from optiengine.storage import MemoryStore, Store, SupabaseStore

EVERY = "All"


@st.cache_resource(show_spinner="Connecting to the database…")
def _supabase(url: str, key: str) -> SupabaseStore:
    return SupabaseStore.connect(url, key)


def _secrets(section: str) -> dict:
    try:
        return dict(st.secrets.get(section, {}))
    except FileNotFoundError:
        return {}


@st.cache_resource(show_spinner=False)
def _roads(key: str | None, _store: Store | None) -> RoadBook:
    return RoadBook(load_zips(), RouteService(key) if key else None, _store)


def get_roads(store: Store) -> RoadBook:
    return _roads(_secrets("openrouteservice").get("key"), store if store.persistent else None)


def get_store() -> Store:
    secrets = _secrets("supabase")
    if secrets.get("url") and secrets.get("key"):
        return _supabase(secrets["url"], secrets["key"])
    return st.session_state.setdefault("memory_store", MemoryStore())


def get_settings(store: Store) -> Settings:
    rows = store.table("app_settings")
    return Settings.from_dict(dict(zip(rows["name"], rows["value"])))


def run_rules() -> dict[str, list[dict]]:
    """Rules that apply to the current run only."""
    return st.session_state.setdefault("run_rules", {"restrictions": [], "delivery_rules": []})


def flash(message: str) -> None:
    st.session_state["flash"] = message


def show_flash() -> None:
    if message := st.session_state.pop("flash", None):
        st.toast(message, icon=":material/check:")


def version(key: str, bump: bool = False) -> int:
    """Widget keys include this number, so bumping it resets an editor."""
    k = f"version_{key}"
    st.session_state[k] = st.session_state.get(k, 0) + bump
    return st.session_state[k]


def save(store: Store, name: str, df: pd.DataFrame, message: str, *reset: str) -> None:
    try:
        store.save_table(name, df)
    except ValueError as e:
        st.error(str(e))
        return
    for key in (name, *reset):
        version(key, bump=True)
    flash(message)
    st.rerun()


def table_editor(store: Store, name: str, view: pd.DataFrame, rest: pd.DataFrame | None = None,
                 config: dict | None = None, height: int | str = "auto") -> None:
    """Edit, add or delete rows of `view`; rows in `rest` are kept as they are."""
    edited = st.data_editor(view, num_rows="dynamic", width="stretch", hide_index=True,
                            height=height, column_config=config,
                            key=f"edit_{name}_{version(name)}")
    if st.button("Save changes", key=f"save_{name}", type="primary"):
        full = edited if rest is None else pd.concat([rest, edited], ignore_index=True)
        save(store, name, full, "Changes saved")


def rule_form(store: Store, key: str, default_run_only: bool = False) -> None:
    customers = store.table("customers")
    kinds = ["Block a carrier or service", "Exception to an account block",
             "Strict delivery date", "Flexible delivery date"]
    a, b, c = st.columns(3)
    kind = a.selectbox("Rule", kinds, key=f"{key}_kind")
    is_block = kind == kinds[0]
    who = b.selectbox("Applies to", ["Account", "Location"] + (["Everyone"] if is_block else [])
                      if kind != kinds[1] else ["Location"], key=f"{key}_who")
    options = {"Account": sorted(customers["account"].unique()),
               "Location": sorted(customers["location"])}.get(who, [])
    value = c.selectbox(who, options, index=None, placeholder="Type to search", key=f"{key}_value",
                        disabled=who == "Everyone")
    carrier = service = EVERY
    d, e, f = st.columns(3)
    if kind in kinds[:2]:
        carriers = sorted(set(store.table("tl_lane_rates")["carrier_id"])
                          | set(store.table("carrier_contracts")["carrier_id"]))
        carrier = d.selectbox("Carrier", [EVERY, *carriers], key=f"{key}_carrier")
        service = e.selectbox("Service", [EVERY, *SERVICES], key=f"{key}_service")
    scope = f.radio("Keep for", ["All future runs", "This run only"], index=int(default_run_only),
                    horizontal=True, key=f"{key}_keep")

    if st.button("Add rule", key=f"{key}_add", type="primary"):
        if who != "Everyone" and not value:
            st.error(f"Choose the {who.lower()} this rule is for.")
            return
        row = {"scope": {"Everyone": "all"}.get(who, who.lower()), "scope_value": value or ""}
        if kind in kinds[:2]:
            table = "restrictions"
            row |= {"effect": "deny" if is_block else "allow",
                    "carrier_id": ANY if carrier == EVERY else carrier,
                    "service": ANY if service == EVERY else service}
        else:
            table = "delivery_rules"
            row["rule"] = "strict" if kind == kinds[2] else "flexible"
        if scope == "This run only":
            if row not in run_rules()[table]:
                run_rules()[table].append(row)
        else:
            store.upsert(table, pd.DataFrame([row]))
            version(table, bump=True)
        flash("Rule added")
        st.rerun()


def describe(rule: dict) -> str:
    who = "Everyone" if rule["scope"] == "all" else rule["scope_value"]
    if "rule" in rule:
        return f"{who}: {rule['rule']} delivery date"
    verb = "blocks" if rule["effect"] == "deny" else "allows"
    carrier = "all carriers" if rule["carrier_id"] == ANY else rule["carrier_id"]
    service = "all services" if rule["service"] == ANY else rule["service"]
    return f"{who}: {verb} {carrier} on {service}"


def run_rule_list(key: str) -> None:
    rules = [(t, i, r) for t, rows in run_rules().items() for i, r in enumerate(rows)]
    if not rules:
        st.caption("No rules for this run only.")
    for table, i, r in rules:
        left, right = st.columns([6, 1], vertical_alignment="center")
        left.write(describe(r))
        if right.button("Remove", key=f"{key}_rm_{table}_{i}"):
            run_rules()[table].pop(i)
            st.rerun()
