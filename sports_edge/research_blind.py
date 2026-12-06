"""Experimental price-blind binary forecasts and chronological comparisons."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import datetime, timedelta
from math import ceil
from statistics import mean
from urllib.parse import urlsplit

from .research_insights import _exact_timestamp
from .research_learning import (
    HORIZON, QUOTE_WINDOW, Example, _adequate, _article_index, _binary, _improves, _live_availability,
    _metrics, _news_features, _quote_identity, _summary, _training_examples,
)
from .research_scope import normalize_category_id


PRIOR_MODEL = "price_blind_category_beta_v1"
NEWS_MODEL = "price_blind_category_news_breadth_v1"
BASELINE = "uninformative_binary_50_50"
ALPHA = BETA = 5
NEWS_PRIOR_WEIGHT = 10
MIN_BUCKET_EVENTS = 5
MIN_NEWS_PUBLISHERS = 2
EXACT_RESOLUTION_SOURCES = {"kalshi-resolved", "kalshi-archived-history", "polymarket-archived-history"}
OPEN_STATES = {"active", "open", "trading", "initialized"}
CLOSED_STATES = {"closed", "settled", "resolved", "halted", "inactive", "finalized", "pending"}
VENUE_DOMAINS = {"polymarket.com", "kalshi.com"}
PRICE_HEADLINE = re.compile(r"\b(?:polymarket|kalshi|prediction markets?|betting (?:odds|markets?)|implied odds)\b", re.I)


def _timestamp(value):
    return _exact_timestamp(value) if value is not None else None


def _event(venue, data):
    explicit = data.get("cross_venue_event_key")
    venue_group = data.get("event_key") or data.get("event_ticker") or data.get("event_group")
    return str(explicit or (f"{venue}:{venue_group}" if venue_group else "")).casefold() or None


def _stable_row(row):
    data = row["data"]
    return tuple(str(value or "") for value in (
        row.get("source"), row.get("kind"), row.get("key"), row.get("observed_at"), data.get("available_at"),
        data.get("category"), data.get("title"), data.get("scheduled_close_at"), data.get("label_available_at"),
    ))


def _resolution_sample(row, as_of):
    """Use a named official outcome independently of any market price."""
    data = row["data"]
    venue, key = _quote_identity(row)
    category = normalize_category_id(data.get("category"))
    event = _event(venue, data)
    resolved = _timestamp(data.get("resolved_at"))
    official_open = _timestamp(data.get("trade_open_at") or data.get("open_at") or data.get("open_time"))
    scheduled_close = _timestamp(data.get("scheduled_close_at"))
    official_close = _timestamp(data.get("trade_close_at") or data.get("close_time"))
    occurrence = _timestamp(data.get("occurrence_at"))
    observed = _timestamp(row.get("observed_at"))
    explicit = _timestamp(data.get("label_available_at"))
    title = str(data.get("title") or "")
    outcome = _binary(data.get("resolved_yes", data.get("resolved_outcome")))
    if not all((venue, key, event, category, resolved, official_open, official_close, observed, title)) or outcome is None:
        return None
    if data.get("label_available_at") and explicit is None:
        return None
    known = max(resolved, observed, explicit or resolved, _live_availability(row) or resolved)
    cutoff = (scheduled_close or resolved) - HORIZON
    schedule_known = _timestamp(data.get("scheduled_close_available_at"))
    anchor = ("scheduled_close" if schedule_known and schedule_known <= cutoff else "retrospective_schedule_proxy") if scheduled_close else "realized_settlement"
    last_tradable = min(value for value in (official_close, occurrence, scheduled_close, resolved) if value is not None)
    if not official_open <= cutoff < last_tradable or known > as_of:
        return None
    return Example(venue, key, event, category, title, cutoff, known, .5, outcome, anchor, official_open)


def _sample_key(item):
    return item.venue, item.key, item.event, item.cutoff, item.outcome, item.category


def _cohort(records, as_of):
    raw = sorted((row for row in records if row.get("domain") == "prediction" and isinstance(row.get("data"), dict)
                  and row.get("kind") in {"training_example", "odds", "resolution"}), key=_stable_row)
    profiles = [row for row in raw if row["kind"] in {"training_example", "odds"}
                and (row["data"].get("label_available_at") is None or _timestamp(row["data"]["label_available_at"]))]
    resolutions = [row for row in raw if row["kind"] == "resolution" and row.get("source") in EXACT_RESOLUTION_SOURCES]
    masked = [{**row, "data": {**row["data"], "probability": .5}} for row in profiles]
    blind, rejected = _training_examples([*masked, *resolutions], as_of)
    baseline, _ = _training_examples([*profiles, *resolutions], as_of)
    rejected["invalid_label_clock"] = sum(row["kind"] == "training_example" and row["data"].get("label_available_at") is not None
                                           and _timestamp(row["data"]["label_available_at"]) is None for row in raw)
    base_by_cutoff = {(item.venue, item.key, item.event, item.cutoff, item.outcome, normalize_category_id(item.category)):
                      item.probability for item in baseline}
    candidates = defaultdict(list)
    for item in blind:
        category = normalize_category_id(item.category)
        if category and item.title:
            candidates[(item.venue, item.key)].append(Example(item.venue, item.key, item.event, category, item.title,
                                                                 item.cutoff, item.known_outcome, .5, item.outcome, item.anchor, item.available))
    for row in resolutions:
        if item := _resolution_sample(row, as_of):
            candidates[(item.venue, item.key)].append(item)
    selected = []
    for copies in candidates.values():
        if len({(copy.outcome, copy.event, copy.category) for copy in copies}) != 1:
            rejected["conflicting_resolved_contracts"] += 1
            continue
        selected.append(max(copies, key=lambda copy: (copy.anchor == "scheduled_close", copy.available, copy.known_outcome,
                                                       copy.cutoff, copy.title)))
    return sorted(selected, key=lambda item: (item.cutoff, item.venue, item.key)), base_by_cutoff, dict(rejected)


def _prior(samples):
    grouped = defaultdict(list)
    for sample in samples:
        grouped[sample.event].append(sample.outcome)
    count = len(grouped)
    return ((sum(mean(outcomes) for outcomes in grouped.values()) + ALPHA) / (count + ALPHA + BETA), len(samples), count)


def _by_category(samples):
    grouped = defaultdict(list)
    for sample in samples:
        grouped[sample.category].append(sample)
    return grouped


def _domain(url):
    try:
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.username or parts.password or not parts.hostname:
            return None
        labels = parts.hostname.casefold().rstrip(".").split(".")
    except (ValueError, AttributeError):
        return None
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in {"ac", "co", "com", "edu", "go", "gov", "net", "org"}:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:]) if len(labels) >= 2 else None


def _independent_news(index, title, cutoff):
    _, links = _news_features(index, title, cutoff)
    sources, domains, titles, output = set(), set(), set(), []
    for article in links:
        domain = _domain(article.get("url"))
        title = str(article.get("title") or "")
        if domain in VENUE_DOMAINS or PRICE_HEADLINE.search(title):
            continue
        publisher = str(article.get("publisher") or domain).strip().casefold()
        title_key = " ".join(re.findall(r"\w+", title.casefold()))
        if not domain or not title_key or publisher in sources or domain in domains or title_key in titles:
            continue
        sources.add(publisher)
        domains.add(domain)
        titles.add(title_key)
        output.append(article)
    return output


def _news_bucket(articles):
    return min(len(articles), 3) if len(articles) >= MIN_NEWS_PUBLISHERS else None


def _fit_news(train, index):
    buckets = defaultdict(list)
    qualified = []
    for sample in train:
        bucket = _news_bucket(_independent_news(index, sample.title, sample.cutoff))
        if bucket:
            buckets[sample.category, bucket].append(sample)
            qualified.append(sample)
    return buckets, qualified


def _news_prior(prior, samples):
    grouped = defaultdict(list)
    for sample in samples:
        grouped[sample.event].append(sample.outcome)
    count = len(grouped)
    if count < MIN_BUCKET_EVENTS:
        return None
    weighted = NEWS_PRIOR_WEIGHT * prior + sum(mean(outcomes) for outcomes in grouped.values())
    return weighted / (NEWS_PRIOR_WEIGHT + count)


def _event_metrics(predictions):
    groups = defaultdict(list)
    for sample, probability in predictions:
        groups[sample.event].append((probability, sample.outcome))
    if not groups:
        return _metrics([])
    scores = [_metrics(items) for items in groups.values()]
    return {name: mean(score[name] for score in scores) for name in ("brier_score", "log_loss")}


def _scored(triples, *, event_weighted=False, compare_venue=False):
    def metric(predictions):
        if event_weighted:
            return _event_metrics(predictions)
        return _metrics([(p, sample.outcome) for sample, p in predictions])

    return {"scored_count": len(triples), "events": len({sample.event for sample, _, _ in triples}),
            "model": metric([(sample, p) for sample, p, _ in triples]),
            "uninformative": metric([(sample, .5) for sample, _, _ in triples]),
            **({"venue": metric([(sample, reference) for sample, _, reference in triples])} if compare_venue else {})}


def _scores(triples):
    pairs = [row for row in triples if row[2] is not None]
    raw = _scored(triples)
    common = _scored(pairs, compare_venue=True)
    weighted = _scored(triples, event_weighted=True)
    common_weighted = _scored(pairs, event_weighted=True, compare_venue=True)
    return {**raw, "venue_common": common, "event_weighted": {**weighted, "venue_common": common_weighted}}


def _event_split(samples):
    latest = {}
    for sample in samples:
        if sample.event not in latest or sample.cutoff > latest[sample.event]:
            latest[sample.event] = sample.cutoff
    target = ceil(len(latest) / 4)
    split = {"split_basis": "latest_cutoff_of_distinct_event_group", "cohort_events": len(latest),
             "holdout_event_target": target, "purged_by_event": 0, "purged_label_unavailable": 0}
    if not target:
        return [], [], None, split
    boundary = sorted(latest.values())[-target]
    held_out = {event for event, last in latest.items() if last >= boundary}
    training, test = [], []
    for sample in samples:
        if sample.cutoff >= boundary:
            test.append(sample)
        elif sample.event in held_out:
            split["purged_by_event"] += 1
        elif sample.known_outcome >= boundary:
            split["purged_label_unavailable"] += 1
        else:
            training.append(sample)
    return training, test, boundary, split


def _holdout(samples, venue_scores, news_index):
    train, test, boundary, split = _event_split(samples)
    priors = {category: _prior(items)[0] for category, items in _by_category(train).items()}
    triples = [(sample, priors.get(sample.category, .5), venue_scores.get(_sample_key(sample))) for sample in test]
    score = _scores(triples)
    adequate = bool(_adequate(train, training=True) and _adequate(test, training=False))
    anchor_counts = Counter(sample.anchor for sample in test)
    weighted = score["event_weighted"]
    report = {
        "status": "evaluated" if adequate else "exploratory_small_sample" if triples else "insufficient_sample",
        "prospective": False, "cutoff_at": boundary.isoformat() if boundary else None,
        "train_count": len(train), "train_events": _summary(train)["event_groups"], "holdout_count": len(test),
        "holdout_events": _summary(test)["event_groups"], "purged_count": split["purged_by_event"] + split["purged_label_unavailable"],
        "anchor_counts": dict(anchor_counts), "model_qualified_for_paper": False, **split,
        "primary_metric_basis": "equal_event_weight",
        "improves_uninformative": _improves(weighted["model"], weighted["uninformative"]) if adequate else None,
        "improves_venue_common": _improves(weighted["venue_common"]["model"], weighted["venue_common"]["venue"])
        if adequate and _adequate([sample for sample, _, reference in triples if reference is not None], training=False) else None,
        "by_venue": [{"market_source": venue, **_scores([row for row in triples if row[0].venue == venue])}
                     for venue in sorted({sample.venue for sample in test})], **score,
    }
    buckets, news_training = _fit_news(train, news_index)
    news_common, matched_test = [], []
    for sample, p, venue in triples:
        bucket = _news_bucket(_independent_news(news_index, sample.title, sample.cutoff))
        if bucket is None:
            continue
        matched_test.append(sample)
        if (news_p := _news_prior(p, buckets.get((sample.category, bucket), []))) is not None:
            news_common.append((sample, p, news_p, venue))
    common_samples = [sample for sample, _, _, _ in news_common]
    news_adequate = _adequate(news_training, training=True) and _adequate(common_samples, training=False)
    news_common = news_common if news_adequate else []
    without = _metrics([(p, sample.outcome) for sample, p, _, _ in news_common])
    with_news = _metrics([(p, sample.outcome) for sample, _, p, _ in news_common])
    prior_event = _event_metrics([(sample, p) for sample, p, _, _ in news_common])
    news_event = _event_metrics([(sample, p) for sample, _, p, _ in news_common])
    improvement = _improves(news_event, prior_event) if news_adequate else None
    venue_comparison = _scores([(sample, with_, venue) for sample, _, with_, venue in news_common])
    news_report = {"status": "holdout_improvement" if improvement else "no_holdout_improvement" if news_adequate else "insufficient_matched_labels",
                   "training_count": len(news_training), "matched_holdout_contracts": len(matched_test),
                   "supported_holdout_count": len(common_samples), "scored_count": len(news_common),
                   "training_events": _summary(news_training)["event_groups"], "holdout_events": _summary(common_samples)["event_groups"],
                   "anchor_counts": dict(Counter(sample.anchor for sample, *_ in news_common)),
                   "min_independent_publishers": MIN_NEWS_PUBLISHERS, "prior_only": without, "with_news": with_news,
                   "venue_common": venue_comparison["venue_common"],
                   "event_weighted": {"events": venue_comparison["event_weighted"]["events"], "prior_only": prior_event,
                                      "with_news": news_event, "venue_common": venue_comparison["event_weighted"]["venue_common"]},
                   "primary_metric_basis": "equal_event_weight", "improves_prior": improvement, "model_qualified_for_paper": False}
    return report, news_report, buckets


def _markets(markets, as_of):
    candidates = {}
    for row in markets:
        if not isinstance(row, dict):
            continue
        raw = row.get("kind") == "market"
        data = row.get("data") if raw else row
        if not isinstance(data, dict):
            continue
        source = str(data.get("market_source") or row.get("source") or "").strip().casefold()
        key = str(data.get("market_key") or row.get("key") or "").strip()
        category = normalize_category_id(data.get("category")) or ""
        status = str(data.get("market_status") or data.get("status") or "").casefold()
        clock = _timestamp(row.get("observed_at") if raw else data.get("quote_at") or data.get("observed_at"))
        close = _timestamp(data.get("close_at") or data.get("predicted_close") or data.get("trade_close_at"))
        if not source or not key or (raw and clock is None) or (clock is not None and clock > as_of):
            continue
        closed = bool(status in CLOSED_STATES or data.get("active") is False or data.get("closed") or data.get("resolved")
                      or (raw and status not in OPEN_STATES and data.get("active") is not True)
                      or (close is not None and close <= as_of))
        if not category and not closed:
            continue
        title = str(data.get("title") or data.get("market_title") or data.get("question") or key)
        event = _event(source, data) or ""
        mark = (clock or as_of, closed, category, title, event, close.isoformat() if close else "")
        identity = source, key
        if identity not in candidates or mark > candidates[identity][0]:
            candidates[identity] = mark, close
    return {identity: (mark[2], mark[3], mark[4], close) for identity, (mark, close) in candidates.items() if not mark[1]}


def blind_forecasts(rows: Iterable[dict], markets: Iterable[dict] | None = None, *, as_of: datetime) -> dict:
    """Forecast all checked open binary markets from dated information, with no price features."""
    now = _timestamp(as_of)
    if now is None:
        raise ValueError("An offset-aware as_of time is required")
    records = list(rows)
    current = _markets((row for row in records if row.get("domain") == "prediction" and row.get("kind") == "market")
                       if markets is None else markets, now)
    samples, venue_scores, rejected = _cohort(records, now)
    news = _article_index([row for row in records if row.get("domain") == "news" and isinstance(row.get("data"), dict)
                           and (row["data"].get("published_at_verified") is not False
                                or row["data"].get("availability_basis") == "archived_snapshot")], now)
    holdout, news_ablation, news_buckets = _holdout(samples, venue_scores, news)
    scheduled_news = news_ablation["improves_prior"] and set(news_ablation["anchor_counts"]) == {"scheduled_close"}
    prior_samples = [item for item in samples if item.known_outcome < now]
    by_category = _by_category(prior_samples)
    prior_by_identity = {(item.venue, item.key): item.event for item in prior_samples}
    forecasts = []
    for identity, (category, title, event, close) in sorted(current.items()):
        exclude = {event, prior_by_identity.get(identity)}
        known = [item for item in by_category[category] if item.event not in exclude]
        prior, count, event_count = _prior(known)
        evidence = _independent_news(news, title, now)
        prior_status = "category_prior" if event_count >= 20 else "sparse_category_prior" if event_count else "uninformative_prior"
        bucket = _news_bucket(evidence)
        matched_training = [item for item in news_buckets.get((category, bucket), []) if item.event not in exclude]
        news_fitted = _news_prior(prior, matched_training) if event_count and scheduled_news and close and HORIZON <= close - now <= HORIZON + QUOTE_WINDOW else None
        forecasts.append({"source": identity[0], "key": identity[1], "market_source": identity[0], "market_key": identity[1],
                          "market_title": title, "category": category, "outcome": "Yes",
                          "probability": news_fitted if news_fitted is not None else prior, "prior_probability": prior,
                          "model": NEWS_MODEL if news_fitted is not None else PRIOR_MODEL if event_count else BASELINE,
                          "status": "experimental_news_breadth" if news_fitted is not None else prior_status,
                          "forecast_at": now.isoformat(), "close_at": close.isoformat() if close else None,
                          "prior_sample_count": count, "prior_event_count": event_count,
                          "prior_by_venue": dict(sorted(Counter(item.venue for item in known).items())), "matched_source_count": len(evidence),
                          "evidence": evidence[:3], "news_training_count": len(matched_training) if news_fitted is not None else 0,
                          "evidence_status": "experimental_feature" if news_fitted is not None else "context_only" if evidence else "no_timed_match",
                          "paper_eligible": False, "uses_venue_price": False})
    return {"status": "ready" if forecasts else "no_open_contracts", "model": PRIOR_MODEL, "as_of": now.isoformat(),
            "method": "Equal-weight resolved event rates by category, shrunk toward a symmetric Beta(5,5) prior. Price enters only the common-cohort comparison.",
            "forecasts": forecasts, "forecast_count": len(forecasts), "holdout": holdout, "news_ablation": news_ablation,
            "training": {**_summary(samples), "excluded": rejected},
            "limits": ["Open-market probabilities are experimental and cannot qualify an entry.",
                       "The holdout is retrospective and its scores are not fresh forward results.",
                       "Headline breadth can modify experimental priors only after matched scheduled-close holdout improvement and within that decision window.",
                       "The latest quarter of distinct event groups defines the holdout, extended for boundary ties. Undeclared cross-venue duplicates can remain."]}
