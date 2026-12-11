"""Build the hourly Zeta research report and virtual portfolio from public observations."""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote as urlquote, urlsplit
from urllib.request import Request, urlopen

from . import research_sources as feeds
from . import research_store as store
from .research_country import COUNTRY_SOURCES, country_report
from .research_forecast_tracking import due_forecasts, track_forecasts
from .research_insights import _timestamp
from .research_learning import _article_index, _news_features, learning_payload
from .research_zeta_graph import build_zeta_graph
from .research_zeta_portfolio import evaluate_portfolio

SNAPSHOT_URL = "https://raw.githubusercontent.com/mcharniuk1-spec/polymarket/zeta-state/zeta.json"
PAPER_STATE_URL = "https://raw.githubusercontent.com/mcharniuk1-spec/polymarket/zeta-state/state.json"
REPLAY_URL = "https://raw.githubusercontent.com/mcharniuk1-spec/polymarket/paper-replay-state/paper-replay.json"
BRIEF_URL = "https://raw.githubusercontent.com/mcharniuk1-spec/polymarket/paper-replay-state/decision-brief.json"
LISTINGS_URL = "https://raw.githubusercontent.com/mcharniuk1-spec/polymarket/zeta-state/listings.json"
MAX_SNAPSHOT_BYTES = 2_500_000
VENUES = ("polymarket", "kalshi")
SCOPE = {"macroeconomics", "politics", "stocks_trade"}
NEWS_ALWAYS = ("news-reuters-index", "news-ap-index", "news-bbc", "news-fed")
MARKETS_PER_VENUE = 360
SOURCE_CLOCK_HOURS = 4
HISTORY_HOURS = 48
COUNTRY_INDICATORS = ("POLICY.RATE", "FR.INR.LEND", "FR.INR.RISK", "NY.GDP.MKTP.KD.ZG", "FP.CPI.TOTL.ZG",
                      "NV.IND.TOTL.KD.ZG", "SL.UEM.TOTL.ZS", "SI.POV.GINI", "GOV_WGI_PV_EST",
                      "BX.KLT.DINV.WD.GD.ZS")


def fetch_document(url: str) -> bytes | None:
    try:
        request = Request(url, headers={"Accept": "application/json", "User-Agent": "Polymarket Zeta research",
                                        "Cache-Control": "no-cache"})
        with urlopen(request, timeout=8) as response:
            payload = response.read(MAX_SNAPSHOT_BYTES + 1)
    except HTTPError as error:
        code = error.code
        error.close()
        if code == 404:
            return None
        raise RuntimeError(f"Zeta state HTTP {code}") from None
    except (TimeoutError, URLError):
        raise RuntimeError("Zeta state could not be fetched") from None
    if len(payload) > MAX_SNAPSHOT_BYTES:
        raise ValueError("Zeta state exceeds its size limit")
    return payload


def read_public_snapshot(*, listings: bool = False, replay: bool = False) -> dict:
    try:
        payload = fetch_document(REPLAY_URL if replay else LISTINGS_URL if listings else SNAPSHOT_URL)
        value = json.loads(payload) if payload else None
        if not isinstance(value, dict) or value.get("schema") != 1:
            return {"schema": 1, "status": "unavailable", "paper_only": True}
        if (listings and not isinstance(value.get("rows"), list)) or (not listings and value.get("paper_only") is not True):
            return {"schema": 1, "status": "unavailable", "paper_only": True}
        return value
    except (RuntimeError, ValueError):
        return {"schema": 1, "status": "unavailable", "paper_only": True}


def _collect_source(name: str) -> tuple[list[dict], dict]:
    venue = name in VENUES
    kind = "market" if venue else "article"
    cap = MARKETS_PER_VENUE if venue else 36
    records = []
    error = None
    try:
        incoming = feeds.collect(name, limit=cap * 4 if venue else cap, lookback_days=1 if venue else 3)
        for row in itertools.islice((row for row in incoming if row["kind"] == kind), cap):
            if not venue:
                row["first_seen_at"] = datetime.now(timezone.utc).isoformat()
            records.append(row)
    except (feeds.SourceError, OSError) as exc:
        status_code = re.search(r"HTTP [45]\d\d", str(exc))
        if status_code:
            error = status_code.group()
        else:
            error = "timeout" if "timed out" in str(exc).lower() else "source unavailable"
    status = "partial" if error and records else "error" if error else "ready" if records else "empty"
    return records, {"name": name, "status": status, "markets": len(records) if venue else 0,
                     "articles": len(records) if not venue else 0, "detail": error}


def _collect(now: datetime) -> tuple[list[dict], list[dict]]:
    feeds_list = sorted(name for name in feeds.available_sources() if name.startswith("news-") and name not in NEWS_ALWAYS)
    batch = 32
    rotation = int(now.timestamp()) // 3600 * batch % len(feeds_list) if feeds_list else 0
    rotating = (feeds_list + feeds_list)[rotation:rotation + min(batch, len(feeds_list))]
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(_collect_source, (*VENUES, *NEWS_ALWAYS, *rotating)))
    return [row for rows, _ in results for row in rows], [status for _, status in results]


def _foundation():
    from psycopg.rows import dict_row

    with store.connection(read_only=True) as conn:
        conn.execute("set transaction read only")
        kinds = {"market", "article", "bar", "odds", "resolution", "training_example"}
        rows = list(store.analysis_rows(conn, kinds_filter=kinds))
        result = conn.execute("""select jsonb_build_object(
            'as_of',generated_at,'prediction', payload->'prediction',
            'quantitative',payload->'quantitative','country',payload->'briefing'->'country',
            'company',payload->'briefing'->'company','factors',payload->'briefing'->'strategy'->'factors',
            'political_events',payload->'briefing'->'political_events',
            'history',payload->'briefing'->'history',
            'prospective',payload->'learning'->'prospective','coverage',payload->'coverage')
            from research_ops.dashboard where singleton""").fetchone()
        inventory = conn.execute("""
            with listings as (
                select source, key, observed_at, data, max(observed_at) over (partition by source) as newest
                from quant_research.observations where kind = 'instrument'
            )
            select source, count(distinct key),
                   count(distinct key) filter(where data->>'etf' = 'true' and observed_at = newest),
                   min(observed_at)::date, max(observed_at)::date,
                   count(distinct key) filter(where data->>'exchange' = 'XNAS' and observed_at = newest),
                   count(distinct key) filter(where data->>'exchange' = 'XNAS' and data->>'etf' = 'false' and observed_at = newest),
                   count(distinct key) filter(where observed_at = newest),
                   count(distinct key) filter(where coalesce(data->>'listing_date', data->>'ipo_date') is not null)
            from listings group by source order by source
        """).fetchall()
        people = conn.execute("""
            select source, key, observed_at, data
            from quant_research.observations where kind = 'disclosure' and source in ('us-house-filings','sec-form4')
            order by observed_at desc limit 2400
        """).fetchall()
        snapshot = result[0] if result else {}
        country_data = snapshot.get("country") or {}
        major = (country_data.get("major_economies") or {}).get("rows", [])
        focus = tuple(dict.fromkeys(["UKR", "EMU", *(row["code"] for row in major[:30])]))
        with conn.cursor(row_factory=dict_row) as cursor:
            history = cursor.execute("""
                select source, kind, key, observed_at, data
                from quant_research.observations where source = any(%s) and kind = 'series' and key = any(%s)
            """, (list(COUNTRY_SOURCES), [f"{code}:{indicator}" for code in focus for indicator in COUNTRY_INDICATORS]))
            country_rows = [{**row, "domain": "quantitative", "observed_at": row["observed_at"].isoformat()} for row in history]
        price_coverage = conn.execute("""
            select source, count(distinct coalesce(data->>'symbol', key)), count(*),
                   min(observed_at)::date,max(observed_at)::date,
                   count(distinct coalesce(data->>'symbol', key)) filter(where data->>'asset_class' = 'equity')
            from quant_research.observations where kind = 'bar' group by source order by source
        """).fetchall()
    if country_rows:
        snapshot["comparison_profiles"] = country_report(country_rows, datetime.now(timezone.utc), focus_codes=focus)["countries"]
    snapshot["price_coverage"] = [{"source": source, "securities": symbols, "observations": count,
                                   "first": first.isoformat(), "last": last.isoformat(), "equities_classified": equities, "location": "PostgreSQL"}
                                  for source, symbols, count, first, last, equities in price_coverage]
    return rows, snapshot, inventory, people


def _market_identity(row):
    return row["source"], str(row["key"])


def _records(fresh, retained, now):
    current = {}
    available = {"active", "open", "trading", "initialized"}
    for row in itertools.chain(fresh, retained):
        data = row.get("data") or {}
        if row.get("kind") != "market" or row["source"] not in VENUES or data.get("category") not in SCOPE:
            continue
        stamp = _timestamp(row["observed_at"])
        close = _timestamp(data.get("predicted_close"))
        if (not stamp or not now - timedelta(hours=SOURCE_CLOCK_HOURS) <= stamp <= now or close and close <= now
                or str(data.get("status", "")).lower() not in available or not data.get("title")):
            continue
        key = _market_identity(row)
        current.setdefault(key, row)
    return list(current.values())


def _asset_relations(snapshot):
    records = {}
    for link in (snapshot.get("prediction") or {}).get("relationships", ()):
        key = str(link.get("market_key") or "")
        venue = link.get("market_source")
        if key and venue:
            records.setdefault((venue, key), []).append({
                "type": "market_history", "label": link.get("asset") or link.get("asset_key"),
                "correlation": link.get("correlation"), "slope": link.get("slope"), "unit": link.get("slope_unit"),
                "lag_days": link.get("lag_days"), "n": link.get("sample_size"), "status": "exploratory",
                "model_weight": 0,
            })
    return records


def _evidence(raw):
    return [{key: item[key] for key in ("title", "url", "publisher", "published_at", "available_at", "region",
                                      "country", "source", "confidence", "availability_basis") if key in item}
            for item in (raw or ())[:3] if item.get("url") and item.get("title")]


def _candidates(markets, learning, snapshot, previous, now, news_index):
    forecasts = {(row["market_source"], row["market_key"]): row for row in learning["prediction"]["forecasts"]}
    relations = _asset_relations(snapshot)
    history = {(row.get("source"), str(row.get("key"))): row for row in previous.get("quotes", ())}
    output, evidence_markets = [], []
    for row in markets:
        venue, key = _market_identity(row)
        data = row["data"]
        title, url = data["title"], data.get("url")
        event = data.get("event_ticker") or data.get("event_key") or urlsplit(url or "").path or key
        yes_bid, yes_ask = data.get("best_bid"), data.get("best_ask")
        direct_no = {"no_bid": data.get("no_bid"), "no_ask": data.get("no_ask")}
        if data.get("complement_verified") is True and type(yes_bid) in {int,float} and type(yes_ask) in {int,float}:
            direct_no = {"no_bid": round(1 - yes_ask, 6), "no_ask": round(1 - yes_bid, 6)}
        active = str(data.get("status")).lower() in {"active", "open", "trading"}
        if venue == "polymarket":
            active = active and data.get("accepting_orders") is True
        binary = venue == "kalshi" or {str(value.get("outcome")).lower() for value in data.get("outcomes", ())} == {"yes", "no"}
        view = forecasts.get((venue, key), {})
        model_news = _evidence(view.get("evidence"))
        _, contextual = _news_features(news_index, title, now)
        news = _evidence(contextual)
        sources = [item["url"] for item in model_news]
        independent = len({urlsplit(item["url"]).hostname for item in model_news if urlsplit(item["url"]).hostname})
        model = view.get("model", "venue_quote")
        adopted = view.get("status") == "model_probability"
        quote = view.get("venue_probability", data.get("probability"))
        factors = [{"type": "venue_quote", "label": "Venue probability", "value": quote, "unit": "probability",
                    "model_weight": None if adopted else 1, "status": "observed" if quote is not None else "unavailable",
                    "url": url},
                   {"type": "news", "label": "Timed related headlines", "value": len(news), "unit": "articles",
                    "model_weight": 0, "status": "context"},
                   {"type": "news_model", "label": "Timely evidence used by model", "value": len(model_news),
                    "unit": "articles", "model_weight": None if adopted and "news" in model else 0,
                    "status": "validated" if adopted and "news" in model else "context"}]
        factors.extend(relations.get((venue, key), ())[:2])
        prior = history.get((venue, key))
        if prior and type(quote) in {int,float} and type(prior.get("quote")) in {int,float}:
            old_clock, new_clock = _timestamp(prior.get("quote_at")), _timestamp(row["observed_at"])
            if old_clock and new_clock and timedelta(0) < new_clock-old_clock <= timedelta(hours=3):
                factors.append({"type": "prior_odds", "label": "Change since prior recorded quote",
                                "value": 100 * (quote - prior["quote"]), "unit": "percentage points",
                                "status": "observed", "model_weight": 0, "url": url})
        candidates = {"source": venue, "key": key, "title": title[:250], "url": url, "category": data["category"],
                      "event_key": str(event), "group_keys": [str(event)],
                      "quote_at": row["observed_at"], "close_at": data.get("predicted_close"),
                      "yes_bid": yes_bid, "yes_ask": yes_ask, **direct_no, "liquidity": data.get("liquidity"),
                      "active": active, "rules_verified": binary and bool(str(data.get("rules") or "").strip()),
                      "yes_ask_size": data.get("yes_ask_size"), "no_ask_size": data.get("no_ask_size"),
                      "volume_24h": data.get("volume_24h"), "quote": quote,
                      "review": {"status": "validated" if adopted else view.get("status", "insufficient_training"),
                                 "reviewed_at": now.isoformat(), "probability": view.get("probability", quote),
                                 "confidence": "holdout_qualified" if adopted else "venue_baseline",
                                 "evidence_ids": sources, "evidence": model_news, "independent_source_count": independent,
                                 "model": model, "candidate_model": view.get("candidate_model")},
                      "factors": factors, "news": news}
        output.append(candidates)
        evidence_markets.append({**candidates, "market_key": key, "market_source": venue, "news": news,
                                 "observed_at": row["observed_at"], "latest_probability": quote})
    return output, evidence_markets


def _resolutions(rows):
    for row in rows:
        data = row.get("data") or {}
        if row.get("kind") != "resolution" or row.get("source") not in {"kalshi-resolved", "kalshi-archived-history", "polymarket-archived-history"}:
            continue
        if data.get("resolved_outcome") not in {"Yes", "No"} or not data.get("resolved_at") or not data.get("url"):
            continue
        yield {"source": data.get("market_source") or "kalshi", "key": str(data.get("market_key") or row["key"]),
               "outcome": data["resolved_outcome"], "resolved_at": data["resolved_at"], "evidence_url": data["url"]}


def _active_resolutions(ledger, now):
    def lookup(row):
        venue, key = row.get("source"), row.get("key")
        if not isinstance(key, str):
            return None
        if venue == "kalshi" and re.fullmatch(r"[A-Z0-9._-]{1,140}", key):
            data = (feeds._json(f"{feeds.KALSHI}/markets/{urlquote(key, safe='')}").get("market") or {})
            if data.get("status") not in {"finalized", "settled"}:
                return None
            outcome = str(data.get("result") or "").lower()
            clock = _timestamp(data.get("settlement_ts"))
            url = f'https://kalshi.com/markets/{key.lower()}'
        elif venue == "polymarket" and key.isdecimal():
            data = feeds._json(f"{feeds.GAMMA}/markets/{key}")
            if data.get("closed") is not True or str(data.get("umaResolutionStatus")).lower() != "resolved":
                return None
            quotes = {label.lower(): price for label, _, price in feeds._gamma_outcomes(data)}
            outcome = next((name for name in ("yes", "no") if quotes.get(name) == 1
                            and quotes.get("no" if name == "yes" else "yes") == 0), "")
            clock = _timestamp(data.get("resolvedAt") or data.get("closedTime"))
            url = feeds._gamma_url(data)
        else:
            return None
        if outcome in {"yes", "no"} and clock and clock <= now and url:
            return {"source": venue, "key": key, "outcome": outcome.title(), "resolved_at": clock.isoformat(),
                    "evidence_url": url}
        return None

    def safe_lookup(row):
        try:
            return lookup(row)
        except (feeds.SourceError, AttributeError, KeyError, ValueError):
            return None

    pending = [row for row in ledger if row.get("status") == "open" and
               (clock := _timestamp(row.get("close_at") or row.get("opened_at"))) and clock <= now][:40]
    if not pending:
        return []
    with ThreadPoolExecutor(max_workers=8) as pool:
        return [resolved for resolved in pool.map(safe_lookup, pending) if resolved]


def _audit(inventory, people, fresh, retained, markets, snapshot, source_results, news_index):
    issuers = [{"source": source, "securities": latest, "indexed_securities": count, "etfs_identified": etfs,
                "nasdaq_securities": nasdaq, "nasdaq_non_etf": nasdaq_non_etf, "listing_date_coverage": dated,
                "first": first.isoformat(), "last": last.isoformat()}
               for source, count, etfs, first, last, nasdaq, nasdaq_non_etf, latest, dated in inventory]
    people_by_name = {}
    people_sources = set()
    for source, key, stamp, data in people:
        name = data.get("person") or data.get("filer") or data.get("name") or data.get("reporting_owner")
        if not isinstance(name, str) or not name.strip():
            continue
        normalized = " ".join(name.split())
        people_sources.add(source)
        people_by_name.setdefault(normalized.casefold(), {"name": normalized, "source": source, "as_of": stamp.isoformat(),
                                 "url": data.get("url"), "kind": data.get("form") or "disclosure_filing",
                                 "disclosure_kind": data.get("transaction_type"), "method": "public_disclosure",
                                 "role": data.get("role"), "company": data.get("issuer") or data.get("company"),
                                 "symbol": data.get("ticker") or data.get("symbol"),
                                 "transaction_at": data.get("transaction_date"), "amount": data.get("amount"),
                                 "size_basis": data.get("coverage")})
    articles = {}
    for article in (*fresh, *retained):
        if article["kind"] == "article":
            articles.setdefault(article["data"].get("url") or article["key"], article)
    country = snapshot.get("country") or {}
    archived = [row for row in (snapshot.get("history") or {}).get("sources", [])
                if row["kind"] == "bar" and row["location"] == "local archive" and row["domain"] == "quantitative"]
    price_coverage = [*snapshot.get("price_coverage", []),
                      *[{**row, "securities": row["entities"]} for row in archived]]
    return {"issuers": issuers, "price_coverage": price_coverage,
            "people_count": len(people_by_name), "people": list(people_by_name.values())[:180],
            "people_sources": sorted(people_sources), "countries": country.get("coverage") or {},
            "country_index": [{"code": item["code"], "name": item["name"], "indicator_count": item["indicator_count"]}
                              for item in country.get("country_index", [])],
            "trends": _trends(snapshot),
            "news": {"indexed": len(articles), "qualified_articles": len(news_index[1]),
                     "sources": len({row["source"] for row in articles.values()}),
                     "configured_sources": len(feeds._config()["feeds"]),
                     "feeds_attempted": sum(row["name"].startswith("news-") for row in source_results),
                     "current_sources": sum(row["name"].startswith("news-") and row["articles"] > 0 for row in source_results),
                     "live_articles": len({row["data"].get("url") or row["key"] for row in fresh if row["kind"] == "article"}),
                     "matched_markets": sum(bool(row["news"]) for row in markets),
                     "matched_articles": len({item["url"] for row in markets for item in row["news"]})}}


def _trends(snapshot):
    def line(title, unit, source, url, history, definition=None):
        return {"title": title, "unit": unit, "source": source, "url": url, "definition": definition,
                "values": [{"ts": point["date"], "value": point["value"]} for point in history[-72:]]}

    trends = []
    profiles = snapshot.get("comparison_profiles") or (snapshot.get("country") or {}).get("countries", [])
    for profile in profiles:
        for item in profile.get("indicators", []):
            if item["id"] not in COUNTRY_INDICATORS or len(item.get("history", [])) < 2:
                continue
            latest = item.get("latest") or {}
            trends.append({**line(f'{profile["name"]} · {item["label"]}', item["unit"], latest.get("source"),
                                  latest.get("url"), item["history"], item.get("definition")),
                           "country": profile["code"], "group": item["group"], "frequency": item["frequency"]})
    market_assets = (snapshot.get("quantitative") or {}).get("assets", [])
    key_benchmarks = {"DFF", "DGS2", "DGS10", "T10Y2Y", "VIXCLS", "SP500", "NASDAQCOM", "DCOILWTICO", "DCOILBRENTEU", "GOLDAMGBD228NLBM"}
    for asset in [row for row in market_assets if len(row.get("history", [])) >= 10 and
                  (row.get("asset_class") in {"index", "commodity", "rate", "yield"} or row.get("key") in key_benchmarks)][:18]:
        trends.append(line(asset["name"], asset.get("unit"), asset["source"], asset.get("url"), asset["history"],
                           f'Observed level on the reported date. Price basis is {asset.get("price_basis") or "as reported"}.'))
    return trends


def _merge_public_coverage(audit, external):
    filers = external.get("filers") or {}
    identities = {item["name"].casefold(): item for item in audit["people"]}
    # A provider name is a label, not a cross-provider identity key.
    official = [{
        "name": item["name"], "role": item.get("role"), "source": item.get("source") or "us-house-filings",
        "url": item.get("url"), "as_of": item.get("filed_at"), "kind": item.get("filing_type") or item.get("form"), "district": item.get("district"),
        "company": item.get("company"), "symbol": item.get("symbol"),
        "size_basis": "official filing metadata",
    } for item in filers.get("rows", []) if item.get("name")]
    for item in official:
        current = identities.get(item["name"].casefold())
        if not current or (item["as_of"] or "") > (current.get("as_of") or ""):
            identities[item["name"].casefold()] = item
    audit["people"] = sorted(identities.values(), key=lambda item: (item.get("as_of") or "", item["name"]), reverse=True)[:220]
    audit["people_count"] = max(len(identities), audit["people_count"], filers.get("observed_distinct_named_filers") or 0)
    audit["people_sources"] = sorted(set(audit["people_sources"]) | {item["source"] for item in official})
    audit["public_disclosures"] = {key: value for key, value in filers.items() if key != "rows"}
    audit["public_accounts"] = external.get("traders") or {"status": "unavailable", "count": 0, "rows": []}
    audit["news"]["discovery_index"] = external.get("news") or {"status": "unavailable", "count": 0, "rows": []}


def _validate_prior(payload):
    if not payload:
        return {"paper_only": True, "ledger": [], "slots": [], "quotes": []}
    state = json.loads(payload)
    if state.get("paper_only") is not True or not all(isinstance(state.get(key), list) for key in ("ledger", "slots", "quotes")):
        raise ValueError("The prior virtual portfolio state is invalid")
    return state



def _add_portfolio_report(snapshot: dict, state: dict) -> None:
    """Describe the recorded slot cadence and cost-basis equity without filling missing hours."""
    slots = state["slots"]
    latest = _timestamp(snapshot["slot_id"])
    if not slots or snapshot["slot_id"] != slots[0]["slot_id"] or latest is None:
        raise ValueError("The published snapshot and ledger are from different slots")
    observed = {_timestamp(slot["slot_id"]) for slot in slots}
    if None in observed or latest != max(observed) or len(observed) != len(slots):
        raise ValueError("The published slot history is invalid")
    begin = max(min(observed), latest - timedelta(hours=HISTORY_HOURS - 1))
    window_hours = int((latest - begin) / timedelta(hours=1)) + 1
    expected = [begin + timedelta(hours=offset) for offset in range(window_hours)]
    missing = [hour.isoformat() for hour in expected if hour not in observed]
    published = window_hours - len(missing)
    snapshot["cadence"] = {
        "window_hours": window_hours, "expected_slots": window_hours, "published_slots": published,
        "missing_slots": len(missing), "coverage_rate": published / window_hours,
        "from_slot": begin.isoformat(), "through_slot": latest.isoformat(), "missing_slot_ids": missing,
    }

    portfolio = snapshot["portfolio"]
    # For older slots, a verified empty lifetime ledger proves the balance stayed at its initial value.
    empty_book = not state["ledger"] and all(row.get("opened") == row.get("settled") == 0 for row in slots)
    history = []
    for row in reversed(slots):
        balance = row.get("portfolio_at_slot")
        if balance is None and empty_book:
            balance = {"cash": snapshot["policy"]["starting_bankroll"],
                       "marked_equity": snapshot["policy"]["starting_bankroll"]}
        if balance is not None:
            history.append({"as_of": row["as_of"], **balance})
    if not history or history[-1]["as_of"] != snapshot["as_of"]:
        history.append({"as_of": snapshot["as_of"], "cash": portfolio["cash"],
                        "marked_equity": portfolio["marked_equity"]})
    portfolio["history"] = history


def _refresh_portfolio_report(snapshot: dict, state: dict) -> None:
    """Reconcile the current paper ledger at the snapshot clock, without screening or settling contracts."""
    if snapshot.get("schema") != 1 or snapshot.get("paper_only") is not True:
        raise ValueError("Invalid published research snapshot")
    old_slots = snapshot.get("slots")
    if old_slots != state["slots"] or not old_slots or snapshot.get("as_of") != old_slots[0]["as_of"]:
        raise ValueError("The published snapshot and ledger are from different slots")
    result = evaluate_portfolio((), state["ledger"], as_of=snapshot["as_of"],
                                slot_id=snapshot["slot_id"], processed_slots=[snapshot["slot_id"]])
    for key in ("portfolio", "performance"):
        snapshot[key] = result[key]
    for decision in snapshot.get("decisions", []):
        if decision.get("independent_forecast"):
            _compact_public_decision(decision)
    _add_portfolio_report(snapshot, state)



def _compact_public_decision(decision: dict) -> None:
    """Keep the per-contract label and evidence while removing repeated snapshot fields."""
    review = decision["review"]
    for field in ("evidence", "evidence_ids", "reviewed_at", "probability"):
        review.pop(field, None)
    if review.get("candidate_model") is None:
        review.pop("candidate_model", None)
    if review["status"] != "validated":
        decision.pop("evidence", None)
    model = decision["independent_forecast"]
    if not model["uses_news"]:
        model.pop("prior_probability", None)
    decision["factors"] = [
        {key: value for key, value in factor.items() if key != "url" or value != decision["url"]}
        for factor in decision["factors"]
        if factor.get("type") != "news_model" or factor.get("value")
    ]
    for article in decision["news"]:
        article.pop("available_at", None)
        article.pop("availability_basis", None)


def run(previous: dict, *, now: datetime | None = None, fresh_input=None, database_input=None, public_input=None,
        resolution_input=None):
    explicit_clock = now is not None
    now = now or datetime.now(timezone.utc)
    slot_id = now.replace(minute=0, second=0, microsecond=0).isoformat()
    if any(row["slot_id"] == slot_id for row in previous["slots"]):
        raise ValueError("The current UTC slot has already been published")
    if public_input is None:
        from .research_zeta_public import collect_public_coverage
        public_input = collect_public_coverage
    with ThreadPoolExecutor(max_workers=4) as pool:
        current = pool.submit(fresh_input or _collect, now)
        foundation = pool.submit(database_input or _foundation)
        public = pool.submit(public_input, now)
        fresh, source_results = current.result()
        retained, snapshot, inventory, people = foundation.result()
        external = public.result()
        monitored = [*previous["ledger"], *due_forecasts(previous.get("forecast_history", []), now)]
        tracked = {}
        for record in monitored:
            tracked.setdefault(_market_identity(record), record)
        resolved = pool.submit(resolution_input or _active_resolutions, tracked.values(), now).result()
    if not explicit_clock:
        now = datetime.now(timezone.utc)
    markets = _records(fresh, retained, now)
    research_rows = [*markets, *(row for row in (*fresh, *retained) if row["kind"] != "market")]
    learning = learning_payload(research_rows, now, include_parameters=True)
    news_index = _article_index(research_rows, now)
    candidates, evidence_markets = _candidates(markets, learning, snapshot, previous, now, news_index)
    from .research_blind import blind_forecasts

    # The independent forecaster receives contract metadata without the currently quoted probability or book.
    identity_fields = ("source", "key", "title", "category", "event_key", "quote_at", "close_at")
    independent = blind_forecasts((row for row in research_rows if row["kind"] != "market"),
                                  [{key: row.get(key) for key in identity_fields} for row in candidates], as_of=now)
    by_independent = {(row["source"], row["key"]): row for row in independent["forecasts"]}
    official_resolutions = [*_resolutions(retained), *resolved]
    result = evaluate_portfolio(candidates, previous["ledger"], as_of=now, slot_id=slot_id,
                                resolutions=official_resolutions, processed_slots=[row["slot_id"] for row in previous["slots"]])
    by_market = {(row["source"], row["key"]): row for row in candidates}
    for decision in result["decisions"]:
        key = (decision.get("source"), str(decision.get("key")))
        related = by_market.get(key)
        if related:
            prediction = by_independent.get(key)
            if prediction is None:
                raise ValueError(f"No independent probability for a reviewed {key[0]} contract")
            uses_news = prediction.get("evidence_status") == "experimental_feature"
            decision.update(factors=related["factors"], news=related["news"], review=related["review"],
                            quote_at=related["quote_at"], volume_24h=related["volume_24h"], liquidity=related["liquidity"],
                            independent_forecast={"probability": prediction["probability"], "status": prediction["status"],
                                                  "model": prediction["model"], "forecast_at": prediction["forecast_at"],
                                                  "method": "Timed headline breadth" if uses_news else "Dated category prior",
                                                  "prior_probability": prediction["prior_probability"],
                                                  "trained_count": prediction["prior_sample_count"],
                                                  "evidence_count": len(prediction.get("evidence", [])),
                                                  "uses_news": uses_news},
                            venue_reference={"probability": related["quote"], "observed_at": related["quote_at"],
                                             "source": key[0], "method": "venue YES reference"})
    forecast_history, prospective = track_forecasts(previous.get("forecast_history", []), result["decisions"],
                                                    official_resolutions, now)
    forecast_coverage = {"reviewed": len(result["decisions"]),
                         "forecasted": sum(row["independent_forecast"]["probability"] is not None for row in result["decisions"]),
                         "with_market_quote": sum(row["venue_reference"]["probability"] is not None for row in result["decisions"]),
                         "with_timed_news": sum(bool(row["news"]) for row in result["decisions"]),
                         "with_quant_relationship": sum(any(factor["type"] == "market_history" for factor in row["factors"]) for row in result["decisions"]),
                         "prior_only": sum(not row["independent_forecast"].get("uses_news") for row in result["decisions"]),
                         "qualified_for_execution": sum(row["review"]["status"] == "validated" for row in result["decisions"])}
    audit = _audit(inventory, people, fresh, retained, evidence_markets, snapshot, source_results, news_index)
    _merge_public_coverage(audit, external)
    reasons = dict(Counter(decision.get("reason") or decision.get("status", "unknown") for decision in result["decisions"]))
    ready_venues = {source["name"] for source in source_results if source["markets"] and source["status"] == "ready"}
    slot = {"slot_id": slot_id, "as_of": now.isoformat(), "reviewed": len(candidates),
            "opened": len(result["new_positions"]), "settled": len(result["settlements"]),
            "eligible": result["coverage"].get("eligible_count", result["coverage"].get("eligible", 0)),
            "coverage_rate": len(result["new_positions"]) / len(candidates) if candidates else None,
            "status": "ready" if len(candidates) >= 200 and ready_venues == set(VENUES) and audit["news"]["live_articles"] >= 200 else "partial",
            "sources": source_results[:2],
            "portfolio_at_slot": {key: result["portfolio"][key] for key in ("cash", "marked_equity")},
            "articles": audit["news"]["indexed"], "current_articles": audit["news"]["live_articles"],
            "matched_articles": audit["news"]["matched_articles"]}
    slots = [slot, *previous["slots"][:HISTORY_HOURS - 1]]
    for field, title in (("current_articles", "Newly collected headlines per slot"),
                         ("matched_articles", "Distinct headlines linked to contracts per slot"),
                         ("reviewed", "Contracts examined per slot")):
        audit["trends"].append({"title": title, "unit": "count", "source": "Zeta",
                                "values": [{"ts": row["as_of"], "value": row[field]} for row in reversed(slots) if field in row]})
    graph_snapshot = {"prediction": {"markets": evidence_markets,
                      "relationships": (snapshot.get("prediction") or {}).get("relationships", [])}, "quantitative": snapshot.get("quantitative") or {},
                      "news": {"articles": [news for market in evidence_markets[:150] for news in market["news"]]},
                      "briefing": {"country": snapshot.get("country"), "company": snapshot.get("company"),
                                    "strategy": {"factors": snapshot.get("factors")}, "political_events": snapshot.get("political_events")}}
    disclosure_records = [
        {"kind": "disclosure", "source": source, "observed_at": stamp.isoformat(), "data": data}
        for source, _, stamp, data in people[:450]
    ]
    graph_snapshot["news"]["people"] = [{**item, "person": item["name"]} for item in audit["people"]]
    graph = build_zeta_graph(graph_snapshot, result["decisions"], records=disclosure_records, as_of=now)
    benchmarks = {
        "settlement": learning["prediction"]["validation"], "training": learning["prediction"]["training"],
        "calibration": learning["prediction"]["calibration"], "equity": learning["quantitative"]["validation"],
        "news": learning["prediction"]["news_addon"], "prospective": snapshot.get("prospective") or {},
        "factors": snapshot.get("factors") or {}, "parameters": learning["prediction"]["parameters"],
        "as_of": snapshot.get("as_of"), "method": "Validated probability or reference venue probability. Exploratory factors have zero decision weight.",
        "independent": {**{key: independent[key] for key in ("status", "model", "method", "training", "holdout", "news_ablation")},
                        "prospective": prospective},
    }
    ledger = result.get("ledger")
    if ledger is None:
        positions = {(row.get("position_id") or row["id"]): row for row in previous["ledger"]}
        for row in itertools.chain(result["new_positions"], result["settlements"]):
            identity = row.get("position_id") or row["id"]
            positions[identity] = {**positions.get(identity, {}), **row}
        ledger = list(positions.values())
    state = {"schema": 1, "paper_only": True, "ledger": ledger, "slots": slots, "forecast_history": forecast_history,
             "quotes": [{key: item[key] for key in ("source", "key", "quote", "quote_at")} for item in candidates]}
    public = {key: value for key, value in result.items() if key != "ledger"}
    for decision in result["decisions"]:
        _compact_public_decision(decision)
    public.update(schema=1, as_of=now.isoformat(), slot_id=slot_id, paper_only=True, status=slot["status"],
                  sources=source_results, slots=slots, runs=slots, graph=graph, audit=audit,
                  reasons=reasons, benchmarks=benchmarks, forecast_coverage=forecast_coverage, positions=sorted(ledger, key=lambda row: row["opened_at"], reverse=True)[:200])
    _add_portfolio_report(public, state)
    return public, state


def _write(path: Path, payload: dict, *, max_bytes: int = MAX_SNAPSHOT_BYTES):
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode() + b"\n"
    if len(raw) > max_bytes:
        raise ValueError("Zeta output exceeds the bounded publication size")
    path.write_bytes(raw)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--prior", type=Path)
    parser.add_argument("--listing-prior", type=Path)
    parser.add_argument("--report-only", type=Path, help="Reconcile a previously published snapshot without a new slot")
    parser.add_argument("--run-url", help="Link to the GitHub Actions run that published the slot")
    args = parser.parse_args()
    prior = args.prior.read_bytes() if args.prior and args.prior.is_file() else fetch_document(PAPER_STATE_URL)
    state = _validate_prior(prior)
    if args.report_only is not None:
        snapshot = json.loads(args.report_only.read_bytes())
        _refresh_portfolio_report(snapshot, state)
        listings = args.listing_prior.read_bytes()
        if not listings or len(listings) > MAX_SNAPSHOT_BYTES:
            raise ValueError("Invalid prior listing catalog")
        args.output.mkdir(parents=True, exist_ok=True)
        _write(args.output / "zeta.json", snapshot)
        (args.output / "state.json").write_bytes(prior)
        (args.output / "listings.json").write_bytes(listings)
        (args.output / "prior.sha256").write_text(hashlib.sha256(prior).hexdigest(), encoding="utf-8")
        print("Zeta: reporting metadata reconciled. The paper ledger is unchanged.")
        return 0
    now = datetime.now(timezone.utc)
    slot_id = now.replace(minute=0, second=0, microsecond=0).isoformat()
    if any(slot["slot_id"] == slot_id for slot in state["slots"]):
        print("Zeta: slot already published.")
        return 0
    from .research_zeta_listings import collect_listing_catalog

    listing_prior = args.listing_prior.read_bytes() if args.listing_prior and args.listing_prior.is_file() else None
    with ThreadPoolExecutor(max_workers=1) as pool:
        catalog = pool.submit(collect_listing_catalog, now, json.loads(listing_prior) if listing_prior else None)
        snapshot, updated = run(state)
        listings = catalog.result()
    snapshot["audit"]["catalog"] = {"as_of": listings["as_of"], "sources": listings["sources"],
                                      "count": len(listings["rows"]), "url": "/api/research?view=zeta-universe"}
    if args.run_url:
        if not re.fullmatch(r"https://github\.com/mcharniuk1-spec/polymarket/actions/runs/\d+", args.run_url):
            raise ValueError("Invalid producer URL")
        snapshot["slots"][0]["run_url"] = args.run_url
    args.output.mkdir(parents=True, exist_ok=True)
    _write(args.output / "zeta.json", snapshot)
    _write(args.output / "state.json", updated)
    _write(args.output / "listings.json", listings)
    (args.output / "prior.sha256").write_text(hashlib.sha256(prior).hexdigest() if prior else "empty", encoding="utf-8")
    print(json.dumps({key: snapshot["slots"][0][key] for key in ("slot_id", "reviewed", "eligible", "opened", "settled", "articles")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
