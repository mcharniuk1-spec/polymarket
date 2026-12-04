"""Deterministic analytics for observed research data and public source metadata."""

from __future__ import annotations

import math
import re
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from itertools import combinations
from typing import Iterable


MIN_ALIGNED_DAYS = 30
DISPLAY_ASSETS = 180
DISPLAY_MARKETS = 150
POINTS_PER_CHART = 120
MAX_QUOTE_AGE = timedelta(hours=48)
EVALUATION_HORIZON = timedelta(days=1)
EVALUATION_QUOTE_WINDOW = timedelta(hours=6)
MIN_SCORED_CONTRACTS = 30
LOG_LOSS_EPSILON = 1e-6
TERMINAL_MARKET_STATES = {"cancelled", "canceled", "closed", "determined", "expired", "finalized", "resolved", "settled"}
RATE_UNITS = {"percent", "%", "percentage points", "percent of gdp"}
DAILY_FREQUENCIES = {"d", "1d", "daily"}
TOPIC_PATTERNS = {
    "Monetary policy": r"interest rates?|rate cuts?|rate hikes?|monetary policy|federal funds rate|treasury yields?|federal reserve|fomc|european central bank|bank of japan|bank of england|política monetaria|politique monétaire|geldpolitik",
    "Inflation": r"inflation|consumer prices?|producer prices?|inflación|inflação|inflationsrate",
    "Trade policy": r"tariffs?|trade policy|trade war|import duties|aranceles|droits de douane|einfuhrzölle",
    "Crude oil": r"crude oil|brent crude|wti|oil prices?|opec|petróleo crudo|pétrole brut",
    "Natural gas": r"natural gas|gas natural|gaz naturel|henry hub|liquefied natural gas",
    "Labor market": r"unemployment|nonfarm payrolls?|jobless claims|desempleo|chômage|arbeitslosigkeit",
    "Growth": r"gross domestic product|gdp growth|economic recession",
}
TOPIC_REGEX = {name: re.compile(r"\b(?:" + pattern + r")\b", re.I) for name, pattern in TOPIC_PATTERNS.items()}


def _timestamp(value: object) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, OverflowError):
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (tuple, list)):
        return [item.strip() for item in value if isinstance(item, str) and item.strip()]
    return []


def _daily_points(points: list[tuple[datetime, float]]) -> dict[date, float]:
    return {observed.date(): value for observed, value in sorted(points)}


def _changes(points: dict[date, float], *, probability: bool = False, rate: bool = False) -> dict[date, float]:
    changes = {}
    ordered = list(points.items())
    for (prior_day, prior), (day, value) in zip(ordered, ordered[1:]):
        if (day - prior_day).days <= (1 if probability else 4):
            if probability:
                changes[day] = (value - prior) * 100
            elif rate:
                changes[day] = value - prior
            elif prior > 0 and value > 0:
                changes[day] = (value / prior - 1) * 100
    return changes


def _chart_points(points: list) -> list:
    if len(points) <= POINTS_PER_CHART:
        return points
    recent_count = POINTS_PER_CHART // 2
    earlier, recent = points[:-recent_count], points[-recent_count:]
    return [earlier[i * (len(earlier) - 1) // (recent_count - 1)] for i in range(recent_count)] + recent


def _history(points: dict[date, float]) -> list[dict]:
    return [{"date": day.isoformat(), "value": value} for day, value in _chart_points(list(points.items()))]


def _market_history(points: list[tuple[datetime, float]]) -> list[dict]:
    observed = dict(sorted(points))
    return [{"date": instant.isoformat(), "value": value} for instant, value in _chart_points(list(observed.items()))]


def _price_metrics(points: list[tuple[datetime, float]], is_daily: bool, is_rate: bool) -> tuple[dict, dict]:
    daily = _daily_points(points)
    latest_day = next(reversed(daily))
    latest = daily[latest_day]
    changes = _changes(daily, rate=is_rate) if is_daily else {}
    near_month = latest_day - timedelta(days=30)
    month_points = [value for day, value in daily.items() if near_month - timedelta(days=7) <= day <= near_month]
    recent_volatility = [change for day, change in changes.items() if day > near_month]
    last_year = list(daily.items())[-253:]
    year_points = last_year[0][1] if is_daily and len(last_year) == 253 else None
    trailing = list(daily.values())
    averages = {
        f"sma_{length}": statistics.mean(trailing[-length:]) if is_daily and len(trailing) >= length else None
        for length in (20, 50, 200)
    }
    regime = None
    if averages["sma_200"] is not None:
        short, medium, long = (averages[f"sma_{length}"] for length in (20, 50, 200))
        if latest > short > medium > long:
            regime = "uptrend"
        elif latest < short < medium < long:
            regime = "downtrend"
        else:
            regime = "mixed"
    month_prior = month_points[-1] if month_points and is_daily else None
    volatility = statistics.stdev(recent_volatility) * math.sqrt(252) if len(recent_volatility) >= 10 else None
    metrics = {
        **averages,
        "regime": regime,
        "latest": latest,
        "observed_at": latest_day.isoformat(),
        "history": _history(daily),
        "return_1d_pct": changes.get(latest_day) if not is_rate else None,
        "return_30d_pct": _percent(month_prior, latest) if month_prior is not None and not is_rate else None,
        "return_252d_pct": _percent(year_points, latest) if year_points is not None and not is_rate else None,
        "volatility_30d_pct": volatility if not is_rate else None,
        "change_1d_pp": changes.get(latest_day) if is_rate else None,
        "change_30d_pp": latest - month_prior if month_prior is not None and is_rate else None,
        "change_252d_pp": latest - year_points if year_points is not None and is_rate else None,
        "volatility_30d_pp": volatility if is_rate else None,
        "volatility_observations": len(recent_volatility),
        "observation_count": len(daily),
    }
    return metrics, changes


def _percent(prior: float, latest: float) -> float | None:
    return (latest / prior - 1) * 100 if prior > 0 and latest > 0 else None


def _groups(assets: list[dict], field: str, daily_session: str | None) -> list[dict]:
    grouped = defaultdict(list)
    for asset in assets:
        if asset[field] and asset["observed_at"] == daily_session and asset["return_1d_pct"] is not None:
            grouped[asset[field]].append(asset["return_1d_pct"])
    return sorted(({
        "name": name,
        "as_of": daily_session,
        "count": len(returns),
        "return_1d_pct": statistics.mean(returns),
        "advancers": sum(value > 0 for value in returns),
        "decliners": sum(value < 0 for value in returns),
    } for name, returns in grouped.items()), key=lambda group: (-group["return_1d_pct"], group["name"]))


def _regression(left: dict[date, float], right: dict[date, float], lag: int = 0) -> dict | None:
    delay = timedelta(days=lag)
    pairs = [(value, right[day + delay]) for day, value in left.items() if day + delay in right]
    if len(pairs) < MIN_ALIGNED_DAYS:
        return None
    x_values, y_values = zip(*pairs)
    if min(x_values) == max(x_values) or min(y_values) == max(y_values):
        return None
    return {
        "correlation": statistics.correlation(x_values, y_values),
        "slope": statistics.linear_regression(x_values, y_values).slope,
        "sample_size": len(pairs),
        "lag_days": lag,
        "method": "descriptive Pearson correlation and OLS slope on observed daily changes",
    }


def _disclosures(rows: list[tuple[datetime, dict]]) -> list[dict]:
    result = []
    for observed, row in sorted(rows, key=lambda pair: pair[0], reverse=True):
        data = row["data"]
        published = _timestamp(data.get("published_at") or observed)
        if published and (data.get("person") or data.get("company")):
            result.append({**data, "source": row["source"], "published_at": published.isoformat()})
    return result


def _entity_aliases(instruments: list[dict], disclosures: list[dict]) -> dict[str, set[str]]:
    candidates = defaultdict(set)
    for item in (*instruments, *disclosures):
        issuer = item.get("company") or item.get("name")
        symbol = item.get("symbol") or item.get("ticker")
        if isinstance(issuer, str) and issuer.strip():
            label = issuer.strip()
            aliases = [label, *_strings(item.get("aliases"))]
            for alias in aliases:
                multiword = sum(character.isalpha() for character in alias) >= 5 and len(alias.split()) >= 2
                registered = alias != label and sum(character.isalpha() for character in alias) >= 5
                if multiword or registered or re.fullmatch(r"[一-鿿]{3,30}", alias):
                    candidates[alias.casefold()].add(label)
            if isinstance(symbol, str) and re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]{0,11}", symbol):
                candidates["$" + symbol.casefold()].add(label)
        for name_field in ("person", "chief_executive", "chair"):
            person = item.get(name_field)
            if isinstance(person, str) and person.strip() and (len(person.split()) >= 2 or re.fullmatch(r"[一-鿿]{2,6}", person.strip())):
                candidates[person.strip().casefold()].add(person.strip())
    return {alias: set({name.casefold(): name for name in sorted(names)}.values()) for alias, names in candidates.items()}


def _entity_pattern(aliases: dict[str, set[str]]) -> re.Pattern | None:
    unique = sorted((alias for alias, names in aliases.items() if len(names) == 1), key=lambda alias: (-len(alias), alias))
    if not unique:
        return None
    return re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, unique)) + r")(?!\w)")


def _entities(text: str, explicit: object, aliases: dict[str, set[str]], pattern: re.Pattern | None) -> list[str]:
    matches = {next(iter(aliases[match.group()])) for match in pattern.finditer(text.casefold())} if pattern else set()
    return sorted(matches.union(_strings(explicit)), key=str.casefold)


def _topics(text: str) -> set[str]:
    return {name for name, pattern in TOPIC_REGEX.items() if pattern.search(text)}


def _news(rows: list[tuple[datetime, dict]], disclosures: list[dict], aliases: dict, pattern: re.Pattern | None) -> list[dict]:
    articles = {}
    linked_filings = defaultdict(list)
    for disclosure in disclosures:
        for field in ("person", "company"):
            name = disclosure.get(field)
            if isinstance(name, str) and name:
                linked_filings[name.casefold()].append(disclosure)
    for observed, row in sorted(rows, key=lambda pair: pair[0], reverse=True):
        data = row["data"]
        url, title = data.get("url"), data.get("title")
        published = _timestamp(data.get("published_at") or observed)
        if not isinstance(url, str) or not url or url in articles or not isinstance(title, str) or not title or not published:
            continue
        text = f"{title} {data.get('summary') or ''}"
        entities = _entities(text, data.get("entities"), aliases, pattern)
        filings = {}
        for name in entities:
            for item in linked_filings[name.casefold()]:
                disclosure_date = _timestamp(item["published_at"])
                if disclosure_date.date() < published.date():
                    identity = (item.get("url"), item.get("person"), item.get("symbol"), item["published_at"])
                    filings[identity] = item
        articles[url] = {
            **data,
            "source": row["source"],
            "published_at": published.isoformat(),
            "published_at_verified": bool(data.get("published_at") and data.get("time_basis") not in {"archive_event_date", "feed_update"}),
            "observed_at": observed.isoformat() if observed else None,
            "entities": entities,
            "topics": sorted(_topics(text)),
            "disclosures": sorted(filings.values(), key=lambda item: item["published_at"], reverse=True)[:4],
        }
        if len(articles) == 200:
            break
    return list(articles.values())


def _odds_outcome(value: object) -> str:
    return str(value or "yes").strip().casefold()


def build_insights(records: Iterable[dict], *, as_of: datetime | None = None) -> dict:
    """Summarize source observations without supplying missing prices or predictive claims."""
    instruments, market_rows = {}, {}
    instrument_matches = defaultdict(list)
    price_groups, odds = defaultdict(list), defaultdict(list)
    resolutions, evaluation_quotes = {}, defaultdict(list)
    article_rows, disclosure_rows = [], []
    for row in records:
        data = row.get("data")
        observed = _timestamp(row.get("observed_at"))
        if not observed or (as_of and observed > as_of) or not isinstance(data, dict):
            continue
        domain, kind = row.get("domain"), row.get("kind")
        source, key = row.get("source"), row.get("key")
        if not source or not key:
            continue
        if domain == "quantitative" and kind == "instrument":
            symbol = data.get("series_key") or data.get("symbol") or data.get("ticker") or key
            instruments[source, str(symbol)] = data
            for identifier in {str(symbol), str(key)}:
                instrument_matches[identifier].append(data)
        elif domain == "quantitative" and kind in {"series", "bar"}:
            value = _number(data.get("close", data.get("value")))
            if value is not None:
                series = data.get("series_key") or data.get("symbol") or data.get("ticker") or key
                price_groups[source, str(series)].append((observed, value, data, kind))
        elif domain == "quantitative" and kind == "disclosure":
            disclosure_rows.append((observed, row))
        elif domain == "news" and kind == "article":
            article_rows.append((observed, row))
        elif domain == "prediction" and kind == "market":
            current = market_rows.get((source, key))
            if current is None or observed > current[0]:
                market_rows[source, key] = observed, data
        elif domain == "prediction" and kind == "resolution":
            outcome = str(data.get("resolved_outcome") or "").casefold()
            resolved_at = _exact_timestamp(data.get("resolved_at"))
            venue_key = data.get("market_source") or source, key
            previous = resolutions.get(venue_key)
            if outcome in {"yes", "no"} and resolved_at and resolved_at <= observed and (not previous or observed > previous[0]):
                resolutions[venue_key] = observed, resolved_at, int(outcome == "yes")
        elif domain == "prediction" and kind == "odds":
            probability = _number(data.get("probability", data.get("value", data.get("price"))))
            if probability is not None and 0 <= probability <= 1:
                parent = data.get("market_key") or key
                market_source = data.get("market_source") or source
                odds[market_source, parent, _odds_outcome(data.get("outcome"))].append((observed, probability))
                outcome = str(data.get("outcome") or "").strip().casefold()
                first_seen = _exact_timestamp(row.get("first_seen_at") or data.get("available_at"))
                available = max(first_seen, _exact_timestamp(row.get("last_seen_at")) or first_seen) if first_seen else None
                if outcome in {"yes", "no"} and available and observed <= available:
                    yes_probability = probability if outcome == "yes" else 1 - probability
                    evaluation_quotes[market_source, parent].append((observed, available, outcome == "yes", yes_probability))

    assets, asset_changes = [], {}
    for (source, key), points in sorted(price_groups.items()):
        _, _, data, kind = max(points, key=lambda observation: observation[0])
        issuer = instruments.get((source, key)) or _matching_company(instrument_matches[key], data.get("currency"))
        metadata = {**issuer, **{name: value for name, value in data.items() if value is not None and value != ""}}
        if issuer.get("sector") and metadata.get("sector") in {None, "Equities"}:
            metadata["sector"] = issuer["sector"]
        asset_class = str(metadata.get("asset_class") or metadata.get("type") or "").lower()
        if not asset_class and kind == "bar":
            asset_class = "index" if source in {"benchmark-bars", "benchmarks", "equity-benchmarks", "market-benchmarks"} or key.startswith("^") else "equity"
        is_daily = kind == "bar" or str(metadata.get("frequency")).lower() in DAILY_FREQUENCIES
        is_rate = str(metadata.get("unit") or "").casefold() in RATE_UNITS
        adjusted_points = [(seen, _number(values.get("adjusted_close"))) for seen, _, values, _ in points]
        use_adjusted = asset_class in {"stock", "equity", "equities", "etf"} and all(value is not None for _, value in adjusted_points)
        trend_points = adjusted_points if use_adjusted else [(seen, value) for seen, value, _, _ in points]
        metrics, changes = _price_metrics(trend_points, is_daily, is_rate)
        latest_actual = max(points, key=lambda observation: observation[0])[1]
        metrics["latest"] = latest_actual
        asset_changes[source, key] = changes
        assets.append({
            "source": source,
            "key": key,
            "asset_class": asset_class or None,
            "price_basis": "adjusted close" if use_adjusted else "unadjusted close" if kind == "bar" else "observed level",
            "name": metadata.get("name") or key,
            "symbol": metadata.get("symbol") or metadata.get("ticker"),
            "region": metadata.get("region"),
            "sector": metadata.get("sector"),
            "url": metadata.get("url"),
            "unit": metadata.get("unit"),
            "frequency": metadata.get("frequency") or ("daily" if kind == "bar" else None),
            "change_unit": "percentage points" if is_rate else "percent",
            "is_equity": kind == "bar" and asset_class in {"stock", "equity", "equities"},
            **metrics,
        })
    equities = [asset for asset in assets if asset["is_equity"]]
    daily_session = max((asset["observed_at"] for asset in equities if asset["return_1d_pct"] is not None), default=None)
    sectors, regions = _groups(equities, "sector", daily_session), _groups(equities, "region", daily_session)
    eligible = [asset for asset in assets if len(asset_changes[asset["source"], asset["key"]]) >= MIN_ALIGNED_DAYS]
    eligible.sort(key=lambda asset: (-len(asset_changes[asset["source"], asset["key"]]), asset["key"], asset["source"]))
    correlations = []
    for left, right in combinations(eligible[:12], 2):
        metrics = _regression(asset_changes[left["source"], left["key"]], asset_changes[right["source"], right["key"]])
        if metrics:
            correlations.append({"left": left["name"], "right": right["name"], "left_source": left["source"], "right_source": right["source"], **metrics})
    correlations.sort(key=lambda pair: -abs(pair["correlation"]))
    disclosures = _disclosures(disclosure_rows)
    aliases = _entity_aliases(list(instruments.values()), disclosures)
    pattern = _entity_pattern(aliases)
    articles = _news(article_rows, disclosures, aliases, pattern)
    markets, relationships = _markets(market_rows, odds, eligible, asset_changes, articles, aliases, pattern, as_of)
    return {
        "quantitative": {
            "summary": _summary(assets, equities, sectors, daily_session, correlations),
            "daily_session": daily_session,
            "assets": _diverse_assets(assets),
            "asset_count": len(assets),
            "sectors": sectors,
            "regions": regions,
            "correlations": correlations[:20],
            "disclosures": disclosures[:100],
        },
        "news": {"articles": articles, "people": _people(instruments.values(), disclosures)},
        "prediction": {
            "markets": _sample_markets(markets),
            "market_count": len(markets),
            "fragmentation": _market_fragmentation(markets),
            "relationships": relationships[:100],
            "baseline_evaluation": _evaluate_baseline(resolutions, evaluation_quotes),
        },
    }


def _markets(
    market_rows: dict, odds: dict, eligible: list[dict], asset_changes: dict,
    articles: list[dict], aliases: dict, pattern: re.Pattern | None, as_of: datetime | None,
) -> tuple[list[dict], list[dict]]:
    markets, relationships = [], []
    ordered = sorted(market_rows.items(), key=lambda item: (-item[1][0].timestamp(), *item[0]))
    for (source, key), (seen, data) in ordered:
        title = data.get("title") or data.get("question") or key
        outcomes = [offer for offer in data.get("outcomes") or [] if isinstance(offer, dict) and offer.get("outcome")]
        first_offer = next((offer for offer in outcomes if _number(offer.get("probability")) is not None), None)
        first_offer = first_offer or (outcomes[0] if outcomes else {})
        outcome = data.get("outcome") or first_offer.get("outcome") or "Yes"
        history = list(odds.get((source, key, _odds_outcome(outcome)), []))
        quote = _number(data.get("probability", data.get("latest_probability")))
        if quote is None and _odds_outcome(outcome) == _odds_outcome(first_offer.get("outcome")):
            quote = _number(first_offer.get("probability"))
        if quote is not None and 0 <= quote <= 1:
            history.append((seen, quote))
        latest_at, latest = max(history, default=(seen, None), key=lambda point: point[0])
        quote_status = _quote_status(data, seen, latest_at if latest is not None else None, as_of)
        current = quote_status == "current"
        daily = _daily_points(history)
        changes = _changes(daily, probability=True)
        entities = _entities(title, data.get("entities"), aliases, pattern)
        topics = _topics(title)
        related_news = _related_news(articles, latest_at, entities, topics)
        linked_assets = _related_assets(eligible, data, entities, topics)
        related_changes = []
        for asset in linked_assets:
            slope_unit = "probability points per 1 percentage point of asset change" if asset["change_unit"] == "percentage points" else "probability points per 1% asset change"
            for lag in (0, 2, 5):
                fit = _regression(asset_changes[asset["source"], asset["key"]], changes, lag)
                if fit:
                    related_changes.append({
                        "market_key": key,
                        "market_source": source,
                        "market_title": title,
                        "asset_key": asset["key"],
                        "asset_source": asset["source"],
                        "asset": asset["name"],
                        "slope_unit": slope_unit,
                        "timing": "same UTC date" if lag == 0 else "asset change dated before the probability-change window",
                        **fit,
                    })
        relationships.extend(related_changes)
        market = {
            **data,
            "key": key,
            "source": source,
            "title": title,
            "outcome": outcome,
            "latest_probability": latest if current else None,
            "last_observed_probability": latest,
            "observed_at": latest_at.isoformat(),
            "quote_status": quote_status,
            "change_1d_pp": changes.get(latest_at.date()) if current else None,
            "probability_model": "observed market quote",
            "history": _market_history(history),
            "entities": entities,
            "topics": sorted(topics),
            "news": related_news,
            "relationships": related_changes,
        }
        market.pop("asset_id", None)
        if quote_status not in {"current", "unquoted"}:
            for field in ("probability", "best_bid", "best_ask"):
                market.pop(field, None)
        asset_id = _stream_asset(source, data, outcomes, outcome) if quote_status in {"current", "unquoted"} else None
        if asset_id:
            market["asset_id"] = asset_id
        markets.append(market)
    return markets, relationships


def _quote_status(data: dict, market_seen: datetime, quote_seen: datetime | None, as_of: datetime | None) -> str:
    status = str(data.get("status") or "").casefold()
    if status in TERMINAL_MARKET_STATES or data.get("closed") or data.get("resolved"):
        return "closed"
    if status in {"inactive", "suspended"} or data.get("active") is False:
        return "inactive"
    if as_of:
        deadline = data.get("predicted_close") or data.get("close_time") or data.get("end_date")
        close = _timestamp(deadline)
        if close and isinstance(deadline, str) and len(deadline) == 10:
            close += timedelta(days=1)
        if close and close <= as_of:
            return "expired"
        cutoff = as_of - MAX_QUOTE_AGE
        if market_seen < cutoff or (quote_seen and quote_seen < cutoff):
            return "stale"
    return "current" if quote_seen else "unquoted"


def _stream_asset(source: str, data: dict, outcomes: list[dict], outcome: str) -> str | None:
    status = str(data.get("status") or "").casefold()
    if source != "polymarket" or status != "active" or data.get("closed") or data.get("resolved") or data.get("active") is False:
        return None
    for offer in outcomes:
        token_id = offer.get("token_id")
        if _odds_outcome(offer.get("outcome")) == _odds_outcome(outcome) and isinstance(token_id, str) and re.fullmatch(r"[1-9][0-9]{0,77}", token_id):
            return token_id
    return None


def _related_news(articles: list[dict], as_of: datetime, entities: list[str], topics: set[str]) -> list[dict]:
    candidates = []
    for article in articles:
        published = _timestamp(article["published_at"])
        if not as_of - timedelta(days=14) <= published <= as_of:
            continue
        shared_entities = sorted(set(entities).intersection(article["entities"]))
        shared_topics = sorted(topics.intersection(article["topics"]))
        if shared_entities or shared_topics:
            candidates.append({
                "title": article["title"],
                "url": article["url"],
                "published_at": article["published_at"],
                "published_at_verified": article.get("published_at_verified"),
                "observed_at": article.get("observed_at"),
                "available_at": article.get("available_at"),
                "availability_basis": article.get("availability_basis"),
                "time_basis": article.get("time_basis"),
                "time_precision": article.get("time_precision"),
                "source": article["source"],
                "entities": shared_entities,
                "topics": shared_topics,
                "relationship": "entity and topic co-occurrence" if shared_entities and shared_topics else "entity co-occurrence" if shared_entities else "topic co-occurrence",
            })
    candidates.sort(key=lambda item: (len(item["entities"]), len(item["topics"]), item["published_at"]), reverse=True)
    return candidates[:5]


def _related_assets(eligible: list[dict], data: dict, entities: list[str], topics: set[str]) -> list[dict]:
    explicit = set(_strings(data.get("related_series")))
    names = {entity.casefold() for entity in entities}
    related = []
    for asset in eligible:
        if asset["key"] in explicit or f"{asset['source']}:{asset['key']}" in explicit:
            related.append(asset)
        elif str(asset["name"]).casefold() in names or topics.intersection(_topics(asset["name"])):
            related.append(asset)
        if len(related) == 6:
            break
    return related


def _summary(
    assets: list[dict], equities: list[dict], sectors: list[dict], daily_session: str | None,
    correlations: list[dict],
) -> list[str]:
    if not assets:
        return ["No quantitative observations are available yet."]
    result = []
    daily = [asset for asset in equities if asset["observed_at"] == daily_session and asset["return_1d_pct"] is not None]
    if daily:
        advancing = sum(asset["return_1d_pct"] > 0 for asset in daily)
        declining = sum(asset["return_1d_pct"] < 0 for asset in daily)
        result.append(f"On {daily_session}, {advancing} of {len(daily)} observed equities advanced and {declining} declined from their preceding available session.")
    else:
        result.append("Daily equity breadth needs at least two observed sessions per equity.")
    if sectors:
        first = sectors[0]
        result.append(f"{first['name']} led tracked sectors with an equal-weight {first['return_1d_pct']:+.2f}% across {first['count']} observed equities.")
        if len(sectors) > 1:
            last = sectors[-1]
            result.append(f"Sector returns ranged from {last['return_1d_pct']:+.2f}% in {last['name']} to {first['return_1d_pct']:+.2f}% in {first['name']}.")
    longer = [asset for asset in equities if asset["return_252d_pct"] is not None]
    if longer:
        median = statistics.median(asset["return_252d_pct"] for asset in longer)
        result.append(f"The median 252-session move was {median:+.2f}% across {len(longer)} equities with enough observed sessions.")
    if correlations:
        strongest = correlations[0]
        result.append(f"The strongest measured price-change association among sampled series was {strongest['correlation']:+.2f} between {strongest['left']} and {strongest['right']} over {strongest['sample_size']} aligned dates.")
    return result


def _diverse_assets(assets: list[dict]) -> list[dict]:
    if len(assets) <= DISPLAY_ASSETS:
        return assets
    pools = defaultdict(list)
    for asset in sorted(assets, key=lambda item: (-item["observation_count"], item["key"], item["source"])):
        pools[asset["source"], asset["region"], asset["sector"]].append(asset)
    result = []
    for depth in range(max(map(len, pools.values()))):
        for pool in pools.values():
            if len(pool) > depth:
                result.append(pool[depth])
                if len(result) == DISPLAY_ASSETS:
                    return result
    return result


def _market_fragmentation(markets: list[dict]) -> dict:
    sources = Counter(market["source"] for market in markets)
    categories = Counter(market.get("category") or "unclassified" for market in markets)
    buckets = {"0–20%": 0, "20–40%": 0, "40–60%": 0, "60–80%": 0, "80–100%": 0}
    labels = tuple(buckets)
    for market in markets:
        probability = market["latest_probability"]
        if probability is not None:
            buckets[labels[min(int(probability * 5), 4)]] += 1
    return {
        "sources": [{"name": name, "count": count} for name, count in sorted(sources.items())],
        "categories": [{"name": name, "count": count} for name, count in sorted(categories.items())],
        "probability_buckets": [{"name": name, "count": count} for name, count in buckets.items()],
        "unquoted": len(markets) - sum(buckets.values()),
        "provider_hhi": sum((count / len(markets)) ** 2 for count in sources.values()) if markets else None,
    }


def _people(instruments: Iterable[dict], disclosures: list[dict]) -> list[dict]:
    records = {}
    for item in instruments:
        roles = [(item.get("chief_executive"), "Chief executive"), (item.get("chair"), "Chair")]
        for person, role in roles:
            if isinstance(person, str) and person.strip():
                key = person.strip().casefold()
                details = records.setdefault(key, {"person": person.strip(), "roles": set(), "companies": set(), "disclosure_count": 0, "latest_filed_at": None})
                details["roles"].add(role)
                details["companies"].update(_strings(item.get("name")))
    for filing in disclosures:
        person = filing.get("person")
        if not isinstance(person, str) or not person.strip():
            continue
        key = person.strip().casefold()
        details = records.setdefault(key, {"person": person.strip(), "roles": set(), "companies": set(), "disclosure_count": 0, "latest_filed_at": None})
        details["roles"].update(_strings(filing.get("role")))
        details["companies"].update(_strings(filing.get("company")))
        details["disclosure_count"] += 1
        details["latest_filed_at"] = max(details["latest_filed_at"] or "", filing["published_at"])
    ordered = sorted(records.values(), key=lambda item: (-item["disclosure_count"], item["person"].casefold()))
    return [{**person, "roles": sorted(person["roles"]), "companies": sorted(person["companies"])} for person in ordered[:100]]


def _matching_company(candidates: list[dict], currency: str | None) -> dict:
    if currency:
        candidates = [candidate for candidate in candidates if not candidate.get("currency") or candidate["currency"] == currency]
    if len(candidates) == 1:
        return candidates[0]
    if candidates and all(candidate.get("country") == "US" and candidate.get("currency") == "USD" for candidate in candidates):
        exchanges = {candidate["exchange"] for candidate in candidates if candidate.get("exchange")}
        known_ciks = {candidate["cik"] for candidate in candidates if candidate.get("cik")}
        if len(exchanges) <= 1 and len(known_ciks) <= 1:
            ranked = sorted(candidates, key=lambda candidate: bool(candidate.get("sector")))
            return {key: value for candidate in ranked for key, value in candidate.items() if value is not None and value != ""}
    return {}


def _sample_markets(markets: list[dict]) -> list[dict]:
    if len(markets) <= DISPLAY_MARKETS:
        return markets
    grouped = defaultdict(list)
    for market in markets:
        grouped[market["source"], market.get("category")].append(market)
    result = []
    for depth in range(max(map(len, grouped.values()))):
        for group in grouped.values():
            if len(group) > depth:
                result.append(group[depth])
                if len(result) == DISPLAY_MARKETS:
                    return result
    return result


def _exact_timestamp(value: object) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, OverflowError):
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else None


def _evaluate_baseline(resolutions: dict, quotes: dict) -> dict:
    scores = defaultdict(list)
    contracts = Counter()
    for key, (_, resolved_at, outcome) in resolutions.items():
        venue, _ = key
        contracts[venue] += 1
        cutoff = resolved_at - EVALUATION_HORIZON
        eligible = (
            record for record in quotes[key]
            if cutoff - EVALUATION_QUOTE_WINDOW <= record[0] <= record[1] <= cutoff
        )
        quote = max(eligible, default=None, key=lambda record: record[:3])
        if quote is not None:
            probability = quote[3]
            outcome_probability = probability if outcome else 1 - probability
            scores[venue].append(((probability - outcome) ** 2, -math.log(max(LOG_LOSS_EPSILON, min(1 - LOG_LOSS_EPSILON, outcome_probability)))))

    def metrics(available: list[tuple[float, float]], count: int) -> dict:
        scored = len(available)
        qualified = scored >= MIN_SCORED_CONTRACTS
        return {
            "status": "sample_threshold_met" if qualified else "insufficient_sample",
            "resolved_contracts": count,
            "scored_contracts": scored,
            "missing_eligible_quote": count - scored,
            "brier_score": statistics.mean(score[0] for score in available) if qualified else None,
            "log_loss": statistics.mean(score[1] for score in available) if qualified else None,
        }

    return {
        "method": "Observed same-contract venue probabilities at a 24-hour pre-settlement cutoff",
        "horizon_hours": 24,
        "quote_window_hours": 6,
        "minimum_scored_contracts": MIN_SCORED_CONTRACTS,
        "log_loss_clip": LOG_LOSS_EPSILON,
        **metrics([score for venue_scores in scores.values() for score in venue_scores], sum(contracts.values())),
        "by_venue": [{"source": venue, **metrics(scores[venue], count)} for venue, count in sorted(contracts.items())],
    }
