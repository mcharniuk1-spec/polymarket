"""Bounded public quote and settlement archives for supported prediction venues."""

from __future__ import annotations

import math
import re
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from itertools import islice
from urllib.parse import quote

from . import research_sources as api
from .research_training_history import PUBLICATION_MARGIN

POLYMARKET_SOURCE = "polymarket-archived-history"
KALSHI_SOURCE = "kalshi-archived-history"
SOURCES = (POLYMARKET_SOURCE, KALSHI_SOURCE)

MAX_MARKETS = 48
MAX_QUOTE_ROWS = 100_000
MAX_LOOKBACK_DAYS = 3650
CATALOG_PAGES = 2
PRICE_PAGES = 5
PRICE_PAGE_SIZE = 3_000
REQUEST_INTERVAL = 0.25
POLYMARKET_FLOOR = datetime(2022, 11, 18, tzinfo=timezone.utc)
QUOTED_HORIZONS = (6, 24, 168)
POLYMARKET_TAGS = (("macroeconomics", "economy", None), ("politics", "politics", 2),
                   ("stocks_trade", "finance", 120), ("stocks_trade", "business", 107))
SETTLED_STATES = {"finalized", "resolved", "settled"}


@dataclass(frozen=True)
class Market:
    provider: str
    key: str
    category: str
    title: str
    url: str
    event_key: str | None
    opened: datetime | None
    closed: datetime | None
    scheduled_close: datetime | None = None
    occurrence: datetime | None = None
    condition: str | None = None
    token: str | None = None
    yes_index: int = 0
    series: str | None = None
    settled: datetime | None = None
    winner: str | None = None


@dataclass(frozen=True)
class Price:
    time: datetime
    available: datetime
    probability: float
    resolution_seconds: int
    basis: str


class PublicReader:
    def __init__(self):
        self.next_request = 0.0

    def get(self, url: str, params: dict | None = None):
        wait = self.next_request - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.next_request = time.monotonic() + REQUEST_INTERVAL
        return api._json(url, params)


def _records(payload, name: str) -> list:
    rows = payload.get(name) if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise api.SourceError(f"Venue archive: expected {name} array")
    return rows


def _pages(reader, url, params, item_key, response_cursor, request_cursor, max_pages):
    params = params.copy()
    seen = set()
    for _ in range(max_pages):
        payload = reader.get(url, params)
        yield from _records(payload, item_key)
        cursor = payload.get(response_cursor)
        if not cursor:
            return
        if not isinstance(cursor, str) or cursor in seen:
            raise api.SourceError("Venue archive: invalid or repeated catalog cursor")
        seen.add(cursor)
        params[request_cursor] = cursor


def _not_found(exc: api.SourceError) -> bool:
    return "HTTP 404" in str(exc)


def _datetime(value) -> datetime | None:
    return api._timestamp(value) if isinstance(value, str) and value else None


def _epoch(value) -> datetime | None:
    if type(value) is not int:
        return None
    try:
        return datetime.fromtimestamp(value, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _valid_condition(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"0x[0-9a-fA-F]{64}", value) is not None


def _gamma_candidate(raw, category) -> Market | None:
    if not isinstance(raw, dict):
        return None
    tags = raw.get("tags")
    if (raw.get("closed") is not True or raw.get("sportsMarketType") or raw.get("gameStartTime")
            or (isinstance(tags, list) and api._gamma_tag_slugs(raw) & {"sports", "esports", "crypto"})):
        return None
    key, title, condition = str(raw.get("id") or ""), raw.get("question"), raw.get("conditionId")
    outcomes = api.parse_polymarket_list(raw.get("outcomes"))
    if not key.isdecimal() or not isinstance(title, str) or not title or not _valid_condition(condition):
        return None
    if not isinstance(outcomes, list) or {str(name).casefold() for name in outcomes} != {"yes", "no"} or len(outcomes) != 2:
        return None
    token = next((token for label, token, _ in api._gamma_outcomes(raw) if label.casefold() == "yes"), None)
    if not token or re.fullmatch(r"[1-9][0-9]{0,77}", token) is None:
        return None
    events = raw.get("events") or []
    event = events[0] if isinstance(events, list) and events and isinstance(events[0], dict) else {}
    slug = event.get("slug") or raw.get("slug")
    if not isinstance(slug, str) or not re.fullmatch(r"[a-zA-Z0-9._-]+", slug):
        return None
    url = f"https://polymarket.com/event/{slug}"
    return Market("polymarket", key, category, title, url, str(event.get("id") or event.get("slug") or "") or None,
                  _datetime(raw.get("startDate")), _datetime(raw.get("closedTime")), _datetime(raw.get("endDate")),
                  condition=condition.lower(), token=token,
                  yes_index=next(index for index, name in enumerate(outcomes) if str(name).casefold() == "yes"))


def _polymarket_catalog(reader, start, end, limit):
    start = max(start, POLYMARKET_FLOOR)
    if start >= end:
        return
    periods = 1 if end - start <= timedelta(days=30) else 3
    boundaries = [start + (end - start) * index / periods for index in range(periods + 1)]
    positions = [0, periods - 1, 1] if periods == 3 else [0]
    tags = []
    for category, slug, tag in POLYMARKET_TAGS:
        if tag is None:
            try:
                payload = reader.get(f"{api.GAMMA}/tags/slug/{slug}")
            except api.SourceError as exc:
                if _not_found(exc):
                    continue
                raise
            tag = payload.get("id") if isinstance(payload, dict) else None
        if tag:
            tags.append((category, tag))

    # Visit oldest and newest segments before the middle to retain a date-spread sample.
    cap = max(1, math.ceil(limit / max(1, periods * len(tags))))
    seen = set()
    for position in positions:
        for category, tag in tags:
            params = {"closed": "true", "tag_id": tag, "include_tag": "true", "limit": 25,
                      "end_date_min": boundaries[position].isoformat(), "end_date_max": boundaries[position + 1].isoformat()}
            taken = 0
            choices = _pages(reader, f"{api.GAMMA}/markets/keyset", params, "markets", "next_cursor", "after_cursor", CATALOG_PAGES)
            for raw in choices:
                market = _gamma_candidate(raw, category)
                if not market or market.key in seen:
                    continue
                seen.add(market.key)
                yield market
                taken += 1
                if len(seen) == limit:
                    return
                if taken == cap:
                    break


def _kalshi_candidate(raw, category, series, start, end) -> Market | None:
    if not isinstance(raw, dict) or raw.get("mve_selected_legs") or raw.get("is_provisional"):
        return None
    key, title, event = raw.get("ticker"), raw.get("title"), raw.get("event_ticker")
    settled, winner = _datetime(raw.get("settlement_ts")), str(raw.get("result") or "").casefold()
    if (not all(isinstance(value, str) and value for value in (key, title, event)) or not settled
            or not start <= settled <= end or winner not in {"yes", "no"}
            or str(raw.get("status", "")).casefold() not in SETTLED_STATES):
        return None
    url = f"https://kalshi.com/markets/{quote(series.lower(), safe='')}/{quote(event.lower(), safe='')}"
    return Market("kalshi", key, category, title, url, event, _datetime(raw.get("open_time")),
                  _datetime(raw.get("close_time")), _datetime(raw.get("expected_expiration_time")),
                  _datetime(raw.get("occurrence_datetime")), series=series, settled=settled, winner=winner.title())


def _kalshi_catalog(reader, start, end, limit):
    cutoff = reader.get(f"{api.KALSHI}/historical/cutoff")
    cutoff_at = _datetime(cutoff.get("market_settled_ts") if isinstance(cutoff, dict) else None)
    if cutoff_at is None:
        raise api.SourceError("Kalshi archive: no market settlement cutoff timestamp")
    horizon = min(end, cutoff_at - timedelta(microseconds=1))
    if horizon < start:
        return

    seen = set()
    for label, category in api._config()["kalshi_categories"].items():
        candidates = reader.get(f"{api.KALSHI}/series", {"category": label, "include_volume": "true"})
        viable = [row for row in _records(candidates, "series") if isinstance(row, dict) and isinstance(row.get("ticker"), str)]
        viable.sort(key=lambda row: (-(api._number(row.get("volume_fp")) or 0), row["ticker"]))
        selected = [row["ticker"] for row in viable[:4]]
        if label == "Economics" and "KXCPI" not in selected:
            selected = ["KXCPI", *selected[:3]]
        cap = max(1, math.ceil(limit / 9))
        for series in selected:
            seen_events = set()
            choices = _pages(reader, f"{api.KALSHI}/historical/markets",
                             {"series_ticker": series, "limit": 40}, "markets", "cursor", "cursor", CATALOG_PAGES)
            for raw in choices:
                market = _kalshi_candidate(raw, category, series, start, horizon)
                if not market or market.key in seen or market.event_key in seen_events:
                    continue
                seen.add(market.key)
                seen_events.add(market.event_key)
                yield market
                if len(seen) == limit:
                    return
                if len(seen_events) == cap:
                    break


def _polymarket_point(item):
    if not isinstance(item, dict):
        return None
    stamp = _epoch(item.get("timestamp"))
    probability = api._probability(item.get("price"))
    width = item.get("resolution_seconds")
    if stamp is None or probability is None or type(width) is not int or not 1 <= width <= 86_400:
        return None
    # The grid timestamp is not a recorded dissemination time. Wait the entire returned bucket.
    return Price(stamp, stamp + timedelta(seconds=width), probability, width, "venue_historical_price_bucket")


def _polymarket_prices(reader, market, start, end):
    endpoint = f"{api.POLYMARKET_DATA}/prices-history"
    requested = 10_800 if start >= datetime(2026, 7, 1, tzinfo=timezone.utc) else 43_200
    query = {"interval": "max", "bucket_seconds": requested}
    if end - start <= timedelta(days=14):
        query, requested = {"start": int(start.timestamp()), "end": int(end.timestamp())}, None
    mode = "max_then_clip" if requested else "explicit_window"
    metadata = {"provider_endpoint": endpoint, "requested_resolution_seconds": requested, "pages": 0,
                "provider_continuation": False, "excluded_settlement_points": 0,
                "request_mode": mode, "start": start, "end": end}
    if start >= end:
        return [], metadata

    params = {"token_id": market.token, "limit": PRICE_PAGE_SIZE, **query}
    prices, seen, pages, settlements = {}, set(), 0, 0
    for _ in range(PRICE_PAGES):
        payload = reader.get(endpoint, params)
        points = _records(payload, "data")
        pages += 1
        for item in points:
            width = item.get("resolution_seconds") if isinstance(item, dict) else None
            if type(width) is int and width == 0:
                settlements += 1
                continue
            point = _polymarket_point(item)
            if point is None or not start <= point.time <= end:
                continue
            if point.time not in prices or point.resolution_seconds < prices[point.time].resolution_seconds:
                prices[point.time] = point
        pagination = payload.get("pagination") or {}
        cursor = pagination.get("next_cursor")
        if not cursor:
            if pagination.get("has_more"):
                raise api.SourceError("Polymarket history: missing continuation cursor")
            break
        if not isinstance(cursor, str) or cursor in seen:
            raise api.SourceError("Polymarket history: invalid or repeated price cursor")
        seen.add(cursor)
        params["cursor"] = cursor
    metadata.update(pages=pages, provider_continuation=bool(cursor), excluded_settlement_points=settlements)
    return sorted(prices.values(), key=lambda row: row.time), metadata


def _polymarket_point_at_cutoff(reader, market, cutoff):
    endpoint = f"{api.POLYMARKET_DATA}/prices-history"
    as_of = cutoff - timedelta(minutes=1)
    try:
        payload = reader.get(endpoint, {"token_id": market.token, "as_of": int(as_of.timestamp())})
    except api.SourceError as exc:
        if _not_found(exc):
            return None
        raise
    points = [_polymarket_point(item) for item in _records(payload, "data")]
    eligible = [point for point in points if point and point.time <= as_of]
    return max(eligible, key=lambda row: row.time, default=None)

def _kalshi_prices(reader, market, start, end):
    endpoint = f"{api.KALSHI}/historical/markets/{quote(market.key, safe='')}/candlesticks"
    if market.opened:
        start = max(start, market.opened)
    boundaries = [value for value in (end, market.closed, market.occurrence, market.settled) if value is not None]
    end = min(boundaries)
    period = 60 if end - start <= timedelta(days=180) else 1440
    provenance = {"provider_endpoint": endpoint, "requested_resolution_seconds": period * 60, "pages": 0,
                  "provider_continuation": False, "excluded_settlement_points": 0, "start": start, "end": end}
    if start >= end:
        return [], provenance
    try:
        payload = reader.get(endpoint, {"start_ts": int(start.timestamp()), "end_ts": int(end.timestamp()), "period_interval": period})
    except api.SourceError as exc:
        if _not_found(exc):
            return [], provenance
        raise
    provenance["pages"] = 1

    def close(row: dict, key: str):
        price = row.get(key)
        return api._probability(price.get("close_dollars", price.get("close"))) if isinstance(price, dict) else None

    prices = {}
    for item in _records(payload, "candlesticks"):
        if not isinstance(item, dict):
            continue
        stamp = _epoch(item.get("end_period_ts"))
        if stamp is None or not start <= stamp <= end:
            continue
        bid, ask = close(item, "yes_bid"), close(item, "yes_ask")
        if bid is not None and ask is not None and 0 < bid <= ask < 1:
            probability, basis = (bid + ask) / 2, "archived_bid_ask_midpoint"
        else:
            probability, basis = close(item, "price"), "archived_trade_close"
        if probability is not None and 0 < probability < 1:
            prices[stamp] = Price(stamp, stamp + PUBLICATION_MARGIN, probability, period * 60, basis)
    return sorted(prices.values(), key=lambda row: row.time), provenance


def _polymarket_settlement(raw, market, end):
    if not isinstance(raw, dict) or str(raw.get("status", "")).casefold() not in SETTLED_STATES:
        return None
    if str(raw.get("condition_id") or "").lower() != market.condition:
        return None
    at = _datetime(raw.get("resolved_at"))
    values = raw.get("payouts")
    tx = raw.get("transaction_hash")
    if (not at or at > end or (market.opened and at <= market.opened)
            or not isinstance(tx, str) or re.fullmatch(r"0x[0-9a-fA-F]{64}", tx) is None
            or not isinstance(values, list) or len(values) != 2 or any(type(value) not in {int, float} for value in values)
            or sorted(values) != [0, 1]):
        return None
    return at, "Yes" if values[market.yes_index] == 1 else "No", {
        "resolution_source": raw.get("resolution_source"),
        "settlement_time_basis": raw.get("settlement_time_basis"), "transaction_hash": tx,
        "provider_endpoint": f"{api.POLYMARKET_DATA}/resolutions",
    }


def _settlement(market, eligible, end):
    if market.provider == "polymarket":
        return _polymarket_settlement(eligible.get(market.condition), market, end)
    if market.settled and market.winner:
        return market.settled, market.winner, {
            "resolution_source": "kalshi_historical_markets", "settlement_time_basis": "venue_reported_settlement",
            "provider_endpoint": f"{api.KALSHI}/historical/markets",
        }
    return None


def _sample(prices, limit):
    if limit <= 0:
        return []
    if len(prices) <= limit:
        return prices
    if limit == 1:
        return prices[:1]
    return [prices[index * (len(prices) - 1) // (limit - 1)] for index in range(limit)]


def _history_rows(source, market, prices, provenance, emitted, now):
    widths = Counter(row.resolution_seconds for row in prices)
    for row in emitted:
        yield api._odds(source, market.provider, market.key, "Yes", row.probability, row.time.isoformat(),
                        market.title, market.url, market.category, token_id=market.token, resolution_seconds=row.resolution_seconds,
                        available_at=row.available.isoformat() if row.available <= now else None, price_basis=row.basis,
                        provider_endpoint=provenance["provider_endpoint"])
    gaps = [int((b.time - a.time).total_seconds()) for a, b in zip(prices, prices[1:])]
    yield api._row(
        "prediction", source, "history_coverage", f"{market.key}:Yes", now.replace(second=0, microsecond=0).isoformat(),
        market_key=market.key, market_source=market.provider, title=market.title, url=market.url, category=market.category,
        outcome="Yes", token_id=market.token, requested_start=provenance["start"].isoformat(), requested_end=provenance["end"].isoformat(),
        earliest=prices[0].time.isoformat() if prices else None, latest=prices[-1].time.isoformat() if prices else None,
        earliest_stored=emitted[0].time.isoformat() if emitted else None, latest_stored=emitted[-1].time.isoformat() if emitted else None,
        fetched_points=len(prices), stored_points=len(emitted), observed_gap_min_seconds=min(gaps, default=None),
        observed_gap_max_seconds=max(gaps, default=None), resolution_counts=dict(sorted(widths.items())),
        **{key: value for key, value in provenance.items() if key not in {"start", "end"}},
    )


def _trading_cutoff(market, settled, hours):
    cutoff = settled - timedelta(hours=hours)
    if not market.event_key or not market.opened or not market.closed:
        return None
    if market.provider == "polymarket" and not market.scheduled_close:
        return None
    boundaries = [value for value in (market.closed, market.occurrence, market.scheduled_close) if value is not None]
    return cutoff if market.opened <= cutoff < min(boundaries) else None


def _fresh_points(prices, market, cutoff, hours):
    age = timedelta(hours=min(6, max(1, hours / 4)))
    return [point for point in prices if max(market.opened, cutoff - age) <= point.time <= point.available <= cutoff
            and point.resolution_seconds <= 3600 and 0 < point.probability < 1]


def _model_rows(source, market, result, prices):
    settled, winner, provenance = result
    common = {"market_key": market.key, "market_source": market.provider, "event_key": market.event_key,
              "event_ticker": market.event_key, "series_ticker": market.series, "title": market.title,
              "url": market.url, "category": market.category, "resolved_at": settled.isoformat(),
              "open_at": market.opened.isoformat() if market.opened else None,
              "trade_close_at": market.closed.isoformat() if market.closed else None,
              "occurrence_at": market.occurrence.isoformat() if market.occurrence else None,
              "scheduled_close_at": market.scheduled_close.isoformat() if market.scheduled_close else None}
    yield api._row("prediction", source, "resolution", market.key, settled.isoformat(), resolved_outcome=winner,
                   status="settled", **common, **provenance)
    # Outcome labels and trading-window evidence are separate. A later venue settlement
    # cannot make a post-close or post-event quote eligible for retrospective training.
    for hours in QUOTED_HORIZONS:
        cutoff = _trading_cutoff(market, settled, hours)
        if cutoff is None:
            continue
        ready = _fresh_points(prices, market, cutoff, hours)
        if not ready:
            continue
        latest = ready[-1]
        yield api._row("prediction", source, "training_example", f"{market.key}:{hours}h", latest.time.isoformat(),
                       outcome="Yes", resolved_yes=winner == "Yes", cutoff_at=cutoff.isoformat(), horizon_hours=hours,
                       available_at=latest.available.isoformat(), cutoff_anchor="realized_settlement",
                       probability=latest.probability, resolution_seconds=latest.resolution_seconds,
                       price_basis=latest.basis, provenance="venue_historical_price_archive", **common)


def collect_venue_history(source: str, *, limit: int, lookback_days: int):
    """Emit bounded public archival observations. No data are interpolated or forward-filled."""
    if source not in SOURCES or not 1 <= limit <= MAX_QUOTE_ROWS or not 1 <= lookback_days <= MAX_LOOKBACK_DAYS:
        raise ValueError("Unsupported venue archive source or collection limits")
    now = api._now()
    start = now - timedelta(days=lookback_days)
    reader = PublicReader()
    slots = min(MAX_MARKETS, max(1, math.ceil(limit / 160)))
    catalog = _polymarket_catalog if source == POLYMARKET_SOURCE else _kalshi_catalog
    markets = list(islice(catalog(reader, start, now, slots), slots))
    if not markets:
        return
    eligible = {}
    if source == POLYMARKET_SOURCE:
        for index in range(0, len(markets), 20):
            conditions = ",".join(market.condition for market in markets[index:index + 20])
            result = reader.get(f"{api.POLYMARKET_DATA}/resolutions", {"condition": conditions})
            for row in _records(result, "data"):
                if isinstance(row, dict) and _valid_condition(row.get("condition_id")):
                    eligible[row["condition_id"].lower()] = row
    sent = 0
    for index, market in enumerate(markets):
        per_market_budget = (limit - sent) // (len(markets) - index)
        if per_market_budget <= 0:
            break
        result = _settlement(market, eligible, now)
        end = min(now, market.closed or now, result[0] if result else now)
        start_at = max(start, market.opened or start)
        reader_fn = _polymarket_prices if source == POLYMARKET_SOURCE else _kalshi_prices
        prices, provenance = reader_fn(reader, market, start_at, end)
        cutoff = _trading_cutoff(market, result[0], 24) if result and source == POLYMARKET_SOURCE else None
        if cutoff and start_at <= cutoff and not _fresh_points(prices, market, cutoff, 24):
            point = _polymarket_point_at_cutoff(reader, market, cutoff)
            provenance["point_in_time_queries"] = 1
            if point and _fresh_points([point], market, cutoff, 24):
                prices = sorted([*(item for item in prices if item.time != point.time), point], key=lambda row: row.time)
        model_rows = list(_model_rows(source, market, result, prices)) if result else []
        # Preserve observed bounds and the coverage row before budgeting optional model evidence.
        retained_models = model_rows[:max(0, per_market_budget - 3)]
        emitted = _sample(prices, per_market_budget - len(retained_models) - 1)
        yield from _history_rows(source, market, prices, provenance, emitted, now)
        yield from retained_models
        sent += 1 + len(emitted) + len(retained_models)
