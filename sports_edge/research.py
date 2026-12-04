"""Collect, archive, and publish read-only research data."""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError

from . import research_fundamentals as fundamentals
from . import research_store as store


def _status(exc: Exception) -> str:
    if isinstance(exc, HTTPError):
        return f"Upstream HTTP {exc.code}"
    if isinstance(exc, URLError):
        return "Upstream connection failed"
    if isinstance(exc, TimeoutError):
        return "Upstream timed out"
    if type(exc).__name__ == "SourceError":
        if status := re.search(r"\bHTTP ([45][0-9]{2})\b", str(exc)):
            return f"Upstream HTTP {status.group(1)}"
        if any(word in str(exc).lower() for word in ("timed out", "timeout")):
            return "Upstream timed out"
    return f"Collection failed ({type(exc).__name__})"


def _ingest(source: str, domain: str, collector, archive: Path | None) -> dict:
    temp = None
    destination = None
    count = 0
    try:
        if archive is not None:
            timestamp = datetime.now(timezone.utc)
            folder = archive / domain / source / timestamp.date().isoformat()
            folder.mkdir(parents=True, exist_ok=True)
            fd, temp = tempfile.mkstemp(suffix=".part", dir=folder)
            os.close(fd)
            destination = folder / f"{timestamp:%H%M%S.%f}.jsonl.gz"
        with store.connection() as conn:
            lock = conn.execute("select pg_try_advisory_xact_lock(hashtext(%s))", (f"research:{source}",)).fetchone()
            if not lock[0]:
                return {"name": source, "status": "busy", "rows": 0}
            batch = []
            target = gzip.open(temp, "wt", encoding="utf-8", compresslevel=6) if temp else None
            try:
                for record in collector():
                    row = store.normalize(record, domain, source)
                    if target:
                        target.write(json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")
                    batch.append(row)
                    count += 1
                    if len(batch) == 1_000:
                        store.write_batch(conn, domain, batch)
                        batch.clear()
                if batch:
                    store.write_batch(conn, domain, batch)
            finally:
                if target:
                    target.close()
            detail = "Public observations stored" if count else "Upstream returned zero usable observations"
            status = "ready" if count else "empty"
            store.mark_source(conn, source, domain, status, count, detail)
        result = {"name": source, "status": status, "rows": count}
        if count and temp and destination:
            try:
                os.replace(temp, destination)
            except OSError:
                result["detail"] = "PostgreSQL committed; local archive could not be finalized"
        return result
    except Exception as exc:
        detail = _status(exc)
        with store.connection() as conn:
            lock = conn.execute("select pg_try_advisory_xact_lock(hashtext(%s))", (f"research:{source}",)).fetchone()
            if lock[0]:
                store.mark_source(conn, source, domain, "error", 0, detail)
        return {"name": source, "status": "error", "rows": 0, "detail": detail}
    finally:
        if temp:
            Path(temp).unlink(missing_ok=True)


def _archive_only(source: str, domain: str, collector, archive: Path) -> dict:
    now = datetime.now(timezone.utc)
    folder = archive / domain / source / now.date().isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(suffix=".part", dir=folder)
    os.close(fd)
    count = 0
    try:
        with gzip.open(temp, "wt", encoding="utf-8", compresslevel=6) as target:
            for record in collector():
                row = store.normalize(record, domain, source)
                target.write(json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")
                count += 1
        if count:
            os.replace(temp, folder / f"{now:%H%M%S.%f}.jsonl.gz")
        return {"name": source, "status": "ready" if count else "empty", "rows": count}
    except Exception as exc:
        return {"name": source, "status": "error", "rows": 0, "detail": _status(exc)}
    finally:
        Path(temp).unlink(missing_ok=True)


def _source_domains():
    from .research_commodity_history import SOURCE as commodities
    from .research_company import SOURCES as company
    from .research_country import COUNTRY_SOURCES as country
    from .research_horizon_history import SOURCE as horizon
    from .research_listing_history import LISTING_HISTORY_SOURCES as listings
    from .research_political_history import SOURCE as politics
    from .research_private_equity import SOURCE as equity
    from .research_sources import available_sources, source_domain
    from .research_training_history import SOURCE as training
    from .research_venue_history import SOURCES as venues

    domains = {source: source_domain(source) for source in available_sources()}
    quant = (*company, *country, *listings, politics, equity, commodities, "twse-equity-history")
    prediction = (horizon, training, *venues)
    domains.update({name: "quantitative" for name in (*quant, fundamentals.SOURCE, fundamentals.ISSUER_SOURCE)})
    domains.update({name: "prediction" for name in prediction})
    domains["gdelt-2026-sample"] = "news"
    return domains, set((*quant, *prediction, "gdelt-2026-sample", "news-history-2026"))


def publish(*, update_briefing: bool = False) -> dict:
    from psycopg.types.json import Jsonb

    from .research_briefing import build_briefing
    from .research_insights import _timestamp, build_insights
    from .research_cycle import learning_state, recent_reviews

    with store.connection() as conn:
        conn.execute("select pg_advisory_xact_lock(hashtext('polymarket-research-dashboard'))")
        now = datetime.now(timezone.utc)
        observed_sources = store.coverage(conn)
        saved = {source["name"] for source in observed_sources}
        known, _ = _source_domains()
        for name, domain in known.items():
            if name not in saved:
                observed_sources.append({"name": name, "domain": domain, "status": "pending", "rows": 0,
                                         "updated_at": None, "last_success_at": None, "detail": "No completed collection"})
        observed_sources.sort(key=lambda source: (source["domain"], source["name"]))
        rows = list(store.analysis_rows(conn))
        payload = build_insights(rows, as_of=now)
        payload["learning"] = learning_state(conn)
        payload["learning"]["assistant_reviews"] = recent_reviews(conn)
        payload["quantitative"]["valuations"] = fundamentals.valuations(rows, now.date())
        payload["quantitative"]["yield_curve"] = fundamentals.yield_curve(rows)
        previous_row = conn.execute("select payload -> 'briefing' from research_ops.dashboard where singleton").fetchone()
        previous = previous_row[0] if previous_row else None
        updated = _timestamp(previous.get("generated_at")) if previous else None
        if update_briefing or updated is None or now - updated >= timedelta(hours=2):
            payload["briefing"] = build_briefing(rows, list(store.report_country_rows(conn)), payload, now)
            payload["briefing"]["history"] = store.history_coverage(conn, now)
            payload["briefing"]["political_events"] = store.published_political_events(conn)
            payload["briefing"]["sector_profit_history"] = store.sector_profit_history(conn)
        else:
            payload["briefing"] = previous
        retained = {}
        for item in payload["briefing"].get("history", {}).get("sources", ()):
            counts = retained.setdefault(item["source"], {})
            location = item["location"]
            counts[location] = counts.get(location, 0) + item["observations"]
        for item in observed_sources:
            if item["status"] == "pending" and item["name"] in retained:
                counts = retained[item["name"]]
                location = "PostgreSQL" if "PostgreSQL" in counts else "local archive"
                item.update(status="retained", rows=counts[location], detail=f"Historical observations retained in {location}.")
            elif item["status"] == "pending" and item["name"] == "benchmark-bars":
                item.update(status="disabled", detail="Optional quote provider. Official index history is collected through FRED.")
        payload["briefing_context"] = [
            {key: item[key] for key in ("title", "fact", "interpretation", "category")}
            for item in payload["briefing"].get("insights", [])[:18]
        ]
        populated_domains = {row["domain"] for row in rows}
        complete = len(populated_domains) == len(store.SCHEMAS) and all(source["status"] != "error" for source in observed_sources)
        payload.update(
            status="ready" if complete else "partial" if rows else "empty",
            generated_at=now.isoformat(), storage="postgresql", coverage=observed_sources,
        )
        conn.execute("""
            insert into research_ops.dashboard (generated_at, payload) values (%s, %s)
            on conflict (singleton) do update set generated_at = excluded.generated_at, payload = excluded.payload
        """, (now, Jsonb(payload, dumps=lambda value: json.dumps(value, allow_nan=False))))
    return payload


def sync_archive(root: Path) -> int:
    count = 0
    with store.connection() as conn:
        conn.execute("select pg_advisory_xact_lock(hashtext('polymarket-research-replay'))")
        for path in sorted(root.glob("*/*/*/*.jsonl.gz")):
            domain, source = path.relative_to(root).parts[:2]
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                batch = []
                for line in handle:
                    batch.append(store.normalize(json.loads(line), domain, source))
                    count += 1
                    if len(batch) == 1_000:
                        store.write_batch(conn, domain, batch)
                        batch.clear()
                if batch:
                    store.write_batch(conn, domain, batch)
    return count


def catalog_archives(roots: list[Path]) -> int:
    """Publish statistics about compressed local history without transferring its raw records."""
    from collections import defaultdict

    now = datetime.now(timezone.utc)
    buckets = defaultdict(set)
    entities = defaultdict(set)
    for root in roots:
        for path in sorted(root.glob("*/*/*/*.jsonl.gz")):
            domain, source = path.relative_to(root).parts[:2]
            with gzip.open(path, "rt", encoding="utf-8") as file:
                for line in file:
                    row = store.normalize(json.loads(line), domain, source)
                    frequency = row["data"].get("frequency") or ""
                    if not frequency and row["kind"] == "odds" and isinstance(row["data"].get("resolution_seconds"), int):
                        frequency = f"{row['data']['resolution_seconds']}s"
                    key = (domain, source, row["kind"], frequency)
                    identity = row["data"].get("market_key") or row["data"].get("symbol") or row["key"]
                    buckets[key].add((row["key"], row["observed_at"]))
                    entities[key].add(identity)
    by_domain = defaultdict(list)
    for group, records in buckets.items():
        domain, source, kind, frequency = group
        earliest = min(stamp[:10] for _, stamp in records)
        latest = max(stamp[:10] for _, stamp in records)
        by_domain[domain].append({"domain": domain, "source": "local-archive-inventory", "kind": "archive_coverage",
                                  "key": ":".join(group[1:]), "observed_at": now.isoformat(),
                                  "data": {"source": source, "kind": kind, "frequency": frequency,
                                           "observations": len(records), "entities": len(entities[group]),
                                           "first": earliest, "last": latest, "location": "local archive"}})
    with store.connection() as conn:
        for domain, rows in by_domain.items():
            store.write_batch(conn, domain, rows)
    return len(buckets)


def main() -> int:
    from .research_sources import collect
    from .research_commodity_history import SOURCE as COMMODITIES_SOURCE, collect_commodity_history
    from .research_company import SOURCES as COMPANY_SOURCES, collect_company
    from .research_country import COUNTRY_SOURCES, WDI_SOURCE, collect_country
    from .research_listing_history import LISTING_HISTORY_SOURCES, collect_listing_history
    from .research_political_history import SOURCE as POLITICAL_SOURCE, collect_political_history
    from .research_venue_history import SOURCES as HISTORY_SOURCES, collect_venue_history
    from .research_private_equity import SOURCE as PRIVATE_EQUITY, collect_equity
    from .research_horizon_history import SOURCE as HORIZON_SOURCE, collect_horizon_history
    from .research_training_history import SOURCE as TRAINING_SOURCE, collect_training_history

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate")
    commands.add_parser("sources")
    commands.add_parser("publish")
    restore = commands.add_parser("replay", help="Import compressed observations into the configured PostgreSQL database")
    restore.add_argument("archive", type=Path)
    catalog = commands.add_parser("catalog-archive", help="Store counts and dates for local archives")
    catalog.add_argument("archives", type=Path, nargs="+")
    refresh = commands.add_parser("refresh")
    refresh.add_argument("--source", action="append", default=[])
    refresh.add_argument("--domain", choices=tuple(store.SCHEMAS), action="append", default=[])
    refresh.add_argument("--limit", type=int, default=80)
    refresh.add_argument("--lookback-days", type=int, default=400)
    refresh.add_argument("--workers", type=int, default=4, choices=range(1, 7))
    refresh.add_argument("--archive", type=Path, default=None)
    refresh.add_argument("--archive-only", action="store_true", help="Collect to compressed disk without connecting to PostgreSQL")
    refresh.add_argument("--no-publish", action="store_true", help="Defer dashboard publication until several collections are complete")
    refresh.add_argument("--country", action="append", default=[], metavar="ISO3")
    refresh.add_argument("--indicator", action="append", default=[], metavar="WDI_CODE")
    args = parser.parse_args()
    domains, historical_only = _source_domains()
    if args.command == "sources":
        print(json.dumps(domains, indent=2))
        return 0
    if args.command == "refresh":
        if not 1 <= args.limit <= 100_000 or not 1 <= args.lookback_days <= 30_000:
            parser.error("--limit must be 1..100000 and --lookback-days must be 1..30000")
        if set(args.source) - domains.keys():
            parser.error("unknown --source; use the sources command to list available sources")
        chosen = list(dict.fromkeys(args.source + [name for name, domain in domains.items()
                                                  if domain in args.domain and name not in historical_only]))
        if not chosen:
            chosen = [name for name in domains if name not in historical_only]
        if any(not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name) for name in chosen):
            parser.error("invalid source name")
        if args.archive_only and (not args.archive or not args.source or
                                  {fundamentals.SOURCE, TRAINING_SOURCE, HORIZON_SOURCE}.intersection(chosen)):
            parser.error("--archive-only needs --archive, explicit sources, and collectors that do not use PostgreSQL")
        if any(not re.fullmatch(r"[A-Z]{3}", code) for code in args.country):
            parser.error("--country must be an uppercase ISO3 code")
        if ((args.country and set(chosen).difference({WDI_SOURCE, POLITICAL_SOURCE}))
                or (args.indicator and chosen != [WDI_SOURCE])):
            parser.error("country and indicator filters apply to World Bank or political history")
    try:
        if args.command == "migrate":
            with store.connection() as conn:
                store.migrate(conn)
            print("Research schemas verified")
            return 0
        if args.command == "replay":
            if not args.archive.is_dir():
                parser.error("archive directory does not exist")
            print(json.dumps({"replayed_observations": sync_archive(args.archive)}))
            return 0
        if args.command == "catalog-archive":
            if any(not archive.is_dir() for archive in args.archives):
                parser.error("archive directory does not exist")
            print(json.dumps({"archive_coverage_entries": catalog_archives(args.archives)}))
            return 0
        if args.command == "publish":
            payload = publish(update_briefing=True)
            print(json.dumps({"status": payload["status"], "generated_at": payload["generated_at"]}))
            return 0
        def run(name):
            def readings():
                if name == fundamentals.SOURCE:
                    with store.connection() as conn:
                        counts = fundamentals.mention_counts(store.analysis_rows(conn, kinds_filter={"market", "article"}))
                    return fundamentals.collect_fundamentals(limit=args.limit, lookback_days=args.lookback_days, records=counts)
                if name == fundamentals.ISSUER_SOURCE:
                    return fundamentals.collect_verified_statements(limit=args.limit, lookback_days=args.lookback_days)
                if name == PRIVATE_EQUITY:
                    return collect_equity(limit=args.limit, lookback_days=args.lookback_days)
                if name == COMMODITIES_SOURCE:
                    rows = collect_commodity_history(limit=args.limit, lookback_days=args.lookback_days)
                    return rows if args.archive_only else (row for row in rows if row["data"].get("measure") == "index")
                if name in COUNTRY_SOURCES:
                    return collect_country(name, limit=args.limit, lookback_days=args.lookback_days,
                                           countries=args.country, indicators=args.indicator)
                if name in LISTING_HISTORY_SOURCES:
                    return collect_listing_history(name, limit=args.limit, lookback_days=args.lookback_days)
                if name in HISTORY_SOURCES:
                    return collect_venue_history(name, limit=args.limit, lookback_days=args.lookback_days)
                if name == POLITICAL_SOURCE:
                    filters = {"countries": tuple(args.country)} if args.country else {}
                    return collect_political_history(limit=args.limit, lookback_days=args.lookback_days, **filters)
                if name in COMPANY_SOURCES:
                    return collect_company(name, limit=args.limit, lookback_days=args.lookback_days)
                if name == HORIZON_SOURCE:
                    return collect_horizon_history(limit=args.limit, lookback_days=args.lookback_days)
                if name == TRAINING_SOURCE:
                    return collect_training_history(min(args.limit, 1200), min(args.lookback_days, 365))
                if name == "twse-equity-history":
                    from .research_equity_history import collect_equity_history
                    return collect_equity_history(limit=args.limit, lookback_days=args.lookback_days)
                if name == "gdelt-2026-sample":
                    from .research_gdelt import collect_gdelt
                    return collect_gdelt(limit=args.limit, lookback_days=args.lookback_days)
                return collect(name, limit=args.limit, lookback_days=args.lookback_days)
            if args.archive_only:
                return _archive_only(name, domains[name], readings, args.archive)
            return _ingest(name, domains[name], readings, args.archive)
        max_database_mb = int(os.environ.get("RESEARCH_MAX_DATABASE_MB", "0"))
        if max_database_mb and not args.archive_only:
            with store.connection() as conn:
                size = conn.execute("select pg_database_size(current_database())").fetchone()[0]
            if size > max_database_mb * 1024**2:
                print(f"Research refresh skipped above the configured {max_database_mb} MiB database budget.", file=sys.stderr)
                return 2
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            results = list(pool.map(run, (name for name in chosen if name != fundamentals.SOURCE)))
        if fundamentals.SOURCE in chosen:
            results.append(run(fundamentals.SOURCE))
        force_report = any(result["status"] == "ready" and result["name"] in historical_only for result in results)
        payload = ({"status": "deferred", "generated_at": None} if args.archive_only or args.no_publish
                   else publish(update_briefing=force_report))
        print(json.dumps({"status": payload["status"], "generated_at": payload["generated_at"], "sources": results}))
        return 0 if any(result["status"] == "ready" for result in results) else 2
    except Exception as exc:
        print(f"Research command failed ({type(exc).__name__}). Check database configuration and migration status.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
