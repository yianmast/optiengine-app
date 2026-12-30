"""Saved-run format, exports, and the real screens driven through Streamlit's test runner."""
import io
import json

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from optiengine.config import RunInputs, Settings
from optiengine.engine import run_plan
from optiengine.report import (cost_chart, dataset_from_snapshot, plan_map, result_from_dict,
                               result_to_dict, snapshot, to_excel)
from optiengine.roads import RoadBook
from conftest import ROOT

INPUTS = RunInputs("Zone 1", 0.5, 25)


@pytest.fixture(scope="module")
def result(data, week1):
    return run_plan(week1, data, INPUTS, Settings(), roads=RoadBook(data.zips))


def test_saved_run_survives_json(result):
    back = result_from_dict(json.loads(json.dumps(result_to_dict(result))))
    assert back.summary == result.summary
    pd.testing.assert_frame_equal(back.assignments, result.assignments, check_dtype=False)
    pd.testing.assert_frame_equal(back.shipments, result.shipments, check_dtype=False)


def test_saved_run_can_be_repeated_exactly(result, data, week1):
    saved = json.loads(json.dumps(snapshot(data, week1)))
    again = run_plan(week1, dataset_from_snapshot(saved), INPUTS, Settings(),
                     roads=RoadBook(data.zips))
    assert again.summary["total_cost"] == result.summary["total_cost"]
    assert again.new_customers.empty


def test_excel_map_and_chart(result, data):
    book = pd.read_excel(io.BytesIO(to_excel(result)), sheet_name=None)
    assert len(book["Order assignment"]) == result.summary["orders_assigned"]
    assert "Multistop FTL" in plan_map(result, data.zips).get_root().render()
    assert len(cost_chart(result).data) == 2


def test_boolean_settings_survive_text_storage():
    assert Settings.from_dict({"combine_same_location": "False"}).combine_same_location is False
    assert Settings.from_dict({"combine_same_location": "True"}).combine_same_location is True


def app():
    at = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=40)
    at.secrets["openrouteservice"] = {}  # tests never use the real key
    at.run()
    assert not at.exception
    return at


def test_load_plan_screen_runs_a_plan(result):
    at = app()
    at.radio(key="source").set_value("Sample orders").run()
    assert len(at.selectbox(key="sample").options) == 7
    at.selectbox(key="zone").set_value("Zone 1").run()
    optimize = next(b for b in at.button if b.label == "Optimize")
    assert optimize.disabled                                       # fuel is mandatory
    at.number_input(key="tl_fuel").set_value(0.5)
    at.number_input(key="ltl_fuel").set_value(25.0).run()
    next(b for b in at.button if b.label == "Optimize").click().run()
    assert not at.exception
    shown = {m.label: m.value for m in at.metric}
    assert shown["Total cost"] == f"${result.summary['total_cost']:,.0f}"
    assert shown["Orders assigned"] == "67 of 67"
    at.switch_page("ui/saved_plans.py").run()
    assert not at.exception and {m.label: m.value for m in at.metric} == shown


def test_rule_can_be_added_on_the_constraints_screen():
    at = app()
    at.switch_page("ui/constraints.py").run()
    assert not at.exception
    at.selectbox(key="rule_value").set_value("Customer LQ").run()
    at.selectbox(key="rule_carrier").set_value("CARR_C").run()
    at.button(key="rule_add").click().run()
    assert not at.exception
    saved = at.session_state["memory_store"].table("restrictions").to_dict("records")
    assert saved == [dict(scope="account", scope_value="Customer LQ", effect="deny",
                          carrier_id="CARR_C", service="*")]


def test_settings_can_be_saved():
    at = app()
    at.switch_page("ui/constraints.py").run()
    next(n for n in at.number_input if n.label == "Fee per extra stop ($)").set_value(90.0)
    next(b for b in at.button if b.label == "Save settings").click().run()
    assert not at.exception
    stored = at.session_state["memory_store"].table("app_settings").set_index("name")["value"]
    assert Settings.from_dict(stored.to_dict()) == Settings(stop_fee=90.0)


def test_rates_screen_opens():
    at = app()
    at.switch_page("ui/rates.py").run()
    assert not at.exception


def test_demo_runs_in_one_click_and_can_be_accepted():
    at = app()
    next(b for b in at.button if b.label == "Try the demo").click().run()
    assert not at.exception
    assert {m.label: m.value for m in at.metric}["Orders assigned"] == "51 of 51"
    assert not any(b.label == "Try the demo" for b in at.button)
    text = " ".join(m.value for m in at.markdown)
    assert "Customer ABQ: strict delivery date" in text and "Customer LQ: blocks CARR_C" in text
    store = at.session_state["memory_store"]
    assert store.table("restrictions").empty and store.table("delivery_rules").empty  # this run only
    a = at.session_state["plan"][0].assignments
    abq = a[a["account"].isin(["Customer ABQ", "Customer ZJ"])]
    assert abq["strict_date"].all() and (abq["planned_delivery"] == abq["preferred_delivery"]).all()
    assert not a[a["account"] == "Customer LQ"]["carrier"].str.contains("CARR_C").any()
    assert not a[a["account"] == "Customer BH"]["carrier"].str.contains("TL_APEX").any()

    assert not any("Packing" in s.value for s in at.subheader)
    at.button(key="plan_accept").click().run()
    assert not at.exception and any("Packing lists" == s.value for s in at.subheader)
    assert store.list_documents("runs")[0]["name"].startswith("Accepted · Demo")
    at.switch_page("ui/saved_plans.py").run()
    assert not at.exception and any("accepted" in s.value for s in at.success)
    at.switch_page("ui/sensitivity.py").run()
    assert not at.exception


def test_repeating_the_demo_keeps_one_copy():
    at = app()
    for _ in range(2):
        next(b for b in at.button if b.label == "Try the demo").click().run()
        at.session_state["plan"] = None
        at.run()
    assert len(at.session_state["memory_store"].list_documents("runs")) == 1
