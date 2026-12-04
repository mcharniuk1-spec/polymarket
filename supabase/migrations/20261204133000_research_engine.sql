-- PostgreSQL and Supabase. These schemas serve the server-side research engine.
create schema if not exists quant_research;
create schema if not exists news_research;
create schema if not exists prediction_research;
create schema if not exists research_ops;

revoke all on schema quant_research, news_research, prediction_research, research_ops from public;

create table if not exists quant_research.observations (
    source text not null,
    kind text not null,
    key text not null,
    observed_at timestamptz not null,
    data jsonb not null check (jsonb_typeof(data) = 'object'),
    first_seen_at timestamptz not null default now(),
    last_seen_at timestamptz not null default now(),
    primary key (source, kind, key, observed_at)
);
create table if not exists news_research.observations (
    like quant_research.observations including all
);
create table if not exists prediction_research.observations (
    like quant_research.observations including all
);

create index if not exists quant_observations_recent
    on quant_research.observations (kind, observed_at desc, source, key);
create index if not exists news_observations_recent
    on news_research.observations (kind, observed_at desc, source, key);
create index if not exists prediction_observations_recent
    on prediction_research.observations (kind, observed_at desc, source, key);

create table if not exists research_ops.sources (
    name text primary key,
    domain text not null check (domain in ('quantitative', 'news', 'prediction')),
    status text not null check (status in ('ready', 'empty', 'error')),
    rows integer not null check (rows >= 0),
    updated_at timestamptz not null default now(),
    last_success_at timestamptz,
    detail text not null
);

create table if not exists research_ops.dashboard (
    singleton boolean primary key default true check (singleton),
    generated_at timestamptz not null,
    payload jsonb not null check (jsonb_typeof(payload) = 'object')
);

alter table quant_research.observations enable row level security;
alter table news_research.observations enable row level security;
alter table prediction_research.observations enable row level security;
alter table research_ops.sources enable row level security;
alter table research_ops.dashboard enable row level security;
