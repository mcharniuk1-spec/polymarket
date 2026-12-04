"""PostgreSQL storage for the three public-data research domains."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


SCHEMAS = {
    "quantitative": "quant_research",
    "news": "news_research",
    "prediction": "prediction_research",
}
MIGRATIONS = (
    "supabase/migrations/20261204133000_research_engine.sql",
    "supabase/migrations/20261204172000_web_country_series.sql",
)
ANALYSIS_LIMITS = {
    "quantitative": {"series": 35_000, "bar": 45_000, "instrument": 12_000, "disclosure": 2_500, "fundamentals": 1_000},
    "news": {"article": 6_000},
    "prediction": {"odds": 45_000, "market": 500, "resolution": 10_000, "training_example": 15_000},
}


def connection(*, read_only: bool = False) -> Any:
    import psycopg
    from psycopg.conninfo import conninfo_to_dict

    read_dsn = os.environ.get("RESEARCH_READ_DATABASE_URL") if read_only else None
    dsn = read_dsn or os.environ.get("RESEARCH_DATABASE_URL")
    if not dsn:
        raise ValueError("Set RESEARCH_DATABASE_URL for the research engine")
    settings = conninfo_to_dict(dsn)
    host = settings.get("host", "")
    if host.endswith((".pooler.supabase.com", ".supabase.co")):
        settings["sslmode"] = "verify-full"
        settings.setdefault("sslrootcert", str(Path(__file__).resolve().parent.parent / "config/supabase-prod-ca-2021.crt"))
    settings.setdefault("connect_timeout", "7")
    settings["application_name"] = "polymarket-research"
    return psycopg.connect(prepare_threshold=None, **settings)


def migrate(conn: Any) -> None:
    root = Path(__file__).resolve().parent.parent
    with conn.transaction():
        conn.execute("select pg_advisory_xact_lock(hashtext('polymarket-research-migration'))")
        for migration in MIGRATIONS:
            conn.execute((root / migration).read_text(encoding="utf-8"))


def normalize(row: dict, domain: str, source: str) -> dict:
    if row["domain"] != domain or row["source"] != source:
        raise ValueError("Source and domain must match the collector registration")
    if any(not isinstance(row[name], str) or not row[name].strip() for name in ("kind", "key")):
        raise ValueError("Row kind and key must be nonempty strings")
    stamp = datetime.fromisoformat(row["observed_at"].replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    if not isinstance(row["data"], dict):
        raise ValueError("Observation data must be an object")
    return {**row, "observed_at": stamp.astimezone(timezone.utc).isoformat()}


def write_batch(conn: Any, domain: str, rows: Iterable[dict]) -> None:
    from psycopg import sql
    from psycopg.types.json import Jsonb

    query = sql.SQL("""
        insert into {}.observations (source, kind, key, observed_at, data, first_seen_at, last_seen_at)
        values (%s, %s, %s, %s, %s, clock_timestamp(), clock_timestamp())
        on conflict (source, kind, key, observed_at) do update
            set data = excluded.data, last_seen_at = clock_timestamp()
        where observations.data is distinct from excluded.data
    """).format(sql.Identifier(SCHEMAS[domain]))
    values = (
        (row["source"], row["kind"], row["key"], row["observed_at"], Jsonb(row["data"]))
        for row in rows
    )
    with conn.cursor() as cursor:
        cursor.executemany(query, values)


def mark_source(conn: Any, source: str, domain: str, status: str, rows: int, detail: str) -> None:
    conn.execute("""
        insert into research_ops.sources (name, domain, status, rows, last_success_at, detail)
        values (%s, %s, %s, %s, case when %s = 'ready' then now() end, %s)
        on conflict (name) do update set
            status = excluded.status, rows = excluded.rows, detail = excluded.detail,
            updated_at = clock_timestamp(),
            last_success_at = coalesce(excluded.last_success_at, sources.last_success_at)
    """, (source, domain, status, rows, status, detail))


def coverage(conn: Any) -> list[dict]:
    from psycopg.rows import dict_row

    with conn.cursor(row_factory=dict_row) as cursor:
        records = cursor.execute("select * from research_ops.sources order by domain, name").fetchall()
    return [
        {**row, "updated_at": row["updated_at"].isoformat(),
         "last_success_at": row["last_success_at"].isoformat() if row["last_success_at"] else None}
        for row in records
    ]


def analysis_rows(conn: Any, *, kinds_filter: set[str] | None = None) -> Iterable[dict]:
    from psycopg import sql
    from psycopg.rows import dict_row

    with conn.cursor(row_factory=dict_row) as cursor:
        for domain, kinds in ANALYSIS_LIMITS.items():
            for kind, limit in kinds.items():
                if kinds_filter is not None and kind not in kinds_filter:
                    continue
                table = sql.Identifier(SCHEMAS[domain], "observations")
                if kind == "market":
                    # Venue feeds can share the same minute. Cap each venue independently so
                    # ordering by source cannot exclude the Polymarket rows from the live view.
                    query = sql.SQL("""
                        with latest as (
                            select distinct on (source, key) source, kind, key, observed_at, data, first_seen_at, last_seen_at
                            from {} where kind = %s order by source, key, observed_at desc
                        ), ranked as (
                            select latest.*, row_number() over (partition by source order by observed_at desc,
                                case when jsonb_typeof(data->'volume_24h') = 'number'
                                     then (data->>'volume_24h')::double precision end desc nulls last, key) as venue_rank
                            from latest
                        )
                        select source, kind, key, observed_at, data, first_seen_at, last_seen_at
                        from ranked where venue_rank <= %s order by venue_rank, source
                    """).format(table)
                elif kind == "instrument":
                    query = sql.SQL("""
                        select * from (
                            select distinct on (source, key) source, kind, key, observed_at, data, first_seen_at, last_seen_at
                            from {} where kind = %s order by source, key, observed_at desc
                        ) latest order by observed_at desc, source, key limit %s
                    """).format(table)
                elif kind == "odds":
                    query = sql.SQL("""
                        select * from (
                            select distinct on (source, key, (observed_at at time zone 'UTC')::date)
                                source, kind, key, observed_at, data, first_seen_at, last_seen_at
                            from {} where kind = %s and observed_at >= now() - interval '100 days'
                            order by source, key, (observed_at at time zone 'UTC')::date, observed_at desc
                        ) daily order by observed_at desc, source, key limit %s
                    """).format(table)
                elif kind == "article":
                    query = sql.SQL("""
                        (select source, kind, key, observed_at, data, first_seen_at, last_seen_at from {}
                         where kind = %s and source not in ('news-history-2026', 'gdelt-2026-sample')
                         order by observed_at desc, source, key limit %s)
                        union all
                        (select source, kind, key, observed_at, data, first_seen_at, last_seen_at from {}
                         where kind = 'article' and source in ('news-history-2026', 'gdelt-2026-sample')
                         order by observed_at desc, key limit 6000)
                    """).format(table, table)
                elif kind == "series":
                    from .research_country import COUNTRY_SOURCES

                    query = sql.SQL("""
                        select source, kind, key, observed_at, data, first_seen_at, last_seen_at
                        from {} where kind = %s and not (source = any({}))
                        order by observed_at desc, source, key limit %s
                    """).format(table, sql.Literal(list(COUNTRY_SOURCES)))
                elif kind == "bar":
                    query = sql.SQL("""
                        (select source, kind, key, observed_at, data, first_seen_at, last_seen_at from {}
                         where kind = %s and source not in ('benchmark-bars', 'equity-watchlist', 'twse-equity-history', 'keyless-us-equity')
                         order by observed_at desc, source, key limit %s)
                        union all
                        (select source, kind, key, observed_at, data, first_seen_at, last_seen_at from {}
                         where kind = 'bar' and source in ('benchmark-bars', 'equity-watchlist', 'twse-equity-history')
                         order by observed_at desc, source, key limit 70000)
                    """).format(table, table)
                else:
                    query = sql.SQL("""
                        select source, kind, key, observed_at, data, first_seen_at, last_seen_at from {}
                        where kind = %s order by observed_at desc, source, key limit %s
                    """).format(table)
                for row in cursor.execute(query, (kind, limit)):
                    yield {**row, "domain": domain, "observed_at": row["observed_at"].isoformat(),
                           "first_seen_at": row["first_seen_at"].isoformat(), "last_seen_at": row["last_seen_at"].isoformat()}

        if kinds_filter is None:
            # Calibration needs the specific quote available just before each venue settlement cutoff.
            # The daily chart sample above can legitimately omit that intraday observation.
            scored = cursor.execute("""
                with settlements as (
                    select key, observed_at from prediction_research.observations
                    where kind = 'resolution' and source = 'kalshi-resolved'
                    order by observed_at desc limit 1000
                )
                select odds.source, odds.kind, odds.key, odds.observed_at, odds.data,
                       odds.first_seen_at, odds.last_seen_at
                from settlements, lateral (
                    select source, kind, key, observed_at, data, first_seen_at, last_seen_at
                    from prediction_research.observations
                    where source = 'kalshi' and kind = 'odds' and key = settlements.key || ':Yes'
                      and observed_at between settlements.observed_at - interval '30 hours'
                                          and settlements.observed_at - interval '24 hours'
                      and last_seen_at <= settlements.observed_at - interval '24 hours'
                    order by observed_at desc limit 1
                ) odds
            """)
            for row in scored:
                yield {**row, "domain": "prediction", "observed_at": row["observed_at"].isoformat(),
                       "first_seen_at": row["first_seen_at"].isoformat(), "last_seen_at": row["last_seen_at"].isoformat()}


def report_country_rows(conn: Any, country: str | None = None, *, published: bool = False) -> Iterable[dict]:
    from psycopg.rows import dict_row

    from .research_country import COUNTRY_SOURCES, INDICATORS

    with conn.cursor(row_factory=dict_row) as cursor:
        if published:
            records = cursor.execute("""
                select source, kind, key, observed_at, data, first_seen_at, last_seen_at
                from research_ops.web_country_series where key = any(%s)
            """, ([f"{country}:{indicator}" for indicator in INDICATORS],))
        elif country:
            records = cursor.execute("""
                select source, kind, key, observed_at, data, first_seen_at, last_seen_at
                from quant_research.observations where source = any(%s) and kind = 'series' and key = any(%s)
            """, ([*COUNTRY_SOURCES, "world-bank"], [f"{country}:{indicator}" for indicator in INDICATORS]))
        else:
            records = cursor.execute("""
                select source, kind, key, observed_at, data, first_seen_at, last_seen_at
                from quant_research.observations where source = any(%s) and kind = 'series'
            """, (list(COUNTRY_SOURCES),))
        for row in records:
            yield {**row, "domain": "quantitative", "observed_at": row["observed_at"].isoformat(),
                   "first_seen_at": row["first_seen_at"].isoformat(), "last_seen_at": row["last_seen_at"].isoformat()}


def history_coverage(conn: Any, as_of: datetime) -> dict:
    """Measure retained records independently of the most recent refresh."""
    from psycopg import sql
    from psycopg.rows import dict_row

    kinds = ("series", "instrument", "bar", "fundamentals", "disclosure", "political_event",
             "odds", "resolution", "training_example", "history_coverage", "article")
    coverage = []
    with conn.cursor(row_factory=dict_row) as cursor:
        for domain, schema in SCHEMAS.items():
            query = sql.SQL("""
                select source, kind, coalesce(data->>'frequency',
                       case when kind = 'odds' and jsonb_typeof(data->'resolution_seconds') = 'number'
                            then (data->>'resolution_seconds') || 's' end, '') as frequency, count(*) as observations,
                       count(distinct case when kind = 'fundamentals' then coalesce(data->>'symbol', key)
                                     when kind = 'political_event' then coalesce(data->>'country', key)
                                     when kind in ('odds','history_coverage') then coalesce(data->>'market_key',key)
                                     else key end) as entities,
                       to_char(min(observed_at) at time zone 'UTC', 'YYYY-MM-DD') as first,
                       to_char(max(observed_at) at time zone 'UTC', 'YYYY-MM-DD') as last
                from {} where kind = any(%s) group by source, kind, frequency
                order by kind, source, frequency
            """).format(sql.Identifier(schema, "observations"))
            coverage.extend({**row, "domain": domain, "location": "PostgreSQL"} for row in cursor.execute(query, (list(kinds),)))
            local = sql.SQL("""
                select distinct on (key) data from {} where source = 'local-archive-inventory'
                and kind = 'archive_coverage' order by key, observed_at desc
            """).format(sql.Identifier(schema, "observations"))
            coverage.extend({**row["data"], "domain": domain} for row in cursor.execute(local))
    return {"as_of": as_of.isoformat(), "sources": coverage,
            "method": "Counts group retained records by source, type, frequency and storage location. Dates show the retained span. Listing snapshots and price histories have separate counts."}


def published_political_events(conn: Any, limit: int = 1_500) -> list:
    """Keep official and explicitly qualified historical events in the published snapshot."""
    from psycopg.rows import dict_row

    with conn.cursor(row_factory=dict_row) as cursor:
        records = cursor.execute("""
            select data from (
                select data, observed_at, key, row_number() over (partition by data->>'country'
                    order by (data->>'verification' = 'official_record') desc, observed_at desc, key) as per_country
                from quant_research.observations where source = 'political-history' and kind = 'political_event'
            ) ranked where per_country <= 100 order by per_country, observed_at desc, key limit %s
        """, (limit,))
        allowed = ("country", "operation", "role", "person", "title", "url", "reference_urls", "provider",
                   "verification", "date_start", "date_end", "date_basis", "time_precision")
        return [{key: row["data"][key] for key in allowed if key in row["data"]} for row in records]


def sector_profit_history(conn: Any) -> list[dict]:
    from .research_country import _chart

    series = {}
    rows = conn.execute("""
        select key, observed_at::date, data->>'sector', data->>'url', (data->>'value')::double precision
        from quant_research.observations where source = 'bea-sector-profits' and kind = 'series'
        order by key, observed_at
    """)
    for key, stamp, sector, url, value in rows:
        entry = series.setdefault(key, {"key": key, "sector": sector, "url": url, "history": []})
        entry["history"].append({"date": stamp.isoformat(), "value": value})
    for entry in series.values():
        points = entry["history"]
        newest = points[-1]
        prior_year = next((point for point in reversed(points[:-1])
                           if point["date"] == f"{int(newest['date'][:4]) - 1}{newest['date'][4:]}"), None)
        entry.update(latest=newest, first=points[0]["date"], observations=len(points),
                     change_yoy=newest["value"] - prior_year["value"] if prior_year else None,
                     history=_chart(points, 100))
    return sorted(series.values(), key=lambda row: row["sector"])


def dashboard_payload(section: str | None = None, *, summary: bool = False) -> dict:
    if not (os.environ.get("RESEARCH_READ_DATABASE_URL") or os.environ.get("RESEARCH_DATABASE_URL")):
        return {} if section is not None else empty_dashboard("unconfigured", "The research database connection is unconfigured.")
    try:
        with connection(read_only=True) as conn:
            with conn.transaction():
                conn.execute("set transaction read only")
                conn.execute("set local statement_timeout = '4s'")
                if section is not None:
                    row = conn.execute("select payload -> %s::text from research_ops.dashboard where singleton", (section,)).fetchone()
                elif summary:
                    row = conn.execute("select payload - 'learning' - 'briefing' from research_ops.dashboard where singleton").fetchone()
                else:
                    row = conn.execute("select payload - 'briefing' from research_ops.dashboard where singleton").fetchone()
        if section is not None:
            return row[0] if row and row[0] else {}
        return row[0] if row and row[0] else empty_dashboard("empty", "Waiting for the first research refresh.")
    except Exception:
        # Connection errors can contain private server details. Keep diagnostics out of the public API.
        return {} if section is not None else empty_dashboard("unavailable", "The research snapshot is temporarily unavailable.")


def private_equity_rows(conn: Any) -> Iterable[dict]:
    from psycopg.rows import dict_row

    with conn.cursor(row_factory=dict_row) as cursor:
        records = cursor.execute("""
            select source, kind, key, observed_at, data
            from quant_research.observations where source = 'keyless-us-equity' and kind = 'bar'
              and observed_at >= now() - interval '750 days'
            order by key, observed_at
        """)
        for row in records:
            yield {**row, "domain": "quantitative", "observed_at": row["observed_at"].isoformat()}


def briefing_payload(country: str | None = None, *, private: bool = False) -> dict:
    if country is None:
        snapshot = dashboard_payload("briefing")
        if private and snapshot.get("company", {}).get("companies"):
            from .research_company import with_private_prices

            try:
                with connection(read_only=True) as conn:
                    conn.execute("set transaction read only")
                    conn.execute("set local statement_timeout = '4s'")
                    snapshot["company"] = with_private_prices(snapshot["company"], private_equity_rows(conn), datetime.now(timezone.utc))
            except Exception:
                snapshot["company"]["private_price_status"] = "unavailable"
        return snapshot
    import re
    from .research_country import country_report

    if not re.fullmatch(r"[A-Z]{3}", country):
        raise ValueError("Invalid country code")
    try:
        # Only the requested country's published records are selected.
        with connection(read_only=not private) as conn:
            conn.execute("set transaction read only")
            conn.execute("set local statement_timeout = '8s'")
            return {"country": country_report(report_country_rows(conn, country, published=not private),
                                              datetime.now(timezone.utc), country_code=country)}
    except Exception:
        return {"country": {"status": "unavailable", "countries": []}}


def empty_dashboard(status: str, detail: str) -> dict:
    return {"status": status, "detail": detail, "generated_at": None, "storage": "postgresql",
            "coverage": [], "quantitative": {}, "news": {}, "prediction": {}}
