"""Audit collection receipts and recover bounded public daily evidence."""

from __future__ import annotations

import json
import os
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from . import research_sources as source
from .research_insights import _timestamp
from .research_learning import _probability

DAYS = 7
GITHUB_REPOSITORY = "mcharniuk1-spec/polymarket"
PAPER = "Chronological Paper Coverage"
ZETA = "Zeta Hourly Paper Research"
FIRST_RECEIPT_HOUR = {PAPER: datetime(2026, 12, 6, 19, tzinfo=timezone.utc),
                      ZETA: datetime(2026, 12, 5, 13, tzinfo=timezone.utc)}
RECOVERY_SOURCES = ("news-history-2026", "gdelt-2026-sample", "fred", "polymarket-history",
                    "kalshi-candles", "twse-equity-history", "eia-energy")


def _run_id(url):
    path = urlsplit(url or "").path
    match = re.fullmatch(r"/mcharniuk1-spec/polymarket/actions/runs/(\d+)", path)
    return int(match[1]) if match else None


def github_runs(start, *, token=None):
    """Read Actions metadata only. Publication is checked against archived receipts."""
    rows = []
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "Polymarket research"}
    if token:
        headers["Authorization"] = "Bearer " + token
    for page in range(1, 7):
        params = urlencode({"created": f">={start.date().isoformat()}", "per_page": 100, "page": page})
        url = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/actions/runs?{params}"
        with urlopen(Request(url, headers=headers), timeout=12) as response:
            payload = json.load(response)
        batch = payload["workflow_runs"]
        rows.extend({"id": row["id"], "name": row["name"], "created_at": row["created_at"],
                     "status": row["status"], "conclusion": row["conclusion"], "event": row["event"],
                     "url": row["html_url"]} for row in batch)
        if len(batch) < 100:
            return rows
    raise ValueError("Actions receipt pagination exceeded its bound")


def _fred_daily():
    keys = ("SP500", "NASDAQCOM", "NASDAQ100", "DJIA", "VIXCLS", "DGS2", "DGS10", "DFF", "DCOILWTICO",
            "DCOILBRENTEU", "DHHNGSP", "DTWEXBGS", "DEXUSEU")
    config = source._config()["fred"]
    now = datetime.now(timezone.utc)
    first, last = (now - timedelta(days=45)).date().isoformat(), now.date().isoformat()
    endpoint = "https://fred.stlouisfed.org/graph/fredgraph.csv"

    def read_series(key):
        try:
            label, region, sector, unit, frequency = config[key]
            payload = source._get(endpoint, {"id": key, "cosd": first})
            output = []
            for doc in source._fred_documents(payload):
                reader = source._csv(doc)
                if key not in (reader.fieldnames or []):
                    continue
                for item in reader:
                    day = item.get("observation_date") or item.get("DATE") or ""
                    value = source._number(item.get(key))
                    if first <= day <= last and value is not None:
                        output.append(source._row("quantitative", "fred", "series", key, day, value=value,
                                                  name=label, region=region, sector=sector, unit=unit,
                                                  frequency=frequency, vintage="latest_revision",
                                                  url=f"https://fred.stlouisfed.org/series/{key}"))
            return output
        except (source.SourceError, KeyError, ValueError, OSError):
            return []

    with ThreadPoolExecutor(max_workers=4) as pool:
        groups = list(pool.map(read_series, keys))
    rows = [row for group in groups for row in group]
    return rows, ("published_history" if all(groups) else "partial") if rows else "unavailable"


def _archive_feed(name):
    if name == "fred":
        return _fred_daily()
    if name == "eia-energy":
        from .research_energy_spot import energy_spot

        return energy_spot()
    rows = []
    try:
        if name == "gdelt-2026-sample":
            from .research_gdelt import collect_gdelt

            records = collect_gdelt(limit=270, lookback_days=DAYS + 2)
        elif name == "twse-equity-history":
            from .research_equity_history import collect_equity_history

            records = collect_equity_history(limit=180, lookback_days=DAYS + 1)
        else:
            cap = {"news-history-2026": 80, "polymarket-history": 1800}[name]
            records = source.collect(name, limit=cap, lookback_days=DAYS + 1)
        rows.extend(records)
    except (source.SourceError, OSError, ValueError):
        return rows, "partial" if rows else "unavailable"
    return rows, "published_history" if rows else "no_records_returned"


def _kalshi_history(start, now, positions):
    eligible = {row["key"]: row for row in positions if row["source"] == "kalshi"
                and re.fullmatch(r"[A-Z0-9._-]{1,140}", row["key"])}
    # Sample diverse event groups from contracts already recorded in the ledger.
    by_event = {}
    for row in sorted(eligible.values(), key=lambda item: (item["opened_at"], item["key"]), reverse=True):
        by_event.setdefault(row["event_key"], row)
    keys = [row["key"] for row in list(by_event.values())[:60]]
    records, failed = [], 0
    endpoint = source.KALSHI + "/markets/candlesticks"
    for index in range(0, len(keys), 15):
        batch = set(keys[index:index + 15])
        query = {"market_tickers": ",".join(sorted(batch)), "start_ts": int(start.timestamp()),
                 "end_ts": int(now.timestamp()), "period_interval": 60}
        try:
            response = source._json(endpoint, query)
            for block in response.get("markets", []):
                key = block.get("market_ticker")
                if key not in batch:
                    continue
                row = eligible[key]
                opened = _timestamp(row["opened_at"])
                for bar in block.get("candlesticks", []):
                    end = bar.get("end_period_ts")
                    if type(end) is not int or not query["start_ts"] <= end <= query["end_ts"]:
                        continue
                    clock = datetime.fromtimestamp(end, timezone.utc)
                    available = clock + timedelta(minutes=1)
                    if opened is None or opened > clock or available > now:
                        continue
                    bid = _probability((bar.get("yes_bid") or {}).get("close_dollars"))
                    ask = _probability((bar.get("yes_ask") or {}).get("close_dollars"))
                    trade = _probability((bar.get("price") or {}).get("close_dollars"))
                    mid = bid is not None and ask is not None and 0 < bid <= ask < 1
                    value = (bid + ask) / 2 if mid else trade
                    if value is None or not 0 < value < 1:
                        continue
                    records.append(source._row("prediction", "kalshi-candles", "odds", key, clock.isoformat(),
                                               market_source="kalshi", market_key=key, probability=value,
                                               provider_available_at=available.isoformat(), title=row["title"], url=row["url"],
                                               event_key=row["event_key"], category=row["category"], close_at=row["close_at"],
                                               price_basis="completed_hourly_midpoint" if mid else "completed_hourly_trade"))
        except (source.SourceError, AttributeError, TypeError):
            failed += 1
    return records, ("partial" if failed else "published_history") if records else "unavailable" if failed else "no_records_returned"


def recover(now, positions):
    first = (now - timedelta(days=DAYS)).replace(hour=0, minute=0, second=0, microsecond=0)
    with ThreadPoolExecutor(max_workers=len(RECOVERY_SOURCES)) as pool:
        futures = {name: pool.submit(_archive_feed, name) for name in RECOVERY_SOURCES if name != "kalshi-candles"}
        futures["kalshi-candles"] = pool.submit(_kalshi_history, first, now, positions)
    data, status = [], {}
    for name in RECOVERY_SOURCES:
        rows, result = futures[name].result()
        if name == "eia-energy" and rows:
            fred_dates = {(row["key"], row["observed_at"]) for row in data if row["source"] == "fred"}
            rows = [row for row in rows if (row["key"], row["observed_at"]) not in fred_dates]
            if not rows:
                result = "covered_by_fred"
        status[name] = {"status": result, "rows": len(rows)}
        data.extend({**row, "first_seen_at": now.isoformat(), "last_seen_at": now.isoformat()} for row in rows)
    # Retain exact venue/time identities, including both sides when the provider supplies them.
    unique = {(row["source"], row["key"], row["observed_at"]): row for row in data}
    return list(unique.values()), status


def recovered_batches(rows, now):
    """Daily shadow inputs use completed venue candles, one known ticker per event."""
    grouped = defaultdict(dict)
    for row in rows:
        if row["source"] != "kalshi-candles":
            continue
        observed = _timestamp(row["observed_at"])
        data = row["data"]
        available = _timestamp(data.get("provider_available_at"))
        close = _timestamp(data.get("close_at"))
        clock = datetime.combine(observed.date(), datetime.min.time(), timezone.utc) + timedelta(hours=18)
        if not available or not close or not clock - timedelta(hours=2) <= observed <= available <= clock < close or clock > now:
            continue
        key = data["event_key"]
        old = grouped[clock].get(key)
        if old is None or old["quote_at"] < row["observed_at"]:
            grouped[clock][key] = {
                "source": "kalshi", "key": row["key"], "category": data["category"], "title": data["title"],
                "url": data["url"], "event_key": key, "quote": data["probability"], "quote_at": row["observed_at"],
                "close_at": close.isoformat(), "active": True, "price_basis": data["price_basis"],
            }
    return [(clock, list(picks.values())) for clock, picks in sorted(grouped.items())]


def audit_receipts(now, rounds, archived, recovery, statuses):
    start = (now - timedelta(days=DAYS)).replace(hour=0, minute=0, second=0, microsecond=0)
    last_closed_hour = now.replace(minute=0, second=0, microsecond=0)
    observed = {}
    for row in [*rounds, *archived]:
        clock = _timestamp(row.get("as_of"))
        if clock and start <= clock <= now:
            identity = (row["kind"], row["as_of"])
            observed.setdefault(identity, {key: row.get(key) for key in
                                ("as_of", "kind", "run_url", "reviewed", "forecasted", "available_news", "matched_news", "reported_news", "placed", "settled",
                                 "new_quoted_contracts", "source_health")})
    observed_rows = sorted(observed.values(), key=lambda item: item["as_of"])
    receipt_kinds = {"hourly public collection": PAPER, "published hourly scan": ZETA}
    hours = {(receipt_kinds[row["kind"]], _timestamp(row["as_of"]).replace(minute=0, second=0, microsecond=0))
             for row in observed_rows if row["kind"] in receipt_kinds}
    missing = [{"date": (start + timedelta(hours=i)).date().isoformat(),
                "hour": (start + timedelta(hours=i)).isoformat(), "workflow": name, "reason": "no_published_receipt"}
               for i in range(int((last_closed_hour - start).total_seconds() // 3600))
               for name in (PAPER, ZETA) if start + timedelta(hours=i) >= FIRST_RECEIPT_HOUR[name]
               and (name, start + timedelta(hours=i)) not in hours]
    try:
        runs = github_runs(start, token=os.environ.get("RESEARCH_ACTIONS_TOKEN"))
        status = "ready"
    except (URLError, OSError, KeyError, ValueError):
        runs, status = [], "metadata_unavailable"
    published = {_run_id(row.get("run_url")) for row in observed_rows}
    for run in runs:
        run["publication"] = ("receipt_found" if run["id"] in published else "no_publication_receipt") if run["name"] in (PAPER, ZETA) else "job_status_only"
    by_day = defaultdict(Counter)
    for row in recovery:
        day = row["observed_at"][:10]
        if start.date().isoformat() <= day <= now.date().isoformat():
            by_day[day][row["source"]] += 1
    domains = {"news-history-2026": "news", "gdelt-2026-sample": "news", "fred": "quantitative",
               "twse-equity-history": "quantitative", "twse-history": "quantitative", "eia-energy": "quantitative",
               "kalshi-candles": "prediction", "polymarket-history": "prediction"}
    retrospective = []
    for i in range((now.date() - start.date()).days + 1):
        day = (start + timedelta(days=i)).date().isoformat()
        counts = by_day[day]
        totals = Counter()
        for name, count in counts.items():
            totals[domains[name]] += count
        retrospective.append({"date": day, "status": "archive_evidence" if counts else "no_archived_observations",
                              **{kind: totals[kind] for kind in ("news", "quantitative", "prediction")},
                              "sources": dict(counts)})
    return {"status": status, "observed": observed_rows, "missing": missing, "retrospective": retrospective,
            "runs": runs, "provider_status": statuses, "closed_hours": int((last_closed_hour - start).total_seconds() // 3600),
            "coverage": {"archive_sources": len(statuses), "action_runs": len(runs),
                         "recorded_source_days": len(by_day), "timed_publications": len(observed_rows)}}
