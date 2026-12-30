"""Truck miles and road shapes from OpenRouteService, with a cache in front.

RouteService  talks to the API (driving-hgv profile).
RoadBook      answers from memory, then the bundled files, then the database cache, and only
              then the API. When something cannot be fetched it answers None and the caller
              falls back to its estimate; it never makes a number up.
"""
from __future__ import annotations

import csv
from pathlib import Path

import httpx
import numpy as np

BASE = "https://api.heigit.org/openrouteservice/v2/"
PROFILE = "driving-hgv"
MAX_PAIRS = 3500        # per matrix request on the free plan
SNAP_METERS = 5000      # ZIP centers are not always on a road
MAX_STUCK = 5           # per run, ZIPs to retry from a neighbor
DATA = Path(__file__).resolve().parents[1] / "data"


class RouteError(Exception):
    """The service could not answer. The message is safe to show."""


class RouteService:
    def __init__(self, key: str, client: httpx.Client | None = None):
        self._client = client or httpx.Client(timeout=60)
        self._headers = {"Authorization": key}

    def _post(self, path: str, body: dict) -> dict:
        try:
            r = self._client.post(f"{BASE}{path}/{PROFILE}", json=body, headers=self._headers)
        except httpx.HTTPError:
            raise RouteError("OpenRouteService could not be reached.") from None
        if r.status_code == 200:
            return r.json()
        if r.status_code == 429:
            raise RouteError("The OpenRouteService limit is used up for now. Try again later.")
        if r.status_code in (401, 403):
            raise RouteError("OpenRouteService refused the key or its daily limit is used up.")
        if r.status_code == 404:
            raise LookupError("no route")
        raise RouteError(f"OpenRouteService returned an error ({r.status_code}).")

    def matrix(self, starts: list[tuple], ends: list[tuple]) -> list[list[float | None]]:
        """Miles from every start to every end. Points are (lat, lon)."""
        points = [*starts, *ends]
        n = len(starts)
        return self._post("matrix", {
            "locations": [[lon, lat] for lat, lon in points], "metrics": ["distance"],
            "units": "mi", "sources": list(range(n)),
            "destinations": list(range(n, len(points)))})["distances"]

    def shape(self, points: list[tuple]) -> list[tuple[float, float]] | None:
        """Road line through the points as (lat, lon), or None when there is no road."""
        try:
            answer = self._post("directions", {
                "coordinates": [[lon, lat] for lat, lon in points], "instructions": False,
                "geometry_simplify": True, "radiuses": [SNAP_METERS] * len(points)})
        except LookupError:
            return None
        return thin(decode(answer["routes"][0]["geometry"], 1e5))


# ---------- line helpers ----------

def decode(text: str, factor: float = 1e4) -> list[tuple[float, float]]:
    points, i, total = [], 0, [0, 0]
    while i < len(text):
        for axis in (0, 1):
            shift = value = 0
            while True:
                b = ord(text[i]) - 63
                i += 1
                value |= (b & 31) << shift
                shift += 5
                if b < 32:
                    break
            total[axis] += ~(value >> 1) if value & 1 else value >> 1
        points.append((total[0] / factor, total[1] / factor))
    return points


def encode(points: list[tuple[float, float]], factor: float = 1e4) -> str:
    out, last = [], [0, 0]
    for point in points:
        for axis in (0, 1):
            now = round(point[axis] * factor)
            v = now - last[axis]
            last[axis] = now
            v = ~(v << 1) if v < 0 else v << 1
            while v >= 32:
                out.append(chr((32 | (v & 31)) + 63))
                v >>= 5
            out.append(chr(v + 63))
    return "".join(out)


def thin(points: list[tuple[float, float]], tolerance: float = 0.012) -> list[tuple[float, float]]:
    """Drop points that move the line by less than about a mile (Douglas-Peucker)."""
    if len(points) < 3:
        return points
    p = np.array(points)
    keep, stack = {0, len(p) - 1}, [(0, len(p) - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        line, rest = p[b] - p[a], p[a + 1:b] - p[a]
        length = np.hypot(*line)
        off = (np.abs(line[0] * rest[:, 1] - line[1] * rest[:, 0]) / length if length
               else np.hypot(rest[:, 0], rest[:, 1]))
        k = int(off.argmax())
        if off[k] > tolerance:
            k += a + 1
            keep.add(k)
            stack += [(a, k), (k, b)]
    return [tuple(map(float, p[i])) for i in sorted(keep)]


# ---------- cache ----------

def route_key(zips: list[str]) -> str:
    """Stops at the same ZIP collapse into one point."""
    return ">".join(z for i, z in enumerate(zips) if i == 0 or z != zips[i - 1])


class SavedMiles:
    """The truck miles stored with a run, for repeating it exactly."""
    error = None

    def __init__(self, rows):
        self._miles = {(a, b): v for a, b, v in rows}

    def miles(self, a, b):
        return 0.0 if a == b else self._miles.get((a, b))

    def ensure_miles(self, starts, ends):
        pass


class RoadBook:
    def __init__(self, zips, service: RouteService | None = None, store=None, folder: Path = DATA):
        self.where = dict(zip(zips.index, zip(zips["lat"].astype(float), zips["lon"].astype(float))))
        self.service, self.store = service, store
        self.error: str | None = None
        self._zips = zips
        self._access: dict[str, tuple[float, float]] = {}  # stand-in points, see neighbors()
        self._miles: dict[str, dict[str, float | None]] = {}
        self._shapes: dict[str, str] = {}
        self._asked: set[str] = set()  # keys already looked up in the database
        for name, load in (("road_miles.csv", self._load_miles), ("road_shapes.csv", self._load_shapes)):
            if (folder / name).exists():
                with open(folder / name, encoding="utf-8", newline="") as f:
                    load(csv.reader(f))

    def _load_miles(self, rows):
        for a, b, miles in list(rows)[1:]:
            self._miles.setdefault(a, {})[b] = float(miles) if miles else None

    def _load_shapes(self, rows):
        self._shapes.update((k, line) for k, line in list(rows)[1:])

    def _from_store(self, keys: list[str]) -> dict:
        new = [k for k in keys if k not in self._asked]
        self._asked.update(new)
        return self.store.load_cache(new) if self.store and new else {}

    # miles

    def miles(self, a: str, b: str) -> float | None:
        return 0.0 if a == b else self._miles.get(a, {}).get(b)

    def _missing(self, a: str, ends: list[str]) -> list[str]:
        have = self._miles.get(a, {})
        return [b for b in ends if b != a and b not in have]

    def ensure_miles(self, starts: list[str], ends: list[str]) -> None:
        """Fetch any pairs we do not have yet. Problems are kept in self.error."""
        self.error = None
        starts = [a for a in dict.fromkeys(starts) if a in self.where]
        ends = [b for b in dict.fromkeys(ends) if b in self.where]
        short = [a for a in starts if self._missing(a, ends)]
        for key, found in self._from_store([f"mi:{a}" for a in short]).items():
            mine = self._miles.setdefault(key[3:], {})
            mine.update({b: v for b, v in found.items() if b not in mine})
        short = [a for a in short if self._missing(a, ends)]
        if not short or not self.service:
            return
        need = sorted({b for a in short for b in self._missing(a, ends)})
        try:
            self._fetch(short, need)
            # A ZIP center can sit where no truck can go. Measure from a neighbor instead.
            stuck = [b for b in need if all(self.miles(a, b) is None for a in short if a != b)]
            for z in stuck[:MAX_STUCK]:
                for other in self.neighbors(z):
                    self._access[z] = self.where[other]
                    self._fetch(short, [z])
                    if any(self.miles(a, z) is not None for a in short if a != z):
                        if z in short:
                            self._fetch([z], need)
                        break
        except (RouteError, LookupError) as e:
            self.error = str(e)
        if self.store:
            self.store.save_cache({f"mi:{a}": self._miles[a] for a in short if a in self._miles})

    def _fetch(self, starts: list[str], ends: list[str]) -> None:
        width = min(len(ends), MAX_PAIRS)
        height = MAX_PAIRS // width
        for j in range(0, len(ends), width):
            columns = ends[j:j + width]
            for i in range(0, len(starts), height):
                block = starts[i:i + height]
                table = self.service.matrix([self._point(a) for a in block],
                                            [self._point(b) for b in columns])
                for a, row in zip(block, table):
                    self._miles.setdefault(a, {}).update(
                        (b, None if v is None else round(v, 1))
                        for b, v in zip(columns, row) if a != b)

    def _point(self, z: str) -> tuple[float, float]:
        return self._access.get(z, self.where[z])

    def neighbors(self, z: str, count: int = 4) -> list[str]:
        """Nearest other ZIPs in the same state, at least a mile away."""
        lat, lon = self.where[z]
        near = self._zips[self._zips["state"] == self._zips.at[z, "state"]]
        away = np.hypot(near["lat"].astype(float) - lat,
                        (near["lon"].astype(float) - lon) * np.cos(np.radians(lat))) * 69
        return list(away[away >= 1].nsmallest(count).index)

    # shapes

    def _find_shape(self, zips: list[str]) -> list[tuple[float, float]] | None:
        line = self.service.shape([self._point(z) for z in zips])
        for z in reversed(zips if line is None else []):  # the origin is rarely the problem
            for other in self.neighbors(z):
                line = self.service.shape([self.where[other] if x == z else self._point(x) for x in zips])
                if line:
                    self._access[z] = self.where[other]
                    return line
        return line

    def missing_shapes(self, routes: list[list[str]]) -> list[str]:
        keys = [k for k in dict.fromkeys(map(route_key, routes)) if ">" in k and k not in self._shapes]
        for key, line in self._from_store([f"rt:{k}" for k in keys]).items():
            self._shapes[key[3:]] = line
        return [k for k in keys if k not in self._shapes]

    def fetch_shapes(self, keys: list[str], progress=lambda done: None) -> None:
        self.error = None
        fresh = {}
        for n, key in enumerate(keys):
            if not self.service:
                break
            try:
                line = self._find_shape(key.split(">"))
            except RouteError as e:
                self.error = str(e)
                break
            fresh[key] = self._shapes[key] = encode(line or [])  # "" = no road, do not ask again
            progress((n + 1) / len(keys))
        if self.store and fresh:
            self.store.save_cache({f"rt:{k}": v for k, v in fresh.items()})

    def shape(self, zips: list[str]) -> list[tuple[float, float]] | None:
        line = self._shapes.get(route_key(zips))
        return decode(line) if line else None
