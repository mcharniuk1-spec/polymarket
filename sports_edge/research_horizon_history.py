"""Collect completed Kalshi candle evidence at two retrospective horizon cutoffs."""

from __future__ import annotations

import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from itertools import islice
from urllib.parse import quote

from . import research_store as store
from .research_learning import _exact_timestamp
from .research_sources import KALSHI, SourceError, _json, _number
from .research_training_history import MAX_AGE, PUBLICATION_MARGIN, SOURCE as BASE_SOURCE


SOURCE = "kalshi-horizon-history"
HORIZONS = (6, 168)
BATCH_SIZE = 45
MAX_CANDIDATES = 320
REQUEST_INTERVAL = 0.25


def horizon_candidates(limit: int, lookback_days: int) -> list[tuple]:
    """Use the settled contracts already present in the 24-hour historical cohort."""
    with store.connection(read_only=True) as conn:
        conn.execute("set transaction read only")
        return conn.execute("""
            with established as (
                select key, data, row_number() over (
                    partition by data->>'event_key'
                    order by (data->>'cutoff_anchor' = 'scheduled_close') desc nulls last,
                             observed_at desc, key
                ) as event_rank
                from prediction_research.observations
                where source = %s and kind = 'training_example'
                  and data->>'market_source' = 'kalshi'
                  and data->>'event_key' <> ''
                  and observed_at >= now() - make_interval(days => %s)
            ), matched as (
                select settled.key, settled.data, settled.observed_at,
                       row_number() over (
                           partition by (settled.observed_at at time zone 'UTC')::date, settled.data->>'category'
                           order by md5(settled.key)
                       ) as daily_rank
                from established
                join lateral (
                    select key, data, observed_at
                    from prediction_research.observations
                    where source = 'kalshi-resolved' and kind = 'resolution'
                      and key = coalesce(established.data->>'market_key', established.key)
                      and data->>'event_ticker' = established.data->>'event_key'
                      and case data->>'resolved_outcome' when 'Yes' then 'true' when 'No' then 'false' end
                          = established.data->>'resolved_yes'
                    order by observed_at desc limit 1
                ) settled on true
                where established.event_rank = 1
                  and settled.observed_at >= now() - make_interval(days => %s)
            )
            select key, data, observed_at from matched
            order by daily_rank, md5(key) limit %s
        """, (BASE_SOURCE, lookback_days + 1, lookback_days, limit)).fetchall()


def _quote_age(hours: int) -> timedelta:
    # Match the report's per-horizon freshness guard, bounded by the existing six-hour candle window.
    return min(MAX_AGE, timedelta(hours=max(1, hours / 4)))


def _guard(data: dict, resolved_at: datetime, hours: int) -> tuple[datetime, datetime | None] | None:
    if hours not in HORIZONS or resolved_at.tzinfo is None or data.get("resolved_outcome") not in {"Yes", "No"} or not data.get("event_ticker"):
        return None
    cutoff = resolved_at - timedelta(hours=hours)
    opening = _exact_timestamp(data.get("open_at") or data.get("trade_open_at"))
    if opening and opening > cutoff:
        return None
    for field in ("trade_close_at", "occurrence_at"):
        boundary = _exact_timestamp(data.get(field))
        if data.get(field) and (boundary is None or cutoff >= boundary):
            return None
    return cutoff, opening


def _close(candle: dict, field: str) -> float | None:
    values = candle.get(field) or {}
    return _number(values.get("close_dollars", values.get("close"))) if isinstance(values, dict) else None


def horizon_example(ticker: str, data: dict, resolved_at: datetime, candles: list[dict], hours: int) -> dict | None:
    guard = _guard(data, resolved_at, hours)
    if guard is None:
        return None
    cutoff, opening = guard
    lower_bound = cutoff - _quote_age(hours)
    if opening:
        lower_bound = max(lower_bound, opening)
    latest = None
    for candle in candles:
        if not isinstance(candle, dict):
            continue
        stamp = candle.get("end_period_ts")
        if type(stamp) is not int:
            continue
        try:
            observed = datetime.fromtimestamp(stamp, timezone.utc)
        except (OverflowError, OSError, ValueError):
            continue
        available = observed + PUBLICATION_MARGIN
        if not lower_bound <= observed <= available <= cutoff:
            continue
        bid, ask = _close(candle, "yes_bid"), _close(candle, "yes_ask")
        if bid is not None and ask is not None and 0 < bid <= ask < 1:
            probability, price_basis = (bid + ask) / 2, "hourly_bid_ask_midpoint"
        else:
            price = _close(candle, "price")
            if price is None or not 0 < price < 1:
                continue
            probability, price_basis = price, "hourly_trade_close"
        if latest is None or observed > latest[0]:
            latest = observed, available, probability, price_basis
    if latest is None:
        return None
    observed, available, probability, price_basis = latest
    return {"domain": "prediction", "source": SOURCE, "kind": "training_example", "key": f"{ticker}:{hours}h",
            "observed_at": observed.isoformat(), "data": {
                "market_source": "kalshi", "market_key": ticker, "event_key": data["event_ticker"],
                "series_key": data.get("series_ticker"), "outcome": "Yes", "category": data.get("category"),
                "title": data.get("title"), "url": data.get("url"), "resolved_at": resolved_at.isoformat(),
                "cutoff_at": cutoff.isoformat(), "available_at": available.isoformat(), "horizon_hours": hours,
                "cutoff_anchor": "realized_settlement", "resolved_yes": data["resolved_outcome"] == "Yes",
                "probability": probability, "trade_open_at": opening.isoformat() if opening else None,
                "trade_close_at": data.get("trade_close_at"), "occurrence_at": data.get("occurrence_at"),
                "provenance": "venue_historical_candles", "price_basis": price_basis,
            }}


def _missing(exc: SourceError) -> bool:
    return any(f"HTTP {code}" in str(exc) for code in (400, 404, 422))


def examples_from_candidates(candidates, *, limit: int):
    """Fetch bounded public candle windows for an already verified settlement cohort."""
    groups = defaultdict(list)
    for key, data, resolved in candidates:
        for hours in HORIZONS:
            guard = _guard(data, resolved, hours)
            if guard:
                cutoff, _ = guard
                groups[hours, cutoff.astimezone(timezone.utc).date()].append((key, data, resolved, cutoff))
    next_request = 0.0

    def fetch(url, params):
        nonlocal next_request
        wait = next_request - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        next_request = time.monotonic() + REQUEST_INTERVAL
        return _json(url, params)

    def rows():
        for (hours, _), cohort in groups.items():
            for start in range(0, len(cohort), BATCH_SIZE):
                batch = cohort[start:start + BATCH_SIZE]
                cutoffs = [row[3] for row in batch]
                window = {"start_ts": int((min(cutoffs) - _quote_age(hours)).timestamp()),
                          "end_ts": int(max(cutoffs).timestamp()), "period_interval": 60}
                try:
                    response = fetch(f"{KALSHI}/markets/candlesticks", {
                        **window, "market_tickers": ",".join(row[0] for row in batch),
                    })
                    by_ticker = {row["market_ticker"]: row["candlesticks"] for row in response["markets"]}
                except SourceError as exc:
                    if not _missing(exc):
                        raise
                    by_ticker = {}
                for key, data, resolved_at, _ in batch:
                    candles = by_ticker.get(key)
                    if candles is None:
                        try:
                            archived = fetch(f"{KALSHI}/historical/markets/{quote(key, safe='')}/candlesticks", window)
                            candles = archived["candlesticks"]
                        except SourceError as exc:
                            if _missing(exc):
                                continue
                            raise
                    example = horizon_example(key, data, resolved_at, candles, hours)
                    if example:
                        yield example

    yield from islice(rows(), limit)


def collect_horizon_history(*, limit: int, lookback_days: int):
    """Read the existing cohort, then emit at most limit alternate-horizon examples."""
    if not 1 <= limit <= MAX_CANDIDATES * len(HORIZONS) or not 1 <= lookback_days <= 3650:
        raise ValueError("unsupported alternate-horizon collection limits")
    candidate_limit = (limit + len(HORIZONS) - 1) // len(HORIZONS)
    yield from examples_from_candidates(horizon_candidates(candidate_limit, lookback_days), limit=limit)
