-- OptiEngine schema. Paste into the Supabase SQL editor and run. It is safe to run again after an update.
-- Row level security is on with no policies, so only the server-side key
-- (kept in Streamlit secrets) can read or write.

create table if not exists customers (
  id bigint generated always as identity primary key,
  account text not null, location text not null unique,
  zip text not null check (zip ~ '^\d{5}$'),
  confirmed boolean not null default true
);

create table if not exists transit_times (
  id bigint generated always as identity primary key,
  state text not null, mode text not null check (mode in ('LTL', 'TL')),
  transit_days integer not null check (transit_days >= 0),
  unique (state, mode)
);

create table if not exists shipping_zones (
  id bigint generated always as identity primary key,
  zone text not null, state text not null unique
);

create table if not exists pool_points (
  id bigint generated always as identity primary key,
  pool_point text not null unique, city text not null,
  zip text not null check (zip ~ '^\d{5}$'), states_served text not null
);

create table if not exists tl_lane_rates (
  id bigint generated always as identity primary key,
  carrier_id text not null, origin_zip text not null, dest_zip3 text not null,
  region_zone text not null, est_miles double precision not null,
  ftl_rate_per_mile double precision not null, ftl_min_charge double precision not null,
  unique (carrier_id, origin_zip, dest_zip3)
);

create table if not exists ltl_base_rates (
  id bigint generated always as identity primary key,
  origin_zip text not null, dest_zip3 text not null, region_zone text not null,
  est_miles double precision not null, freight_class double precision not null,
  rate_l5c double precision not null, rate_5c double precision not null,
  rate_1m double precision not null, rate_2m double precision not null,
  rate_5m double precision not null, rate_10m double precision not null,
  unique (origin_zip, dest_zip3, freight_class)
);

create table if not exists carrier_contracts (
  id bigint generated always as identity primary key,
  carrier_id text not null, dest_zip3 text not null,
  discount_pct double precision not null check (discount_pct >= 0 and discount_pct < 1),
  min_charge double precision not null, fak_ceiling double precision not null default 0,
  unique (carrier_id, dest_zip3)
);

-- Deny-list. "allow" rows are exceptions that let a location override its account.
create table if not exists restrictions (
  id bigint generated always as identity primary key,
  scope text not null check (scope in ('all', 'account', 'location')),
  scope_value text not null default '',
  effect text not null check (effect in ('deny', 'allow')),
  carrier_id text not null default '*',
  service text not null default '*'
    check (service in ('*', 'LTL', 'PTL', 'FTL', 'MULTISTOP', 'POOL')),
  unique (scope, scope_value, effect, carrier_id, service)
);

create table if not exists delivery_rules (
  id bigint generated always as identity primary key,
  scope text not null check (scope in ('account', 'location')),
  scope_value text not null,
  rule text not null check (rule in ('strict', 'flexible')),
  unique (scope, scope_value)
);

create table if not exists app_settings (
  id bigint generated always as identity primary key,
  name text not null unique, value text not null
);

create table if not exists order_files (
  id uuid primary key default gen_random_uuid(),
  created_at timestamptz not null default now(),
  name text not null, content jsonb not null
);

-- Each run keeps its own copy of inputs, rules and rates so it stays reproducible.
create table if not exists runs (
  id uuid primary key default gen_random_uuid(),
  created_at timestamptz not null default now(),
  name text not null, content jsonb not null
);

-- Answers from OpenRouteService, kept so the same question is never asked twice.
create table if not exists route_cache (
  id bigint generated always as identity primary key,
  name text not null unique, value jsonb not null
);

alter table route_cache enable row level security;
alter table customers enable row level security;
alter table transit_times enable row level security;
alter table shipping_zones enable row level security;
alter table pool_points enable row level security;
alter table tl_lane_rates enable row level security;
alter table ltl_base_rates enable row level security;
alter table carrier_contracts enable row level security;
alter table restrictions enable row level security;
alter table delivery_rules enable row level security;
alter table app_settings enable row level security;
alter table order_files enable row level security;
alter table runs enable row level security;
