"""Storage tests. FakeClient imitates the small part of the Supabase client we use."""
from types import SimpleNamespace

import pandas as pd
import pytest

from optiengine.data import TABLES
from optiengine.storage import ALL_KEYS, MemoryStore, SupabaseStore


class FakeQuery:
    def __init__(self, db, name):
        self.db, self.name, self.filters, self.window, self.action = db, name, [], None, "select"

    def select(self, *_): return self
    def order(self, *_, **__): return self
    def limit(self, n): self.window = (0, n - 1); return self
    def range(self, a, b): self.window = (a, min(b, a + 999)); return self
    def in_(self, col, values): self.filters.append(lambda r: r[col] in values); return self
    def delete(self): self.action = "delete"; return self

    def upsert(self, records, on_conflict):
        self.action, self.records, self.keys = "upsert", records, on_conflict.split(",")
        return self

    def execute(self):
        rows = self.db.rows.setdefault(self.name, [])
        if self.action == "upsert":
            self.db.written += len(self.records)
            index = {tuple(r[k] for k in self.keys): r for r in rows}
            for rec in self.records:
                key = tuple(rec[k] for k in self.keys)
                if key in index:
                    index[key].update(rec)
                else:
                    self.db.next_id += 1
                    rows.append({"id": self.db.next_id, **rec})
            return SimpleNamespace(data=[])
        if self.action == "delete":
            self.db.rows[self.name] = [r for r in rows if not all(f(r) for f in self.filters)]
            return SimpleNamespace(data=[])
        out = [dict(r) for r in rows]
        if self.window:
            out = out[self.window[0]:self.window[1] + 1]
        return SimpleNamespace(data=out)


class FakeClient:
    def __init__(self): self.rows, self.next_id, self.written = {}, 0, 0
    def table(self, name): return FakeQuery(self, name)


@pytest.fixture
def remote():
    store = SupabaseStore(FakeClient())
    assert store.is_empty()
    store.seed()
    return store


def test_seeded_database_matches_the_bundled_data(remote, data):
    assert not remote.is_empty()
    for name in TABLES:
        cols = ALL_KEYS[name]
        a = remote.table(name).sort_values(cols, ignore_index=True)
        b = getattr(data, name).sort_values(cols, ignore_index=True)
        pd.testing.assert_frame_equal(a, b, check_dtype=False)


def test_saving_writes_only_what_changed(remote):
    df = remote.table("tl_lane_rates")
    df.loc[0, "ftl_min_charge"] = 700
    remote.db.written = 0
    remote.save_table("tl_lane_rates", df.drop(index=5))
    assert remote.db.written == 1
    after = remote.table("tl_lane_rates")
    assert len(after) == len(df) - 1 and (after["ftl_min_charge"] == 700).sum() == 1


@pytest.mark.parametrize("kind", ["memory", "remote"])
def test_rules_can_be_added_edited_and_removed(kind, remote):
    store = remote if kind == "remote" else MemoryStore()
    rule = dict(scope="account", scope_value="A", effect="deny", carrier_id="CARR_A", service="*")
    store.upsert("restrictions", pd.DataFrame([rule]))
    store.upsert("restrictions", pd.DataFrame([rule]))
    assert store.table("restrictions").to_dict("records") == [rule]
    store.save_table("restrictions", pd.DataFrame([rule | dict(service="PTL")]))
    assert store.table("restrictions")["service"].tolist() == ["PTL"]
    store.save_table("restrictions", store.table("restrictions").iloc[:0])
    assert store.table("restrictions").empty


def test_incomplete_rules_are_refused():
    store = MemoryStore()
    bad = dict(scope="account", scope_value="", effect="deny", carrier_id="*", service="*")
    with pytest.raises(ValueError, match="Choose an account"):
        store.upsert("restrictions", pd.DataFrame([bad]))
    with pytest.raises(ValueError, match="exception"):
        store.upsert("restrictions", pd.DataFrame([bad | dict(scope="all", effect="allow")]))


def test_new_customer_starts_unconfirmed():
    store = MemoryStore()
    new = dict(account="N", location="N1", zip="90001", confirmed=False)
    store.upsert("customers", pd.DataFrame([new]))
    saved = store.table("customers").set_index("location")
    assert not saved.loc["N1", "confirmed"] and saved["confirmed"].sum() == len(saved) - 1
