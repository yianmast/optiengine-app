"""Where data lives. Both stores share one interface, so the app does not care which is used.

MemoryStore    starts from the bundled CSVs; changes last for the browser session.
SupabaseStore  keeps everything in Postgres.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pandas as pd
from postgrest.exceptions import APIError

from .data import KEYS, TABLES, Dataset, clean_table, load_csv_table, load_zips

CONFIG_TABLES = {
    "restrictions": ["scope", "scope_value", "effect", "carrier_id", "service"],
    "delivery_rules": ["scope", "scope_value", "rule"],
    "app_settings": ["name", "value"],
}
CONFIG_KEYS = {
    "restrictions": CONFIG_TABLES["restrictions"],
    "delivery_rules": ["scope", "scope_value"],
    "app_settings": ["name"],
}
COLUMNS = TABLES | CONFIG_TABLES
ALL_KEYS = KEYS | CONFIG_KEYS
DOCUMENTS = ("order_files", "runs")
CHUNK = 1000


def check_table(name: str, df: pd.DataFrame) -> pd.DataFrame:
    if name in TABLES:
        return clean_table(name, df)
    df = df.reindex(columns=CONFIG_TABLES[name]).dropna(how="all").fillna("").astype(str)
    if name == "restrictions":
        df.loc[df["scope"] == "all", "scope_value"] = ""
        if ((df["scope"] != "all") & (df["scope_value"] == "")).any():
            raise ValueError("Choose an account or location for every rule.")
        if ((df["scope"] == "all") & (df["effect"] == "allow")).any():
            raise ValueError("An exception must belong to an account or location.")
    if name == "delivery_rules" and (df["scope_value"] == "").any():
        raise ValueError("Choose an account or location for every rule.")
    if (df.drop(columns="scope_value", errors="ignore") == "").any().any():
        raise ValueError("Fill in every column.")
    if df.duplicated(ALL_KEYS[name]).any():
        raise ValueError("The same rule appears twice.")
    return df.reset_index(drop=True)


class Store:
    persistent = False

    def table(self, name: str) -> pd.DataFrame:
        raise NotImplementedError

    def save_table(self, name: str, df: pd.DataFrame) -> None:
        """Make the stored table equal to df (validated first)."""
        raise NotImplementedError

    def add_document(self, kind: str, name: str, content: dict) -> str:
        raise NotImplementedError

    def list_documents(self, kind: str) -> list[dict]:
        """Newest first: id, name, created_at."""
        raise NotImplementedError

    def document(self, kind: str, doc_id: str) -> dict:
        raise NotImplementedError

    def rename_document(self, kind: str, doc_id: str, name: str) -> None:
        raise NotImplementedError

    def load_cache(self, keys: list[str]) -> dict:
        """Saved answers from the routing service. Losing them only costs new requests."""
        return {}

    def save_cache(self, values: dict) -> None:
        pass

    def dataset(self) -> Dataset:
        return Dataset(**{t: self.table(t) for t in TABLES}, zips=load_zips())

    def upsert(self, name: str, rows: pd.DataFrame) -> None:
        """Add rows, replacing any with the same key."""
        keys = ALL_KEYS[name]
        rows = check_table(name, rows)
        merged = pd.concat([self.table(name), rows], ignore_index=True)
        self.save_table(name, merged.drop_duplicates(keys, keep="last"))


class MemoryStore(Store):
    def __init__(self):
        self._tables: dict[str, pd.DataFrame] = {}
        self._docs: dict[str, dict[str, dict]] = {k: {} for k in DOCUMENTS}

    def table(self, name):
        if name not in self._tables:
            self._tables[name] = (load_csv_table(name) if name in TABLES
                                  else pd.DataFrame(columns=CONFIG_TABLES[name], dtype=str))
        return self._tables[name].copy()

    def save_table(self, name, df):
        self._tables[name] = check_table(name, df)

    def add_document(self, kind, name, content):
        doc_id = str(uuid.uuid4())
        self._docs[kind][doc_id] = {"id": doc_id, "name": name, "content": content,
                                    "created_at": datetime.now(timezone.utc).isoformat()}
        return doc_id

    def list_documents(self, kind):
        docs = [{k: d[k] for k in ("id", "name", "created_at")} for d in self._docs[kind].values()]
        return docs[::-1]

    def document(self, kind, doc_id):
        return self._docs[kind][doc_id]["content"]

    def rename_document(self, kind, doc_id, name):
        self._docs[kind][doc_id]["name"] = name


class SupabaseStore(Store):
    persistent = True

    def __init__(self, client):
        self.db = client
        self._cache: dict[str, pd.DataFrame] = {}

    @classmethod
    def connect(cls, url: str, key: str) -> "SupabaseStore":
        from supabase import create_client
        return cls(create_client(url, key))

    def _fetch(self, name: str) -> pd.DataFrame:
        rows, start = [], 0
        while True:
            page = (self.db.table(name).select("*").order("id")
                    .range(start, start + CHUNK - 1).execute().data)
            rows += page
            if len(page) < CHUNK:
                return pd.DataFrame(rows, columns=["id", *COLUMNS[name]])
            start += CHUNK

    def is_empty(self) -> bool:
        return not self.db.table("customers").select("id").limit(1).execute().data

    def seed(self, progress=lambda done, name: None) -> None:
        """Load the bundled sample data into any empty reference table."""
        for i, name in enumerate(TABLES):
            progress(i / len(TABLES), name)
            if not self.db.table(name).select("id").limit(1).execute().data:
                self._write(name, load_csv_table(name))
        self._cache.clear()

    def _write(self, name: str, df: pd.DataFrame) -> None:
        records = df.astype(object).to_dict("records")
        for i in range(0, len(records), CHUNK):
            self.db.table(name).upsert(records[i:i + CHUNK],
                                       on_conflict=",".join(ALL_KEYS[name])).execute()

    def table(self, name):
        if name not in self._cache:
            self._cache[name] = check_table(name, self._fetch(name).drop(columns="id"))
        return self._cache[name].copy()

    def save_table(self, name, df):
        df = check_table(name, df)
        keys = ALL_KEYS[name]
        stored = self._fetch(name)
        ids = stored.pop("id")
        self._cache.pop(name, None)

        def signature(frame, cols):
            return list(frame[cols].itertuples(index=False, name=None))

        stored = check_table(name, stored)  # same types and row order as df
        before = set(signature(stored, COLUMNS[name]))
        changed = [row not in before for row in signature(df, COLUMNS[name])]
        self._write(name, df[changed])
        keep = set(signature(df, keys))
        gone = [int(i) for i, k in zip(ids, signature(stored, keys)) if k not in keep]
        for i in range(0, len(gone), 200):
            self.db.table(name).delete().in_("id", gone[i:i + 200]).execute()

    def add_document(self, kind, name, content):
        row = self.db.table(kind).insert({"name": name, "content": content}).execute().data[0]
        return row["id"]

    def list_documents(self, kind):
        return (self.db.table(kind).select("id,name,created_at")
                .order("created_at", desc=True).limit(100).execute().data)

    def rename_document(self, kind, doc_id, name):
        self.db.table(kind).update({"name": name}).eq("id", doc_id).execute()

    def load_cache(self, keys):
        found = {}
        try:
            for i in range(0, len(keys), 50):
                rows = (self.db.table("route_cache").select("name,value")
                        .in_("name", keys[i:i + 50]).execute().data)
                found.update((r["name"], r["value"]) for r in rows)
        except APIError:
            pass  # table not created yet: run schema.sql again
        return found

    def save_cache(self, values):
        rows = [{"name": k, "value": v} for k, v in values.items()]
        try:
            for i in range(0, len(rows), 200):
                self.db.table("route_cache").upsert(rows[i:i + 200], on_conflict="name").execute()
        except APIError:
            pass

    def document(self, kind, doc_id):
        return self.db.table(kind).select("content").eq("id", doc_id).single().execute().data["content"]
