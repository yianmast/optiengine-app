"""Deny-list logic.

A rule is a dict:
  scope        "all" | "account" | "location"
  scope_value  account or location name (ignored for "all")
  effect       "deny" | "allow"   ("allow" = exception to an account rule)
  carrier_id   carrier or "*"
  service      service or "*"

Precedence: "all" denies always apply. A location rule overrides account rules.
Within one level a deny beats an allow.
"""
from __future__ import annotations

from .config import ANY


class Rules:
    def __init__(self, restrictions: list[dict] | None = None, delivery: list[dict] | None = None):
        self.restrictions = list(restrictions or [])
        self.delivery = {
            (r["scope"], r["scope_value"]): r["rule"] == "strict" for r in (delivery or [])
        }
        self._by_scope: dict[tuple, list[dict]] = {}
        for r in self.restrictions:
            key = ("all", "") if r["scope"] == "all" else (r["scope"], r["scope_value"])
            self._by_scope.setdefault(key, []).append(r)

    def _effect(self, key: tuple, carrier: str, service: str) -> str | None:
        effects = {
            r["effect"]
            for r in self._by_scope.get(key, [])
            if r["carrier_id"] in (ANY, carrier) and r["service"] in (ANY, service)
        }
        return "deny" if "deny" in effects else "allow" if "allow" in effects else None

    def denied(self, account: str, location: str, carrier: str, service: str) -> str | None:
        """Return why the combination is blocked, or None when it is allowed."""
        what = f"{carrier} on {service}"
        if self._effect(("all", ""), carrier, service) == "deny":
            return f"{what} blocked for everyone"
        at_location = self._effect(("location", location), carrier, service)
        if at_location == "deny":
            return f"{what} blocked by {location}"
        if at_location == "allow":
            return None
        if self._effect(("account", account), carrier, service) == "deny":
            return f"{what} blocked by account {account}"
        return None

    def is_strict(self, account: str, location: str) -> bool:
        return self.delivery.get(
            ("location", location), self.delivery.get(("account", account), False)
        )
