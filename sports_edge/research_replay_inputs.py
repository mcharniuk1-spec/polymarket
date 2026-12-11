"""Read saved collection rounds and their source clocks for the paper replay."""

from __future__ import annotations

import calendar
import json
import re
import subprocess
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from . import research_sources as feeds
from .research_insights import _timestamp
from .research_learning import _article_index, _news_features, _probability, _terms

REFERENCE = "refs/remotes/origin/zeta-state"
VENUES = {"kalshi", "polymarket"}
CATEGORIES = {"macroeconomics", "politics", "stocks_trade"}
GENERIC_NEWS_TERMS = {
    "white", "house", "press", "secretary", "president", "presidential", "trump", "united", "states",
    "administration", "office", "government", "senate", "congress", "market", "markets", "price", "prices",
    "stocks", "stock", "company", "companies", "index", "average", "report", "reports", "first", "next",
    "second", "third", "fourth", "quarter", "year", "monthly", "weekly", "daily", "week", "month", "today",
} | {word.lower() for word in (*calendar.month_name, *calendar.month_abbr, *calendar.day_name, *calendar.day_abbr)}


def snapshot_rounds(ref=REFERENCE, *, after=None):
    """Deduplicate report-only Git revisions, retaining the original receipt for each slot."""
    process = subprocess.run(["git", "rev-list", "--reverse", ref], check=True, capture_output=True, text=True)
    by_slot = {}
    for commit in process.stdout.splitlines():
        if not re.fullmatch(r"[a-f0-9]{40,64}", commit):
            raise ValueError("Invalid snapshot commit")
        raw = subprocess.check_output(["git", "show", f"{commit}:zeta.json"])
        snapshot = json.loads(raw)
        clock = _timestamp(snapshot.get("as_of"))
        key = snapshot.get("slot_id")
        if snapshot.get("paper_only") is not True or not key or clock is None or (after and clock <= after):
            continue
        by_slot.setdefault(key, (clock, commit, snapshot))
    return sorted(by_slot.values(), key=lambda row: row[0])


def _quotes(row, market):
    book = market.get("data") or {}
    direct = {field: _probability(book.get(remote)) for field, remote in (
        ("yes_ask", "best_ask"), ("yes_bid", "best_bid"), ("no_ask", "no_ask"), ("no_bid", "no_bid"),
    )}
    verify_complement = book.get("complement_verified") is True
    if row["source"] == "kalshi" or verify_complement:
        if direct["yes_bid"] is not None and direct["no_ask"] is None:
            direct["no_ask"] = 1 - direct["yes_bid"]
        if direct["yes_ask"] is not None and direct["no_bid"] is None:
            direct["no_bid"] = 1 - direct["yes_ask"]
    return direct


def _index_markets(rows):
    exact = {}
    for row in rows:
        key = (row["source"], str(row["key"]), _timestamp(row["observed_at"]))
        observed = key[2]
        available = _timestamp(row.get("first_seen_at"))
        revised = _timestamp(row.get("last_seen_at")) or available
        if observed and available and revised and observed <= available <= revised:
            exact[key] = (row, revised)
    return exact


def _archived_forecasts(rows, markets, after):
    grouped = defaultdict(dict)
    for row in rows:
        data = row["data"]
        at = _timestamp(data.get("captured_at") or data.get("forecast_at") or row["observed_at"])
        available = _timestamp(row.get("last_seen_at") or row.get("first_seen_at"))
        source, key = data.get("market_source"), str(data.get("market_key") or "")
        category = data.get("category")
        quote_at = _timestamp(data.get("observed_at") or data.get("quote_at"))
        close = _timestamp(data.get("close_at") or data.get("scheduled_close_at"))
        if source not in VENUES or category not in CATEGORIES or not key or not at or (after and at <= after):
            continue
        # The few seconds between capture and inserting this forecast are storage latency.
        # Price data itself must have been observed and available by capture.
        if not available or available < at or available > at + timedelta(minutes=2):
            continue
        matched, book_known = markets.get((source, key, quote_at), ({}, None))
        candidate = {"source": source, "key": key, "title": data.get("market_title") or data.get("title") or key,
                     "url": data.get("market_url") or data.get("url"),
                     "category": category, "event_key": data.get("event_key") or (matched.get("data") or {}).get("event_ticker") or key,
                     "quote_at": quote_at.isoformat() if quote_at else None, "quote": _probability(data.get("venue_probability")),
                     "close_at": close.isoformat() if close else None, "active": True, "factors": []}
        if book_known and book_known <= at:
            candidate.update(_quotes(candidate, matched))
        grouped[at][source, key] = candidate
    return [{"as_of": stamp.isoformat(), "kind": "stored forecast batch",
             "candidates": list(grouped[stamp].values())} for stamp in sorted(grouped)]


def _published(snapshot, clock, commit):
    candidates = []
    for row in snapshot.get("decisions", []):
        if row.get("source") not in VENUES or row.get("category") not in CATEGORIES:
            continue
        venue = row.get("venue_reference") or {}
        factor = next((f for f in row.get("factors", []) if f.get("type") == "venue_quote"), {})
        candidate = {key: row.get(key) for key in ("source", "key", "title", "url", "category", "event_key", "quote_at", "close_at")}
        candidate.update(archived_news=row.get("news", []), quote=_probability(venue.get("probability", factor.get("value"))),
                         active="market_open_not_verified" not in row.get("reason_codes", []),
                         factors=[f for f in row.get("factors", []) if f.get("type") == "market_history"])
        side = str(row.get("side") or "").lower()
        ask, spread = _probability(row.get("venue_quote")), _probability(row.get("spread"))
        if side in {"yes", "no"} and ask is not None:
            candidate[f"{side}_ask"] = ask
            if spread is not None and 0 <= spread <= ask:
                candidate[f"{side}_bid"] = round(ask - spread, 8)
        candidates.append(candidate)
    slot = (snapshot.get("slots") or [{}])[0]
    return {"as_of": clock.isoformat(), "kind": "published hourly scan", "commit": commit,
            "run_url": slot.get("run_url"), "candidates": candidates, "reviewed": len(candidates),
            "reported_news": slot.get("current_articles"), "matched_news": slot.get("matched_articles"),
            "source_health": slot.get("sources")}


def _retained(conn, include_market, *, outcomes_only=False):
    from psycopg.rows import dict_row

    with conn.cursor(row_factory=dict_row) as cursor:
        forecast = cursor.execute("""
            select kind,source,key,observed_at,first_seen_at,last_seen_at,data
            from prediction_research.observations where source='research-forecast' and kind='paper_forecast'
            order by observed_at,key
        """).fetchall() if include_market else []
        markets = cursor.execute("""
            select source,key,observed_at,first_seen_at,last_seen_at,data
            from prediction_research.observations where source in ('kalshi','polymarket') and kind='market'
            order by observed_at,key
        """).fetchall() if include_market else []
        resolutions = cursor.execute("""
            select source,key,first_seen_at,last_seen_at,data from prediction_research.observations
            where source in ('kalshi-resolved','kalshi-archived-history','polymarket-archived-history') and kind='resolution'
        """).fetchall()
        if outcomes_only:
            return [], [], resolutions, [], []
        quantitative = cursor.execute("""
            select source,key,observed_at,first_seen_at,last_seen_at,data
            from quant_research.observations
            where (source='fred' and kind='series' and data->>'frequency' = 'daily'
                   or source in ('benchmark-bars','equity-watchlist','twse-bars') and kind='bar'
                      and (source <> 'twse-bars' or key in ('XTAI:2330','XTAI:2317','XTAI:2454')))
            and observed_at >= now() - interval '140 days'
            order by observed_at
        """).fetchall()
        news = cursor.execute("""
            select source,key,kind,observed_at,first_seen_at,last_seen_at,data
            from news_research.observations where kind='article' and observed_at >= timestamp '2026-11-25'
            order by observed_at desc limit 20000
        """).fetchall()
    return forecast, markets, resolutions, [{**row, "domain": "news"} for row in news], quantitative


def _outcomes(records):
    outcomes = []
    for row in records:
        data = row["data"]
        source = data.get("market_source") or ("kalshi" if row["source"].startswith("kalshi") else "polymarket")
        key = str(data.get("market_key") or row["key"])
        publish = _timestamp(data.get("label_available_at"))
        resolved, seen = _timestamp(data.get("resolved_at")), _timestamp(row.get("last_seen_at") or row.get("first_seen_at"))
        outcome = str(data.get("resolved_outcome") or "").lower()
        url = data.get("url")
        if resolved and seen and url and outcome in {"yes", "no", "void", "scalar"}:
            known = max(resolved, seen, publish or resolved)
            outcomes.append({"source": source, "key": key, "outcome": "void" if outcome == "void" else outcome,
                             "resolved_at": resolved.isoformat(), "available_at": known.isoformat(),
                             "evidence_url": url})
    return outcomes


def read_history(conn, after=None, ref=REFERENCE, *, marks_only=False, archived=None):
    forecasts, market_rows, outcomes, news, quantitative = _retained(conn, include_market=after is None and not marks_only, outcomes_only=marks_only)
    if marks_only:
        return [], _outcomes(outcomes), [], []
    batches = _archived_forecasts(forecasts, _index_markets(market_rows), after)
    if archived is None:
        archived = [_published(snapshot, clock, commit) for clock, commit, snapshot in snapshot_rounds(ref, after=after)]
    batches.extend(batch for batch in archived if after is None or _timestamp(batch["as_of"]) > after)
    batches.sort(key=lambda slot: (slot["as_of"], slot["kind"]))
    return batches, _outcomes(outcomes), news, quantitative


def _quantitative_context(records, now):
    by_series = defaultdict(dict)
    for r in records:
        observed = _timestamp(r.get("observed_at"))
        known = _timestamp(r.get("last_seen_at") or r.get("first_seen_at"))
        value = r["data"].get("value")
        if observed and known and observed <= known <= now and isinstance(value, (int, float)):
            by_series[r["key"]][observed] = value
    signals = {}
    for series, observed in by_series.items():
        points = sorted(observed.items())
        if not points or now - points[-1][0] > timedelta(days=14):
            continue
        latest_at, latest = points[-1]
        factors = {}
        for label, days in (("quant_short", 3), ("quant_long", 20)):
            eligible = [value for stamp, value in points if timedelta(days=days) <= latest_at - stamp <= timedelta(days=days + 12)]
            if eligible and eligible[-1] != 0:
                factors[label] = latest / eligible[-1] - 1
        if factors:
            signals[series] = factors
    return signals


def _specific_news_overlap(title, overlap):
    overlap = set(overlap)
    if not (overlap - GENERIC_NEWS_TERMS):
        return False
    if re.search(r"\b(?:fomc|fed(?:eral reserve)?)\b", title, re.IGNORECASE):
        if not (overlap & {"fed", "fomc"} or {"federal", "reserve"} <= overlap):
            return False
    if re.search(r"\bpress secretary\b", title, re.IGNORECASE) and not {"press", "secretary"} <= overlap:
        return False
    appointment = re.match(r"^will (.{3,70}?) (?:be|become) (?:the )?next\b", title, re.IGNORECASE)
    if appointment:
        subject = re.findall(r"[^\W\d_]+", appointment.group(1).casefold())
        return bool(subject and (subject[-1] in overlap or _terms(subject[-1]) & overlap))
    return True


def contextualize(candidates, news, now, quote_history, quantitative=()):
    index = _article_index(news, now)
    matches = set()
    quant = _quantitative_context(quantitative, now)
    for row in candidates:
        identity = row["source"], row["key"]
        quote = _probability(row.get("quote"))
        stamp = _timestamp(row.get("quote_at"))
        prior = quote_history.get(f"{identity[0]}:{identity[1]}", [])
        features = {}
        if stamp and stamp <= now and quote is not None:
            moments = [(point, _timestamp(point[0])) for point in prior]
            for label, minimum, maximum in (
                ("odds_short", timedelta(minutes=20), timedelta(hours=4)),
                ("odds_long", timedelta(hours=5), timedelta(days=7)),
            ):
                old = [p for p, t in moments if t and minimum <= stamp - t <= maximum]
                if old:
                    features[label] = quote - old[-1][1]
            if not prior or _timestamp(prior[-1][0]) < stamp:
                quote_history[f"{identity[0]}:{identity[1]}"] = [*prior[-9:], [stamp.isoformat(), quote]]
        title = str(row.get("title") or "").casefold()
        patterns = ((r"fed(?:eral reserve)?|fomc", "DFF"), (r"s&p 500", "SP500"),
                    (r"wti|crude oil", "DCOILWTICO"), (r"nasdaq", "NASDAQCOM"),
                    (r"10.year treasury", "DGS10"), (r"2.year treasury", "DGS2"), (r"\bvix\b", "VIXCLS"),
                    (r"tsmc|taiwan semiconductor", "XTAI:2330"), (r"hon hai|foxconn", "XTAI:2317"),
                    (r"mediatek", "XTAI:2454"), (r"henry hub|natural gas", "DHHNGSP"),
                    (r"brent", "DCOILBRENTEU"), (r"russell 2000", "RU2000PR"))
        series = next((name for pattern, name in patterns if name in quant and re.search(pattern, title)), None)
        if series:
            features.update(quant[series])
            row["quant_series"] = series
        _, links = _news_features(index, title, now, relevance=lambda overlap: _specific_news_overlap(title, overlap))
        found = {item["url"]: item for item in links}
        for item in row.get("archived_news") or []:
            if not isinstance(item, dict):
                continue
            available = _timestamp(item.get("available_at"))
            if available and available <= now and item.get("title") and item.get("url"):
                overlap = set(item.get("matched_terms") or (_terms(title) & _terms(str(item["title"]))))
                if len(overlap) >= 2 and _specific_news_overlap(title, overlap):
                    found.setdefault(item["url"], {**item, "matched_terms": sorted(overlap)})
        links = list(found.values())[:5]
        row["news_links"] = links
        domains = {urlsplit(item["url"]).hostname for item in links if item.get("url")}
        domains.discard(None)
        if domains:
            features["news_count"] = len(domains)
            matches.update(item["url"] for item in links)
        row["features"] = features
        row["features_available_at"] = now.isoformat()
        row["news_count"] = len(domains)
    return {"available_news": len(index[1]), "matched_news": len(matches),
            "news_supported": sum(bool(r["news_count"]) for r in candidates),
            "quant_context": sum(bool(r.get("quant_series") or r.get("factors")) for r in candidates),
            "quant_features": sum(bool(r.get("quant_series")) for r in candidates)}


def _market_observation(position, data, seen, query):
    source, key = position["source"], str(position["key"])
    if source == "kalshi":
        end = _timestamp(data.get("settlement_ts"))
        outcome = str(data.get("result") or "").lower()
        status = data.get("status")
        yes_bid, yes_ask, no_bid, no_ask = (
            _probability(data.get(f"{field}_dollars")) for field in ("yes_bid", "yes_ask", "no_bid", "no_ask")
        )
        reference = (yes_bid + yes_ask) / 2 if yes_bid is not None and yes_ask is not None and 0 < yes_bid <= yes_ask < 1 else None
    else:
        status = "closed" if data.get("closed") else "active" if data.get("acceptingOrders") is True else "inactive"
        if status == "closed" and str(data.get("umaResolutionStatus")).lower() == "resolved":
            status = "finalized"
        prices = {str(name).casefold(): value for name, _, value in feeds._gamma_outcomes(data)}
        outcome = next((name for name, other in (("yes", "no"), ("no", "yes")) if prices.get(name) == 1 and prices.get(other) == 0), "")
        end = _timestamp(data.get("resolvedAt") or data.get("closedTime"))
        yes_bid, yes_ask = _probability(data.get("bestBid")), _probability(data.get("bestAsk"))
        no_bid = 1 - yes_ask if yes_ask is not None and data.get("enableOrderBook") and prices.keys() == {"yes", "no"} else None
        no_ask = 1 - yes_bid if yes_bid is not None and data.get("enableOrderBook") and prices.keys() == {"yes", "no"} else None
        reference = prices.get("yes")
    resolution = None
    if end and end <= seen and outcome in {"yes", "no", "void"} and status in {"finalized", "settled"}:
        resolution = {"source": source, "key": key, "outcome": outcome, "resolved_at": end.isoformat(),
                      "available_at": seen.isoformat(), "evidence_url": position.get("url") or f"{query}/{key}"}
    mark = None
    if str(status).lower() in {"active", "open", "trading"}:
        # The HTTP snapshot is observed on this run. Venue metadata modified time is not a quote clock.
        mark = {"source": source, "key": key, "quote_at": seen.isoformat(), "quote": reference,
                "yes_bid": yes_bid, "yes_ask": yes_ask, "no_bid": no_bid, "no_ask": no_ask}
    return resolution, mark


def read_market_batch(source, positions, seen):
    """Match every returned quote to the requested venue ID, with no cross-market fallback."""
    if source == "kalshi":
        base, id_field = feeds.KALSHI, "ticker"
        requested = {row["key"]: row for row in positions if re.fullmatch(r"[A-Z0-9._-]{1,140}", row["key"])}
        query = {"tickers": ",".join(requested)}
    else:
        base, id_field = feeds.GAMMA, "id"
        requested = {row["key"]: row for row in positions if row["key"].isdecimal()}
        query = {"id": list(requested), "limit": len(requested)}
    if not requested:
        return []
    endpoint = f"{base}/markets"
    try:
        response = feeds._json(endpoint, query)
        rows = response.get("markets", []) if source == "kalshi" else response
    except (feeds.SourceError, AttributeError):
        return []
    output = []
    for data in rows if isinstance(rows, list) else ():
        key = str(data.get(id_field)) if isinstance(data, dict) else ""
        if key in requested:
            old = requested.pop(key)
            output.append((old, *_market_observation(old, data, seen, endpoint)))
    return output
