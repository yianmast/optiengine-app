"""Prices, dates, restrictions and validation, checked against hand-worked values."""
import dataclasses
from datetime import date

import pandas as pd
import pytest

from optiengine.config import RunInputs, Settings
from optiengine.data import clean_table, validate_orders
from optiengine.dates import (add_business_days, arrival, business_days_between, in_window,
                              ship_dates)
from optiengine.pricing import Pricer
from optiengine.restrictions import Rules

MON = date(2027, 1, 18)


def pricer_with(data, ltl_fuel=25.0, tl_fuel=0.5, settings=Settings(), **contract):
    """One simple lane: 1000 miles at $2/mile; LTL $100/cwt under 500 lb, $50/cwt 1000-1999 lb."""
    lane = pd.DataFrame([dict(carrier_id="T", origin_zip="60126", dest_zip3="999", region_zone="x",
                              est_miles=1000, ftl_rate_per_mile=2.0, ftl_min_charge=650)])
    base = pd.DataFrame([dict(origin_zip="60126", dest_zip3="999", region_zone="x", est_miles=1000,
                              freight_class=c, rate_l5c=100 * m, rate_5c=80 * m, rate_1m=50 * m,
                              rate_2m=40 * m, rate_5m=30 * m, rate_10m=20 * m)
                         for c, m in ((85, 1), (70, 0.5))])
    terms = dict(carrier_id="L", dest_zip3="999", discount_pct=0.8, min_charge=120, fak_ceiling=0)
    contracts = pd.DataFrame([terms | contract])
    small = dataclasses.replace(data, tl_lane_rates=lane, ltl_base_rates=base,
                                carrier_contracts=contracts)
    return Pricer(small, RunInputs("Zone 1", tl_fuel, ltl_fuel), settings)


def test_ltl_minimum_applies_before_fuel(data):
    # 400 lb: 4 cwt * $100 * 20% = $80 -> minimum $120, then 25% fuel = $150
    assert pricer_with(data).ltl("L", "60126", "999", 400).total == 150.00


def test_ltl_discount_and_fuel(data):
    # 1500 lb: 15 cwt * $50 * 20% = $150, plus 25% = $187.50
    assert pricer_with(data).ltl("L", "60126", "999", 1500).total == 187.50


@pytest.mark.parametrize("weight,rate", [(499.9, 100), (500, 80), (999, 80), (1000, 50), (2000, 40),
                                         (5000, 30), (10000, 20)])
def test_ltl_weight_breaks(data, weight, rate):
    p = pricer_with(data, ltl_fuel=0, min_charge=0).ltl("L", "60126", "999", weight)
    assert p.total == pytest.approx(weight / 100 * rate * 0.2, abs=0.01)


def test_class_ceiling_caps_and_zero_means_no_cap(data):
    base = pricer_with(data, ltl_fuel=0).ltl("L", "60126", "999", 9000).total
    capped = pricer_with(data, ltl_fuel=0, fak_ceiling=70).ltl("L", "60126", "999", 9000).total
    above = pricer_with(data, ltl_fuel=0, fak_ceiling=100).ltl("L", "60126", "999", 9000).total
    assert (base, capped, above) == (540, 270, 540)


def test_ftl_fuel_is_added_after_minimum(data):
    p = pricer_with(data)
    assert p.ftl("T", "999").total == 2500          # 1000*2 + 1000*0.5
    lane = p.tl[("T", "60126", "999")]
    p.tl[("T", "60126", "999")] = lane._replace(est_miles=100)
    assert p.ftl("T", "999").total == 700           # min 650 + 100*0.5


def test_multistop_price_uses_total_miles_and_extra_stops(data):
    # 1040 miles * (2 + 0.5) + 2 extra stops * 75
    assert pricer_with(data).ftl("T", "999", 40, 2).total == 2750


def test_ptl_formula_and_minimum(data):
    p = pricer_with(data)
    assert p.ptl("T", "999", 18, 9000).total == pytest.approx(1.15 * 2500 * 36 / 53, abs=0.02)
    assert p.ptl("T", "999", 10, 36000).total == pytest.approx(1.15 * 2500 * 0.8, abs=0.02)
    assert p.ptl("T", "999", 7, 4000).total == 1000  # formula gives 30%, minimum is 40%


def test_missing_rate_is_none_not_a_guess(data):
    p = pricer_with(data)
    assert p.ftl("T", "111") is None and p.ptl("T", "111", 8, 1) is None
    assert p.ltl("L", "60126", "111", 500) is None


def test_weekend_arrivals_wait_for_monday():
    assert arrival(MON, 4) == date(2027, 1, 22)
    assert arrival(MON, 5) == arrival(MON, 6) == arrival(MON, 7) == date(2027, 1, 25)


def test_business_day_arithmetic():
    fri = date(2027, 1, 22)
    assert add_business_days(fri, 1) == date(2027, 1, 25)
    assert business_days_between(fri, date(2027, 1, 26)) == 2
    assert business_days_between(date(2027, 1, 26), fri) == -2
    assert ship_dates(fri, 2) == [fri, date(2027, 1, 25), date(2027, 1, 26)]


def test_delivery_window_limits_early_and_late_equally():
    pref = date(2027, 1, 25)
    ok = [d for d in range(18, 31) if date(2027, 1, d).weekday() < 5
          and in_window(date(2027, 1, d), pref, False, 2)]
    assert ok == [21, 22, 25, 26, 27]
    assert in_window(pref, pref, True, 2)
    assert not in_window(date(2027, 1, 22), pref, True, 2)
    assert not in_window(date(2027, 1, 26), pref, True, 2)


def rule(scope, value, effect, carrier="*", service="*"):
    return dict(scope=scope, scope_value=value, effect=effect, carrier_id=carrier, service=service)


def test_restriction_precedence():
    r = Rules([rule("account", "A", "deny", "X"), rule("location", "A1", "allow", "X"),
               rule("all", "", "deny", "Z", "PTL"), rule("location", "A1", "allow", "Z"),
               rule("location", "A3", "deny", service="MULTISTOP")])
    assert r.denied("A", "A2", "X", "LTL") and r.denied("A", "A2", "X", "FTL")
    assert r.denied("A", "A1", "X", "LTL") is None             # location exception wins
    assert r.denied("B", "B1", "X", "LTL") is None
    assert r.denied("A", "A1", "Z", "PTL")                      # "everyone" cannot be overridden
    assert r.denied("B", "B1", "Z", "FTL") is None
    assert r.denied("A", "A3", "Y", "MULTISTOP") and not r.denied("A", "A3", "Y", "FTL")


def test_strict_date_location_overrides_account():
    r = Rules([], [dict(scope="account", scope_value="A", rule="strict"),
                   dict(scope="location", scope_value="A1", rule="flexible")])
    assert r.is_strict("A", "A2") and not r.is_strict("A", "A1") and not r.is_strict("B", "B1")


def test_validation_reports_every_bad_row(data):
    good = dict(order_id="1", dest_zip="90001", pallets="2", weight="900", ship_date="1/18/2027",
                preferred_delivery="1/22/2027", account="N", customer="N1")
    rows = [good, good | dict(order_id="2", dest_zip="00000"), good | dict(order_id="3", weight=None),
            good | dict(order_id="4", pallets="2.5"), good | dict(order_id="5"),
            good | dict(order_id="5"), good | dict(order_id="6", dest_zip="60601"),
            good | dict(order_id="7", preferred_delivery="soon")]
    v = validate_orders(pd.DataFrame(rows), data, "Zone 1")
    assert [o.order_id for o in v.orders] == ["1"]
    assert sorted(v.rejected["order_id"]) == ["2", "3", "4", "5", "5", "7"]
    assert list(v.other_zones["order_id"]) == ["6"]
    assert v.new_customers.to_dict("records") == [dict(account="N", location="N1", zip="90001")]


def test_bad_reference_tables_are_refused(data):
    with pytest.raises(ValueError, match="duplicate"):
        clean_table("customers", pd.concat([data.customers.head(1)] * 2))
    with pytest.raises(ValueError, match="fraction"):
        clean_table("carrier_contracts", data.carrier_contracts.head(1).assign(discount_pct=72))
    with pytest.raises(ValueError, match="missing column"):
        clean_table("customers", data.customers[["account"]])


def test_settings_round_trip_keeps_decimals():
    s = Settings(freight_class=77.5, stop_fee=80.25)
    assert Settings.from_dict(s.to_dict()) == s
    assert Settings.from_dict({"freight_class": "77.5"}).freight_class == 77.5
