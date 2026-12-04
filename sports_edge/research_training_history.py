"""Reconstruct historical Kalshi features from hourly venue candles before settlement."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone

from . import research_store as store
from .research_sources import KALSHI, SourceError, _json, _number


SOURCE = "kalshi-training-history"
LEAD = timedelta(hours=24)
MAX_AGE = timedelta(hours=6)
PUBLICATION_MARGIN = timedelta(minutes=1)


def training_candidates(limit: int, lookback_days: int) -> list[tuple]:
    with store.connection() as conn:
        return conn.execute("""
            with cohorts as (
                select key, data, observed_at,
                       row_number() over (partition by data->>'event_ticker'
                           order by md5(key), observed_at desc) as event_rank
                from prediction_research.observations as settlements
                where settlements.kind = 'resolution' and settlements.source = 'kalshi-resolved'
                  and settlements.observed_at >= now() - make_interval(days => %s)
                  and settlements.data->>'event_ticker' <> ''
                  and not exists (
                      select 1 from prediction_research.observations as examples
                      where examples.source = %s and examples.kind = 'training_example'
                        and examples.data->>'event_key' = settlements.data->>'event_ticker'
                  )
            ), sampled as (
                select key, data, observed_at, row_number() over (
                    partition by (observed_at at time zone 'UTC')::date, data->>'category'
                    order by md5(key)) as daily_rank
                from cohorts where event_rank = 1
            )
            select key, data, observed_at from sampled
            order by daily_rank, md5(key) limit %s
        """, (lookback_days, SOURCE, limit)).fetchall()


def example(ticker: str, data: dict, resolved_at: datetime, candles: list[dict]) -> dict | None:
    cutoff = resolved_at - LEAD
    for field in ("trade_close_at", "occurrence_at"):
        raw = data.get(field)
        if raw:
            try:
                clock = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except (TypeError, ValueError):
                continue
            if clock.tzinfo and cutoff >= clock:
                return None
    latest = None
    for candle in candles:
        stamp = candle.get("end_period_ts")
        if not isinstance(stamp, int) or isinstance(stamp, bool):
            continue
        observed = datetime.fromtimestamp(stamp, timezone.utc)
        available = observed + PUBLICATION_MARGIN
        if not cutoff - MAX_AGE <= observed <= available <= cutoff:
            continue
        def close(field):
            values = candle.get(field) or {}
            return _number(values.get("close_dollars", values.get("close")))
        bid, ask = close("yes_bid"), close("yes_ask")
        if bid is not None and ask is not None and 0 < bid <= ask < 1:
            probability, price_basis = (bid + ask) / 2, "hourly_bid_ask_midpoint"
        else:
            price = close("price")
            if price is None or not 0 < price < 1:
                continue
            probability, price_basis = price, "hourly_trade_close"
        if latest is None or observed > latest[0]:
            latest = observed, available, probability, price_basis
    if latest is None or data.get("resolved_outcome") not in {"Yes", "No"} or not data.get("event_ticker"):
        return None
    observed, available, probability, price_basis = latest
    return {"domain": "prediction", "source": SOURCE, "kind": "training_example", "key": ticker,
            "observed_at": observed.isoformat(), "data": {
                "market_source": "kalshi", "market_key": ticker, "event_key": data["event_ticker"],
                "series_key": data.get("series_ticker"), "outcome": "Yes", "category": data.get("category"),
                "title": data.get("title"), "url": data.get("url"), "resolved_at": resolved_at.isoformat(),
                "cutoff_at": cutoff.isoformat(), "available_at": available.isoformat(),
                "resolved_yes": data["resolved_outcome"] == "Yes", "probability": probability,
                "trade_close_at": data.get("trade_close_at"), "occurrence_at": data.get("occurrence_at"),
                "provenance": "venue_historical_candles", "price_basis": price_basis,
            }}


def collect_training_history(limit: int, lookback_days: int):
    cohorts = defaultdict(list)
    for key, data, resolved_at in training_candidates(limit, lookback_days):
        cohorts[(resolved_at - LEAD).astimezone(timezone.utc).date()].append((key, data, resolved_at))
    for candidates in cohorts.values():
        for start in range(0, len(candidates), 45):
            batch = candidates[start:start + 45]
            cutoffs = [row[2] - LEAD for row in batch]
            window = {"start_ts": int((min(cutoffs) - MAX_AGE).timestamp()),
                      "end_ts": int(max(cutoffs).timestamp()), "period_interval": 60}
            try:
                reply = _json(f"{KALSHI}/markets/candlesticks", {
                    **window, "market_tickers": ",".join(row[0] for row in batch),
                })
                by_ticker = {row["market_ticker"]: row["candlesticks"] for row in reply["markets"]}
            except SourceError as exc:
                if not any(f"HTTP {code}" in str(exc) for code in (400, 404, 422)):
                    raise
                by_ticker = {}
            for key, data, resolved in batch:
                candles = by_ticker.get(key)
                if candles is None:
                    try:
                        archived = _json(f"{KALSHI}/historical/markets/{key}/candlesticks", window)
                        candles = archived["candlesticks"]
                    except SourceError as exc:
                        if any(f"HTTP {code}" in str(exc) for code in (400, 404, 422)):
                            continue
                        raise
                row = example(key, data, resolved, candles)
                if row:
                    yield row
