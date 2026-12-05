"""Collect observed one-minute prediction history from public HTTP endpoints."""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from statistics import median
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import research_sources as api
from .research_store import normalize
from .research_venue_history import _sample

SECOND = 60
MAX_DOCUMENT_BYTES = 16 * 1024 * 1024
SNAPSHOT = "https://polymarket-research-dashboard.vercel.app/api/research"
POLY_DATA = f"{api.POLYMARKET_DATA}/prices-history"
POLY_CLOB = "https://clob.polymarket.com/prices-history"
KALSHI_CURRENT = f"{api.KALSHI}/markets/candlesticks"
KALSHI_ARCHIVE_DOC = "https://docs.kalshi.com/api-reference/historical/get-historical-market-candlesticks"
STOP_STATUSES = {401, 403, 429}
PROVIDERS = {
    "polymarket-data": ("polymarket-minute-data", "https://docs.polymarket.com/api-reference/markets/get-a-tokens-price-history"),
    "polymarket-clob": ("polymarket-minute-clob", "https://docs.polymarket.com/api-reference/markets/get-prices-history"),
    "kalshi-current": ("kalshi-minute-current", "https://docs.kalshi.com/api-reference/market/batch-get-market-candlesticks"),
    "kalshi-archive": ("kalshi-minute-archive", KALSHI_ARCHIVE_DOC),
}
TOKEN = re.compile(r"[1-9][0-9]{0,77}")
TICKER = re.compile(r"[A-Z0-9._-]{2,100}")
CATEGORIES = {"macroeconomics", "politics", "stocks_trade"}


class PublicReadError(RuntimeError):
    def __init__(self, status: int | None, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


@dataclass(frozen=True)
class Market:
    venue: str
    key: str
    title: str
    category: str
    url: str
    token: str | None = None
    opened_at: int | None = None
    closed_at: int | None = None


@dataclass(frozen=True)
class Window:
    provider: str
    market: Market
    start: int
    end: int

    @property
    def source(self):
        return PROVIDERS[self.provider][0]

    @property
    def endpoint(self):
        if self.provider == "polymarket-data":
            return POLY_DATA
        if self.provider == "polymarket-clob":
            return POLY_CLOB
        if self.provider == "kalshi-current":
            return KALSHI_CURRENT
        return f"{api.KALSHI}/historical/markets/{quote(self.market.key, safe='')}/candlesticks"


@dataclass(frozen=True)
class Observation:
    stamp: int
    probability: float
    basis: str
    width: int | None
    bid: float | None = None
    ask: float | None = None


def read_public(url, params=None):
    if params:
        url += "?" + urlencode(params)
    request = Request(url, headers={"Accept": "application/json", "User-Agent": api.USER_AGENT})
    try:
        with build_opener(NoRedirect).open(request, timeout=7) as reply:
            status = reply.status
            body = reply.read(MAX_DOCUMENT_BYTES + 1)
    except HTTPError as exc:
        exc.close()
        raise PublicReadError(exc.code, "upstream_http") from exc
    except (TimeoutError, URLError, OSError) as exc:
        reason = exc.reason if isinstance(exc, URLError) else exc
        raise PublicReadError(None, "timeout" if isinstance(reason, TimeoutError) else "connection_error") from exc
    if len(body) > MAX_DOCUMENT_BYTES:
        raise PublicReadError(status, "response_size_limit")
    try:
        result = json.loads(body)
    except (ValueError, UnicodeError) as exc:
        raise PublicReadError(status, "invalid_json") from exc
    if status != 200 or not isinstance(result, dict):
        raise PublicReadError(status, "unexpected_document")
    return result


def _items(document, key):
    rows = document.get(key) if isinstance(document, dict) else None
    if not isinstance(rows, list):
        raise PublicReadError(200, f"missing_{key}_array")
    return [row for row in rows if isinstance(row, dict)]


def _iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat()


def _ts(value):
    parsed = api._timestamp(value) if isinstance(value, str) and value else None
    return int(parsed.timestamp()) if parsed else None


def _market_url(venue, value):
    if isinstance(value, str):
        prefixes = ("https://polymarket.com/event/",) if venue == "polymarket" else ("https://kalshi.com/markets/",)
        if value.startswith(prefixes):
            return value
    return ""


def _dashboard_markets(payload, venue, limit):
    prediction = payload.get("prediction")
    if not isinstance(prediction, dict) or not isinstance(prediction.get("markets"), list):
        return []
    rows = _items(prediction, "markets")
    result = []
    seen = set()
    for item in rows:
        key = str(item.get("key") or "")
        category = item.get("category")
        if (str(item.get("source", "")).casefold() != venue or not key or key in seen or category not in CATEGORIES
                or item.get("quote_status") not in {"current", "unquoted"} or not item.get("title")):
            continue
        token = item.get("asset_id")
        if venue == "polymarket" and (str(item.get("outcome") or "").casefold() != "yes"
                or not key.isdecimal() or not isinstance(token, str) or not TOKEN.fullmatch(token)):
            continue
        if venue == "kalshi" and not TICKER.fullmatch(key):
            continue
        seen.add(key)
        result.append(Market(venue, key, str(item["title"])[:300], category, _market_url(venue, item.get("url")), token))
        if len(result) == limit:
            break
    return result


def _gamma_markets(reader, limit):
    params = {"closed": "false", "tag_id": 120, "include_tag": "true", "limit": min(25, limit * 3)}
    result = []
    seen = set()
    for row in _items(reader(f"{api.GAMMA}/markets/keyset", params), "markets"):
        key, title = str(row.get("id") or ""), row.get("question")
        token = next((token for label, token, _ in api._gamma_outcomes(row) if label.casefold() == "yes"), None)
        tags = row.get("tags")
        if (not key.isdecimal() or key in seen or not isinstance(title, str) or not title or not token or not TOKEN.fullmatch(token)
                or row.get("closed") or row.get("sportsMarketType") or row.get("gameStartTime")
                or (isinstance(tags, list) and api._gamma_tag_slugs(row) & {"sports", "esports", "crypto"})):
            continue
        slug = row.get("slug")
        url = f"https://polymarket.com/market/{slug}" if isinstance(slug, str) and re.fullmatch(r"[a-z0-9-]+", slug, re.I) else ""
        seen.add(key)
        result.append(Market("polymarket", key, title[:300], "stocks_trade", url, token, _ts(row.get("startDate"))))
        if len(result) == limit:
            break
    return result


def _kalshi_markets(reader, limit, *, archive=False):
    endpoint = f"{api.KALSHI}/{'historical/' if archive else ''}markets"
    cohorts = (("KXGOVTSHUTDOWN", "politics"), ("KXCPI", "macroeconomics"),
               ("KXINX", "stocks_trade"), ("KXFEDDECISION", "macroeconomics"))
    series = cohorts[:limit] if archive else (("KXCPI", "macroeconomics"),)
    groups = []
    seen = set()
    for series_ticker, category in series:
        params = {"series_ticker": series_ticker, "limit": 35 if archive else min(40, limit * 5)}
        if not archive:
            params["status"] = "open"
        rows = _items(reader(endpoint, params), "markets")
        if archive:
            rows.sort(key=lambda row: (-(api._number(row.get("volume_fp")) or api._number(row.get("volume")) or 0),
                                       str(row.get("ticker") or "")))
        result = []
        for row in rows:
            key, title, event = row.get("ticker"), row.get("title"), row.get("event_ticker")
            if (not isinstance(key, str) or not TICKER.fullmatch(key) or key in seen or not isinstance(title, str) or not title
                    or row.get("mve_selected_legs") or row.get("is_provisional")):
                continue
            opened, closed = _ts(row.get("open_time")), _ts(row.get("close_time"))
            if archive:
                settled = _ts(row.get("settlement_ts"))
                if not (opened and closed and settled and opened < closed <= settled):
                    continue
                occurrence = _ts(row.get("occurrence_datetime"))
                closed = min(closed, occurrence) if occurrence and occurrence > opened else closed
            elif str(row.get("status", "")).casefold() not in {"active", "open", "trading"}:
                continue
            url = f"https://kalshi.com/markets/{series_ticker.lower()}/{quote(event.lower(), safe='')}" if isinstance(event, str) and event else ""
            seen.add(key)
            result.append(Market("kalshi", key, title[:300], category, url, opened_at=opened, closed_at=closed))
            if len(result) == limit:
                break
        groups.append(result)
    return list(islice(api._interleave(groups), limit))

def _polymarket_rows(reader, window):
    token = window.market.token
    if window.provider == "polymarket-clob":
        payload = reader(window.endpoint, {"market": token, "startTs": window.start, "endTs": window.end, "fidelity": 1})
        return _items(payload, "history"), False, 1
    query = {"token_id": token, "start": window.start, "end": window.end, "bucket_seconds": 60, "limit": 5000}
    result = []
    sent = set()
    for page in range(1, 3):
        payload = reader(window.endpoint, query)
        result.extend(_items(payload, "data"))
        pagination = payload.get("pagination") or {}
        if not isinstance(pagination, dict):
            raise PublicReadError(200, "invalid_pagination")
        cursor = pagination.get("next_cursor")
        if not cursor:
            if pagination.get("has_more"):
                raise PublicReadError(200, "missing_continuation_cursor")
            return result, False, page
        if not isinstance(cursor, str) or cursor in sent:
            raise PublicReadError(200, "repeated_or_invalid_cursor")
        sent.add(cursor)
        query["cursor"] = cursor
    return result, True, page


def _kalshi_rows(reader, window):
    query = {"start_ts": window.start, "end_ts": window.end, "period_interval": 1}
    if window.provider == "kalshi-archive":
        payload = reader(window.endpoint, query)
        if payload.get("ticker") not in {None, window.market.key}:
            raise PublicReadError(200, "archive_ticker_mismatch")
        return _items(payload, "candlesticks"), False, 1
    query.update(market_tickers=window.market.key, include_latest_before_start="false")
    payload = reader(window.endpoint, query)
    group = next((row for row in _items(payload, "markets") if row.get("market_ticker") == window.market.key), None)
    if group is None:
        return [], False, 1
    return _items(group, "candlesticks"), False, 1


def _close(raw, field):
    values = raw.get(field)
    return api._probability(values.get("close_dollars", values.get("close"))) if isinstance(values, dict) else None


def _parse_observation(raw, window):
    if window.provider == "polymarket-data":
        stamp = raw.get("timestamp")
        if type(stamp) is not int or not window.start <= stamp < window.end:
            return None, "outside_requested_window"
        if raw.get("resolution_seconds") != 60:
            return None, "settlement_marker" if raw.get("resolution_seconds") == 0 else "different_or_unknown_bucket"
        probability = api._probability(raw.get("price"))
        return (Observation(stamp, probability, "venue_price_on_reported_60s_grid", SECOND), None) if probability is not None else (None, "invalid_price")

    if window.provider == "polymarket-clob":
        stamp = raw.get("t")
        if type(stamp) is not int or not window.start <= stamp < window.end:
            return None, "outside_requested_window"
        probability = api._probability(raw.get("p"))
        return (Observation(stamp, probability, "clob_history_point_requested_1m", None), None) if probability is not None else (None, "invalid_price")

    stamp = raw.get("end_period_ts")
    if type(stamp) is not int or not window.start < stamp <= window.end:
        return None, "outside_requested_window"
    if stamp % SECOND != 0:
        return None, "off_minute_candle_boundary"
    bid, ask = _close(raw, "yes_bid"), _close(raw, "yes_ask")
    if bid is not None and ask is not None and 0 < bid <= ask < 1:
        return Observation(stamp, (bid + ask) / 2, "yes_bid_ask_close_midpoint", SECOND, bid, ask), None
    trade = _close(raw, "price")
    if trade is not None and 0 < trade < 1:
        return Observation(stamp, trade, "trade_candle_close", SECOND), None
    return None, "no_two_sided_or_trade_close"


def _observations(window, rows):
    unique = {}
    rejected = Counter()
    ambiguous = set()
    for raw in rows:
        point, reason = _parse_observation(raw, window)
        if point is None:
            rejected[reason] += 1
            continue
        previous = unique.get(point.stamp)
        if point.stamp in ambiguous or previous and previous != point:
            ambiguous.add(point.stamp)
            unique.pop(point.stamp, None)
            rejected["ambiguous_timestamp"] += 1
            continue
        if previous:
            rejected["duplicate_timestamp"] += 1
        unique[point.stamp] = point
    return sorted(unique.values(), key=lambda row: row.stamp), dict(rejected)


def _window_summary(window, points, count, pages, continuation, rejected, retained):
    gaps = [right.stamp - left.stamp for left, right in zip(points, points[1:])]
    expected = (window.end - window.start) // SECOND
    occupied = len({point.stamp // SECOND for point in points})
    return {
        "provider": window.provider, "source": window.source, "market_key": window.market.key,
        "market_source": window.market.venue, "category": window.market.category,
        "title": window.market.title, "url": window.market.url, "provider_endpoint": window.endpoint,
        "source_documentation": PROVIDERS[window.provider][1], "http_status": 200,
        "catalog_selection": "bounded_archive_list_ranked_by_provider_total_volume" if window.provider == "kalshi-archive" else "scoped_live_sample",
        "status": "incomplete_pagination" if continuation else "sparse" if points and occupied < expected else "observed" if points else "empty",
        "requested_start": _iso(window.start), "requested_end": _iso(window.end),
        "requested_resolution_seconds": SECOND, "response_pages": pages, "provider_continuation": continuation,
        "response_points": count, "fetched_points": len(points), "stored_points": len(retained),
        "provider_verified_bucket_points": sum(point.width == SECOND for point in retained),
        "earliest": _iso(points[0].stamp) if points else None, "latest": _iso(points[-1].stamp) if points else None,
        "earliest_stored": _iso(retained[0].stamp) if retained else None, "latest_stored": _iso(retained[-1].stamp) if retained else None,
        "expected_minute_slots": expected, "observed_minute_slots": occupied,
        "missing_minute_slots": max(0, expected - occupied), "adjacent_60s_pairs": gaps.count(SECOND),
        "gaps_over_60s": sum(gap > SECOND for gap in gaps), "min_gap_seconds": min(gaps, default=None),
        "median_gap_seconds": median(gaps) if gaps else None, "max_gap_seconds": max(gaps, default=None),
        "latest_lag_seconds": window.end - points[-1].stamp if points else None, "rejected": rejected,
        "basis_counts": dict(Counter(point.basis for point in points)),
    }


def _quote_rows(window, points, retained, collected):
    market = window.market
    retained_times = {point.stamp for point in retained}
    previous = None
    for point in points:
        if point.stamp in retained_times:
            available = point.stamp + SECOND if point.width == SECOND else None
            yield api._odds(
                window.source, market.venue, market.key, "Yes", point.probability, _iso(point.stamp),
                market.title, market.url, market.category, token_id=market.token, resolution_seconds=point.width,
                requested_resolution_seconds=SECOND, price_basis=point.basis, yes_bid=point.bid, yes_ask=point.ask,
                provider_endpoint=window.endpoint, available_at=_iso(available) if available and available <= collected else None,
                availability_basis="reported_bucket_or_candle_clock_plus_60s" if available else "archive_dissemination_unverified",
                previous_observed_gap_seconds=point.stamp - previous if previous is not None else None,
                observed_adjacent_minute=previous is not None and point.stamp - previous == SECOND,
            )
        previous = point.stamp


def _failure(provider, error, window=None):
    return {"provider": provider, "source": PROVIDERS[provider][0], "status": error.reason, "http_status": error.status,
            "market_key": window.market.key if window else None,
            "requested_start": _iso(window.start) if window else None, "requested_end": _iso(window.end) if window else None}


def collect_minutes(*, providers, markets_per_provider, window_minutes, limit, now, reader=read_public, offsets=(0,)):
    """Read bounded live and archive windows. Returns source rows and compact coverage."""
    failures = []
    jobs = []
    catalogs = {}
    clock = now // SECOND * SECOND - SECOND
    active = any(not provider.endswith("-archive") for provider in providers)
    snapshot = None
    if active:
        try:
            snapshot = reader(SNAPSHOT)
        except PublicReadError as error:
            failures.append({"provider": "production-catalog", "status": error.reason, "http_status": error.status})

    def catalog(venue, archive=False):
        key = venue, archive
        if key not in catalogs:
            from_dashboard = _dashboard_markets(snapshot, venue, markets_per_provider) if snapshot and not archive else []
            if from_dashboard:
                catalogs[key] = from_dashboard
            elif venue == "polymarket":
                catalogs[key] = _gamma_markets(reader, markets_per_provider)
            else:
                catalogs[key] = _kalshi_markets(reader, markets_per_provider, archive=archive)
        return catalogs[key]

    for provider in providers:
        venue = "polymarket" if provider.startswith("polymarket-") else "kalshi"
        archived = provider.endswith("-archive")
        try:
            candidates = catalog(venue, archived)
        except PublicReadError as error:
            catalogs[venue, archived] = []
            failures.append(_failure(provider, error))
            continue
        if not candidates:
            failures.append(_failure(provider, PublicReadError(None, "no_eligible_contracts")))
        shifts = offsets if venue == "polymarket" else (0,)
        for market in candidates:
            for age in shifts:
                tip = clock - age * 86400
                if market.closed_at is not None:
                    tip = min(tip, market.closed_at // SECOND * SECOND)
                first = tip - window_minutes * SECOND
                if market.opened_at is not None:
                    first = max(first, (market.opened_at + SECOND - 1) // SECOND * SECOND)
                if first < tip:
                    jobs.append(Window(provider, market, first, tip))

    emitted = defaultdict(list)
    windows = []
    stopped = set()
    used = 0
    for index, window in enumerate(jobs):
        if window.provider in stopped:
            failures.append(_failure(window.provider, PublicReadError(None, "skipped_after_upstream_block"), window))
            continue
        try:
            fetch = _polymarket_rows if window.market.venue == "polymarket" else _kalshi_rows
            raw, continuation, pages = fetch(reader, window)
        except PublicReadError as error:
            failures.append(_failure(window.provider, error, window))
            if error.status in STOP_STATUSES or error.reason in {"timeout", "connection_error"}:
                stopped.add(window.provider)
            continue
        points, rejected = _observations(window, raw)
        per_window = (limit - used) // (len(jobs) - index)
        retained = _sample(points, per_window)
        used += len(retained)
        finding = _window_summary(window, points, len(raw), pages, continuation, rejected, retained)
        windows.append(finding)
        emitted[window.source].extend(_quote_rows(window, points, retained, now))
        emitted[window.source].append(api._row(
            "prediction", window.source, "history_coverage", f"{window.market.key}:Yes:{window.end}", _iso(now),
            **{key: value for key, value in finding.items() if key != "source"},
        ))

    return dict(emitted), {
        "generated_at": _iso(now), "status": ("partial" if failures else "ready") if used else "unavailable" if failures else "empty",
        "quote_rows": used, "verified_bucket_quote_rows": sum(row["provider_verified_bucket_points"] for row in windows),
        "markets_with_quotes": len({(row["market_source"], row["market_key"]) for row in windows if row["stored_points"]}),
        "coverage_windows": len(windows), "windows": windows, "unavailable": failures,
    }


def _write_archive(root, source, rows, now):
    folder = root / "prediction" / source / datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    label = datetime.fromtimestamp(now, timezone.utc).strftime("%H%M%SZ")
    temporary = tempfile.NamedTemporaryFile(dir=folder, suffix=".part", delete=False)
    final = folder / f"{label}.{Path(temporary.name).stem.removeprefix('tmp')}.jsonl.gz"
    try:
        with temporary, gzip.open(temporary, "wt", encoding="utf-8", compresslevel=6) as target:
            for row in rows:
                target.write(json.dumps(normalize(row, "prediction", source), ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")
        os.replace(temporary.name, final)
    finally:
        Path(temporary.name).unlink(missing_ok=True)
    return {"source": source, "file": str(final), "rows": len(rows)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", action="append", choices=tuple(PROVIDERS))
    parser.add_argument("--markets-per-provider", type=int, default=3, choices=range(1, 11), metavar="1..10")
    parser.add_argument("--window-minutes", type=int, default=180)
    parser.add_argument("--polymarket-offset-days", action="append", type=int, help="Query a dated window that many days before current UTC. Repeat up to three times.")
    parser.add_argument("--limit", type=int, default=20_000, help="Maximum normalized quote rows, excluding coverage records.")
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--summary", required=True, type=Path)
    parser.add_argument("--require-quotes", action="store_true")
    args = parser.parse_args()
    offsets = tuple(dict.fromkeys(args.polymarket_offset_days or [0]))
    if (not 1 <= args.window_minutes <= 2880 or not 1 <= args.limit <= 100_000
            or len(offsets) > 3 or any(not 0 <= age <= 30 for age in offsets)):
        parser.error("Use a 1–2,880-minute window, 1–100,000 quotes, and at most three 0–30-day offsets.")
    now = int(datetime.now(timezone.utc).timestamp())
    rows, summary = collect_minutes(
        providers=tuple(dict.fromkeys(args.provider or PROVIDERS)), markets_per_provider=args.markets_per_provider,
        window_minutes=args.window_minutes, limit=args.limit, now=now, offsets=offsets,
    )
    summary["archives"] = [_write_archive(args.archive, source, records, now) for source, records in rows.items()]
    args.summary.parent.mkdir(parents=True, exist_ok=True)
    args.summary.write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps({key: summary[key] for key in ("status", "quote_rows", "verified_bucket_quote_rows", "coverage_windows", "archives")}))
    return int(args.require_quotes and not summary["quote_rows"])


if __name__ == "__main__":
    raise SystemExit(main())
