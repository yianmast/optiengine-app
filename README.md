<img src="assets/logo.svg" alt="OptiEngine" height="52">

**A weekly load planner that finds the cheapest way to ship every order, explains each decision, and tells the
warehouse how to load the trucks.**

<!-- LIVE DEMO: replace this line with: **[Open the live app](https://YOUR-APP.streamlit.app)** -->

![Truck routes for one zone, with direct, multistop and pool shipments](docs/images/map.jpg)

## The problem

A shipper near Chicago sends a few hundred orders a week to customers across the country. An order can ship
alone, share a truck with nearby customers, or ride a full truck to a regional pool point and finish as LTL.

The cheapest choice for one order depends on every other order. A pool truck is only worth buying if enough
orders fill it, and a nearby customer only helps if the delivery dates line up. Add strict delivery dates and
customers who refuse certain carriers, and the best plan is hard to find by hand.

**Why zones?** The warehouse ships one zone per day. The zones were sized to match what it can produce and pick,
so planning zone by zone is part of the problem, not a shortcut.

## What it does

1. **Checks the orders** and reports anything it cannot plan, with the reason.
2. **Finds the cheapest plan** across LTL, PTL, FTL, multistop and pool distribution, under every date,
   capacity, customer and carrier rule.
3. **Explains it.** Every order shows the prices that were compared and why its option won.
4. **Hands it to the warehouse.** Load sheets list each truck last stop first, with floor positions.
5. **Shows what would save more** by changing one thing and optimizing the whole week again.

## Results

Savings are against shipping every order alone at its cheapest allowed option, with the same rules and dates.
All data is synthetic, and fuel is an example ($0.50 per mile TL, 25% LTL).

| Orders | Weeks | Savings across all zones |
|---|---|---|
| Typical mix | Samples 1 to 3 | about 3% |
| Many small, dense orders in pool territories | Sample 4 | 12% |
| A bit of everything | Samples 5 to 7 | 10% to 12% |

Samples 4 to 7 were built to show every shipping method, so the typical weeks are the fairer guide.

### What I learned from the model

- **The zone schedule is nearly free.** Planning all five zones at once would cut transportation cost by only
  0% to 0.5% in the seven sample weeks. In Sample 5 it would also put about 1,300 pallets in one plan, instead
  of 274 in the largest zone.
- **Customer rules have a price.** The demo's four rules cost $1,188 in one week. That is more than the $934 from
  adding up the cost of each one, because each rule blocks another's workaround.
- **Not every negotiation is worth it.** In the demo, 5% off one truckload carrier saves $1,123. The same
  discount from another saves $31.

![Changes ranked by how much they would save](docs/images/sensitivity.jpg)

## How it works

`check orders → build every legal, priced option → optimize → explain → test changes`

The plan is a mixed-integer linear program, written in Pyomo and solved to proven optimality with HiGHS.

- **Decisions:** which shipments to use, which orders go through a pool, and how many pool trucks to buy.
- **Objective:** the lowest total of shipments, pool trucks and pool deliveries.
- **Constraints:** every order ships once, and every truck stays within 30 pallets and 45,000 lb.

Dates, detours and carrier rules are settled while the options are built, so the model only sees legal choices.
A zone usually solves in about a second. The app's **How it works** page has the full formulation.

### Design decisions

| Decision | Why |
|---|---|
| Count pool trucks instead of listing every load | Listing them would mean billions of combinations. If whole orders do not fit the count, a constraint is added and the model is solved again. |
| Drop shared trucks that cost at least as much as shipping separately | They can never improve the plan, and the model gets much smaller. |
| Grow longer routes only from shorter legal ones | Removing the last added stop always leaves a legal route, so nothing is missed. |
| Solve again for each what-if | Shadow prices can mislead when trucks are bought whole. |
| Never invent a price | No rate means no option, and the order is reported if nothing is left. |

### How it was checked

149 automated tests. Among them: the optimizer matches exhaustive search on random small problems, prices and
dates match hand-worked examples, each speed-up gives the same answer as the slow method, and full weeks are
checked for capacity, dates, rules and cost totals.

## A closer look

**Why this plan:** what the week would cost with fewer methods, and the full cost of each pool truck.

![Cost of alternative plans](docs/images/why.jpg)

**Loading, last in, first out:** the last stop goes to the nose and the first stop to the doors.

![Load sheet with trailer floor positions](docs/images/loading.jpg)

**What the zone schedule costs:** an optional comparison with one plan for all zones.

![Zone-by-zone plan compared with a joint plan](docs/images/zones.jpg)

## Limits

- All customers, orders and rates are synthetic.
- Miles are truck road miles between ZIP centers, not street addresses.
- Holidays, driver hours, dock appointments and extra delivery charges are not modeled.
- LTL shipments are not re-rated at a heavier weight break when that would be cheaper ("deficit" rating).
- Zone sizes are taken as given. Labor and picking capacity are not modeled.
- Load sheets do not balance axle weight.

---

## Run it yourself

Use Python 3.12.

```
git clone https://github.com/yianmast/optiengine-app.git
cd optiengine-app
pip install -r requirements.txt
streamlit run streamlit_app.py
```

Click **Try the demo**. The samples include their truck miles, and routes for the example fuel prices, so no key
is needed.

<details>
<summary><b>Business rules</b></summary>

| Topic | Rule |
|---|---|
| Direct service | 1–6 pallets LTL, 7–18 PTL, 19–30 FTL |
| LTL price | `max(cwt × class 85 rate × (1 − discount), minimum) × (1 + fuel %)` |
| FTL price | `max(rate × miles, minimum) + fuel per mile × miles` |
| PTL price | `FTL all-in × max(1.15 × max(2 × pallets / 53, weight / 45,000), 40%)` |
| Multistop | Always FTL. Up to 3 locations, each added stop at most 30 detour miles, $75 per extra stop, priced at the farthest stop's rate on total miles |
| Same location | Orders for one location may ship together, priced at the combined size |
| Pool | FTL inbound, any number of trucks; 1 business day handling; LTL outbound, 1 calendar day |
| Dates | Calendar-day transit; weekend arrivals wait for Monday; ship up to 2 business days late |
| Delivery | Flexible: ±2 business days. Strict: the exact date |
| Restrictions | Everything is allowed unless denied. A location rule overrides its account |

The numbers are settings, editable under **Constraints**.

</details>

<details>
<summary><b>Code guide</b></summary>

| Module (`optiengine/`) | Job |
|---|---|
| `config.py` | Settings and run inputs |
| `data.py` | Reference tables, order import, validation |
| `dates.py`, `pricing.py`, `restrictions.py` | The business rules |
| `candidates.py` | Feasible direct, same-location, multistop and pool options |
| `model.py` | The optimization model |
| `engine.py` | Runs a plan and builds the result tables |
| `explain.py` | Price comparisons and the reason for each choice |
| `sensitivity.py` | What-ifs, fuel prices and the zone comparison |
| `warehouse.py` | Packing lists and loading order |
| `roads.py` | Truck miles and route lines, with a cache |
| `storage.py` | Browser session or Supabase, behind one interface |
| `report.py` | Excel, map, charts and saved-run format |

The screens are in `ui/`. The engine does not import Streamlit, so it also runs in a notebook.

Run the tests with `pip install pytest` and `python -m pytest`.

</details>

<details>
<summary><b>Truck miles, sample data and database</b></summary>

**Truck miles** come from [OpenRouteService](https://openrouteservice.org) with its heavy-truck profile. To plan
your own ZIP codes with road miles, put a free key from [account.heigit.org](https://account.heigit.org) in
`.streamlit/secrets.toml`, using the layout in `secrets.toml.example`. Without a key, new detours are estimated
as straight line × 1.3 and the app says so. Visitors to a public app share the key's daily limit.

**Rates:** the source rate files had impossible mileages, so `scripts/rebuild_lanes.py` re-priced every lane for
its real truck miles, following the pattern of the original rates. The other scripts create the samples and
refresh the saved miles and routes.

**Database:** without one, each visitor gets a private copy that lasts for the browser session. To keep changes,
run `supabase/schema.sql` in Supabase and add the project URL and server-side key to the secrets. The app has no
login, so anyone who can open that deployment can edit its data.

</details>

Built with Python, pandas, Pyomo, HiGHS, Streamlit, Plotly, Folium and Supabase.
ZIP coordinates: [GeoNames](https://www.geonames.org), CC BY 4.0. Miles and routes: © openrouteservice.org by
HeiGIT, map data © OpenStreetMap contributors.
