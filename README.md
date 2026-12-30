# OptiEngine

Plans a week of customer orders at the lowest transportation cost across LTL, PTL, FTL,
multistop FTL and pool distribution. Built with Python, Pyomo, HiGHS and Streamlit.
All customers, orders and rates are synthetic.

## Run it

Use Python 3.12.

```
pip install -r requirements.txt
streamlit run streamlit_app.py
```

Without a database the app starts from the CSVs in `data/`, and changes last for the browser session.

## Connect Supabase

1. In the Supabase SQL editor, run `supabase/schema.sql`.
2. Copy `.streamlit/secrets.toml.example` to `.streamlit/secrets.toml` and fill in the project URL
   and the server-side secret key. On Streamlit Cloud, paste the same text under Settings, Secrets.
   Never commit the key.
3. Open the app and choose **Load sample data**.

The app has no login. Anyone who can open a deployment connected to Supabase can edit its data.

## Business rules

| Topic | Rule |
|---|---|
| Direct service | 1–6 pallets LTL, 7–18 PTL, 19–30 FTL |
| LTL price | `max(cwt × class 85 rate × (1 − discount), minimum) × (1 + fuel %)` |
| FTL price | `max(rate × miles, minimum) + fuel per mile × miles` |
| PTL price | `FTL all-in × max(1.15 × max(2 × pallets / 53, weight / 45,000), 40%)` |
| Multistop | Always FTL. Up to 3 locations, each added stop at most 30 detour miles, $75 per extra stop, priced at the farthest stop's rate on total miles |
| Same location | Orders for one location may ship together, priced at the combined size |
| Truck | 30 pallets and 45,000 lb |
| Pool | FTL inbound, any number of trucks; 1 business day handling; LTL outbound, 1 calendar day |
| Dates | Calendar-day transit; weekend arrivals wait for Monday; ship up to 2 business days late |
| Delivery | Flexible: ±2 business days. Strict: the exact date |
| Restrictions | Everything is allowed unless denied. A location rule overrides its account |

The numbers are settings, editable under Constraints. A missing rate makes an option
infeasible; it is never estimated.

## Why a method was chosen

Every plan has a **Why this plan** tab and a price comparison workbook with four sheets:

- **Plan alternatives:** the total cost with no pools, no multistop, or at least one pool truck.
- **Pool trucks:** the TL cost of each truck to a pool point, its LTL deliveries and the savings.
- **Why chosen:** one row per order with the choice, the next best price and the reason.
- **All prices:** every price compared, including options that were not allowed and why.

## What could save more

The **What could save more** page re-optimizes a finished plan under one change at a time and ranks the
savings: more delivery flexibility, longer holds, an extra stop, longer detours, faster or
wider pool service, a discount from each carrier, and dropping each rule you set. You can then test several
together, since their savings overlap, and see how the plan reacts to fuel prices.

## Packing lists

After you accept a plan, download one workbook for the warehouse: a schedule, a load sheet for every truck, the
LTL pickups and what each pool point ships on. Multistop trucks are listed last stop first, with floor
positions from the nose to the doors.

## Sample orders

Choose **Sample orders** on the Load plan page:

- **Samples 1 to 3:** three typical weeks.
- **Sample 4:** many small, dense orders spread across the pool territories, so pools win. Built by
  `scripts/make_pool_sample.py`.
- **Samples 5 to 7:** a bit of everything, from small LTL orders to full trucks, multistop groups and
  pools. Built by `scripts/make_mixed_samples.py`.

## Truck miles and routes

Distances come from [OpenRouteService](https://openrouteservice.org) with its heavy-truck profile.

- **Lane miles** were fetched once and are part of the rate tables, so pricing never waits on the
  service. The source files had impossible mileages; `scripts/rebuild_lanes.py` re-priced each lane
  for its real truck miles.
- **Multistop detours** use truck miles between stops. The samples ship with theirs. Other ZIPs are
  fetched when you optimize and cached. Without a key, detours use straight line x 1.3 and the
  results say so.
- **The map** shows straight arrows or truck routes, with order details when you point at it. Routes that are not loaded are dashed.

To use your own orders, put a free key from [account.heigit.org](https://account.heigit.org) in
`.streamlit/secrets.toml` or in the Streamlit Cloud secrets. The free plan allowed 500 distance
requests and 2,000 routes a day in December 2026. Visitors to a public app share that limit.

`scripts/fetch_roads.py` refreshes the bundled miles and routes.

## How it works

`validate → build priced options → optimize → report`

| Module (`optiengine/`) | Job |
|---|---|
| `config.py` | Settings and run inputs |
| `data.py` | Reference tables, order import, validation |
| `dates.py`, `pricing.py`, `restrictions.py` | The rules above |
| `candidates.py` | Feasible direct, consolidated, multistop and pool options |
| `model.py` | The MILP: each order is assigned once, pool trucks are bought whole |
| `roads.py` | Truck miles and route lines, with a cache |
| `engine.py` | Runs a plan and builds the result tables |
| `storage.py` | Session memory or Supabase, behind one interface |
| `explain.py` | Price comparisons and the reason for each choice |
| `sensitivity.py` | Re-optimizes a saved run under changes and fuel prices |
| `warehouse.py` | Packing lists and loading order |
| `report.py` | Excel, map, chart and saved-run format |

The engine does not import Streamlit, so it also runs in a notebook. Combinations that cost at
least as much as shipping their orders separately are dropped before solving; this cannot change
the best cost.

## Known limits

- Miles are measured between ZIP centers, not street addresses. A center no truck can reach is
  measured from a neighboring ZIP.
- Lane miles are measured to the middle of each 3-digit ZIP area. Hawaii has no truck route and uses
  an estimate.
- Load sheets do not balance axle weight. The person loading decides.
- Holidays are not in the calendar.
- Heavier-weight-break ("deficit") LTL rating is not applied.
- An order going through a pool may be any size up to a full truck, because outbound is LTL only.

## Tests

```
pip install pytest
python -m pytest
```

ZIP coordinates: [GeoNames](https://www.geonames.org), CC BY 4.0. Miles and routes:
© openrouteservice.org by HeiGIT, map data © OpenStreetMap contributors.
