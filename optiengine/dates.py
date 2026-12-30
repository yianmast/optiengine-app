"""Calendar rules: calendar-day transit, weekend arrivals wait until Monday."""
from __future__ import annotations

from datetime import date, timedelta


def roll_weekend(d: date) -> date:
    return d + timedelta(days=max(0, 7 - d.weekday())) if d.weekday() >= 5 else d


def arrival(ship: date, transit_days: int) -> date:
    return roll_weekend(ship + timedelta(days=int(transit_days)))


def add_business_days(d: date, n: int) -> date:
    for _ in range(n):
        d = roll_weekend(d + timedelta(days=1))
    return d


def business_days_between(a: date, b: date) -> int:
    """Signed number of weekdays from a to b (0 when equal)."""
    if a == b:
        return 0
    if b < a:
        return -business_days_between(b, a)
    return sum((a + timedelta(days=i)).weekday() < 5 for i in range(1, (b - a).days + 1))


def ship_dates(ship: date, max_delay: int) -> list[date]:
    first = roll_weekend(ship)
    return [add_business_days(first, n) for n in range(max_delay + 1)]


def in_window(delivery: date, preferred: date, strict: bool, flex: int) -> bool:
    if strict:
        return delivery == preferred
    return abs(business_days_between(preferred, delivery)) <= flex
