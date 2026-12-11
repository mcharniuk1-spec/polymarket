"""Deterministic, event-purged research forecasts and matched baselines."""

from __future__ import annotations

import math
import re
import statistics
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable

from .research_insights import _exact_timestamp, _matching_company, _number, _timestamp


HORIZON = timedelta(hours=24)
QUOTE_WINDOW = timedelta(hours=6)
NEWS_WINDOW = timedelta(hours=72)
MIN_TRAIN = 60
MIN_HOLDOUT = 30
MIN_TRAIN_EVENTS = 20
MIN_HOLDOUT_EVENTS = 10
MIN_NEWS_MATCHES = 10
MIN_QUANT_TRAIN = 40
MIN_QUANT_HOLDOUT = 20
EPSILON = 1e-6
FEATURE_EPSILON = 0.005
MODEL_NAME = "venue_logit_calibration_v1"
NEWS_MODEL_NAME = "venue_logit_news_count_v2"
STOPWORDS = set((
    "about above across after against ahead all among and any are around before behind being below between business "
    "can could company days did does down during each end exact expected first for front from greater had has have how "
    "into last latest less like lower make market markets may month more most much new next near number off one only "
    "out over people per price prices rate report result said same says should some than that the their there these "
    "they this those through three time times two under until use was week were what when where which while who "
    "will with within world would year years yes announced announcement "
    "jan feb mar apr jun jul aug sep sept oct nov dec january february march april june july august september "
    "october november december monday tuesday wednesday thursday friday saturday sunday"
).split())
HEADLINE_ANCHORS = {"suez", "mandeb", "rcp"}
HEADLINE_ALIASES = {
    "realclearpolitics": "rcp", "mandab": "mandeb", "testimony": "testify", "testifies": "testify",
    "testifying": "testify", "posting": "posts", "posted": "posts", "post": "posts", "tariff": "tariffs",
}


@dataclass(frozen=True)
class Example:
    venue: str
    key: str
    event: str
    category: str
    title: str
    cutoff: datetime
    known_outcome: datetime
    probability: float
    outcome: int
    anchor: str
    available: datetime


def _probability(value: object) -> float | None:
    probability = _number(value)
    return probability if probability is not None and 0 <= probability <= 1 else None


def _binary(value: object) -> int | None:
    if isinstance(value, str):
        return {"yes": 1, "no": 0}.get(value.strip().casefold())
    if type(value) in {bool, int, float} and value in {0, 1}:
        return int(value)
    return None


def _live_availability(row: dict) -> datetime | None:
    first = _exact_timestamp(row.get("first_seen_at"))
    if first:
        return max(first, _exact_timestamp(row.get("last_seen_at")) or first)
    return _exact_timestamp(row["data"].get("available_at"))


def _quote_identity(row: dict) -> tuple[str, str]:
    return str(row["data"].get("market_source") or row["source"]), str(row["data"].get("market_key") or row["key"])


def _example(row: dict, as_of: datetime) -> Example | None:
    data = row["data"]
    venue, key = _quote_identity(row)
    event = data.get("event_key") or data.get("event_ticker") or data.get("event_group")
    observed = _exact_timestamp(row.get("observed_at"))
    available = _exact_timestamp(data.get("available_at"))
    cutoff = _exact_timestamp(data.get("cutoff_at"))
    resolved = _exact_timestamp(data.get("resolved_at"))
    known = _exact_timestamp(data.get("label_available_at")) or resolved
    probability = _probability(data.get("probability"))
    outcome = _binary(data.get("resolved_yes", data.get("resolved_outcome")))
    if not all((venue, key, event, observed, available, cutoff, resolved, known, data.get("provenance"))) or probability is None or outcome is None:
        return None
    if not cutoff - QUOTE_WINDOW <= observed <= available <= cutoff < resolved <= known <= as_of:
        return None
    anchor = str(data.get("cutoff_anchor") or "realized_settlement")
    target = _exact_timestamp(data.get("scheduled_close_at")) if anchor == "scheduled_close" else resolved
    if not target or abs(target - cutoff - HORIZON) > timedelta(minutes=5):
        return None
    group = str(data.get("cross_venue_event_key") or f"{venue}:{event}").casefold()
    return Example(venue, key, group, str(data.get("category") or ""), str(data.get("title") or ""),
                   cutoff, known, probability, outcome, anchor, available)


def _training_examples(rows: list[dict], as_of: datetime) -> tuple[list[Example], Counter]:
    candidates = defaultdict(list)
    resolutions, quotes = [], defaultdict(list)
    counts = Counter()
    for row in rows:
        if row.get("domain") != "prediction" or not isinstance(row.get("data"), dict):
            continue
        data, kind = row["data"], row.get("kind")
        identity = _quote_identity(row)
        if kind == "training_example":
            example = _example(row, as_of)
            if example:
                candidates[identity].append(example)
            else:
                counts["invalid_or_unavailable"] += 1
        elif kind == "resolution":
            resolutions.append(row)
        elif kind == "odds":
            observed, available = _exact_timestamp(row.get("observed_at")), _live_availability(row)
            probability = _probability(data.get("probability"))
            outcome = _binary(data.get("outcome"))
            if observed and available and observed <= available <= as_of and probability is not None and outcome is not None:
                quotes[identity].append((observed, available, outcome, probability if outcome == 1 else 1 - probability))

    for row in resolutions:
        data = row["data"]
        identity = _quote_identity(row)
        resolved = _exact_timestamp(data.get("resolved_at"))
        if not resolved or resolved > as_of:
            continue
        cutoff = resolved - HORIZON
        eligible = (quote for quote in quotes[identity] if cutoff - QUOTE_WINDOW <= quote[0] <= quote[1] <= cutoff)
        selected = max(eligible, default=None)
        if not selected:
            continue
        observed, available, _, probability = selected
        label_available = max(resolved, _live_availability(row) or _exact_timestamp(row.get("observed_at")) or resolved)
        sample = {**row, "observed_at": observed, "data": {**data, "probability": probability, "available_at": available,
                  "cutoff_at": cutoff, "label_available_at": label_available, "provenance": "captured venue quote and settlement"}}
        example = _example(sample, as_of)
        if example:
            candidates[identity].append(example)
        else:
            counts["invalid_or_unavailable"] += 1

    examples = []
    for copies in candidates.values():
        if len({(copy.outcome, copy.event) for copy in copies}) > 1:
            counts["conflicting_contracts"] += 1
            continue
        counts["duplicate_rows"] += len(copies) - 1
        examples.append(max(copies, key=lambda copy: (copy.anchor == "scheduled_close", copy.available, copy.probability)))
    return sorted(examples, key=lambda item: (item.cutoff, item.venue, item.key)), counts


def _sigmoid(value: float) -> float:
    if value >= 0:
        return 1 / (1 + math.exp(-value))
    exp_value = math.exp(value)
    return exp_value / (1 + exp_value)


def _features(probability: float, news_count: int | None) -> tuple[float, tuple[float, ...]]:
    bounded = max(FEATURE_EPSILON, min(1 - FEATURE_EPSILON, probability))
    offset = math.log(bounded / (1 - bounded))
    features = (1.0, offset / 4)
    return offset, features if news_count is None else (*features, math.log1p(news_count))


def _fit(examples: list[tuple[Example, int | None]]) -> tuple[float, ...]:
    prepared = [(*_features(item.probability, count), item.outcome) for item, count in examples]
    weights = [0.0] * len(prepared[0][1])
    for _ in range(220):
        gradient = [0.0] * len(weights)
        for offset, features, outcome in prepared:
            error = _sigmoid(offset + sum(weight * feature for weight, feature in zip(weights, features))) - outcome
            for index, feature in enumerate(features):
                gradient[index] += error * feature
        shifts = [0.45 * (delta / len(prepared) + 0.025 * weight) for weight, delta in zip(weights, gradient)]
        weights = [weight - shift for weight, shift in zip(weights, shifts)]
        # Preserve positive price monotonicity within a fixed news bucket.
        weights[1] = max(-3.9, weights[1])
        if max(map(abs, shifts)) < 1e-6:
            break
    return tuple(weights)


def _predict(weights: tuple[float, ...], probability: float, news_count: int | None = None) -> float:
    offset, features = _features(probability, news_count)
    return _sigmoid(offset + sum(weight * feature for weight, feature in zip(weights, features)))


def _metrics(predictions: list[tuple[float, int]]) -> dict:
    if not predictions:
        return {"brier_score": None, "log_loss": None}
    errors, log_losses = [], []
    for probability, outcome in predictions:
        errors.append((probability - outcome) ** 2)
        correct = probability if outcome else 1 - probability
        log_losses.append(-math.log(max(EPSILON, min(1 - EPSILON, correct))))
    return {"brier_score": statistics.mean(errors), "log_loss": statistics.mean(log_losses)}


def _improves(model: dict, baseline: dict) -> bool:
    return all(model[key] is not None and baseline[key] is not None and model[key] < baseline[key] for key in ("brier_score", "log_loss"))


def _summary(samples: list[Example]) -> dict:
    positives = sum(sample.outcome for sample in samples)
    return {"examples": len(samples), "event_groups": len({sample.event for sample in samples}),
            "positive": positives, "negative": len(samples) - positives}


def _adequate(samples: list[Example], *, training: bool) -> bool:
    counts = _summary(samples)
    return (counts["examples"] >= (MIN_TRAIN if training else MIN_HOLDOUT)
            and counts["event_groups"] >= (MIN_TRAIN_EVENTS if training else MIN_HOLDOUT_EVENTS)
            and min(counts["positive"], counts["negative"]) >= (10 if training else 5))


def _split(examples: list[Example]) -> tuple[list[Example], list[Example], datetime | None, int]:
    if not examples:
        return [], [], None, 0
    boundary = examples[int(len(examples) * 0.75)].cutoff
    test = [example for example in examples if example.cutoff >= boundary]
    events = {example.event for example in test}
    earlier = [example for example in examples if example.cutoff < boundary]
    train = [example for example in earlier if example.event not in events and example.known_outcome < boundary]
    return train, test, boundary, len(earlier) - len(train)


def _calibration(predictions: list[tuple[float, int]]) -> list[dict]:
    bins = defaultdict(list)
    for probability, outcome in predictions:
        bins[min(9, int(probability * 10))].append((probability, outcome))
    return [{"lower": index / 10, "upper": (index + 1) / 10, "count": len(values),
             "mean_probability": statistics.mean(value[0] for value in values),
             "observed_rate": statistics.mean(value[1] for value in values)} for index, values in sorted(bins.items())]


def _article_index(rows: list[dict], as_of: datetime) -> tuple[list[datetime], list[dict]]:
    articles = {}
    for row in rows:
        if row.get("domain") != "news" or row.get("kind") != "article" or not isinstance(row.get("data"), dict):
            continue
        data = row["data"]
        if data.get("time_basis") in {"archive_event_date", "feed_update"} or data.get("time_precision") == "day":
            continue
        observed = _exact_timestamp(row.get("observed_at"))
        published = _exact_timestamp(data.get("published_at"))
        archive_basis = data.get("availability_basis")
        reference = published or observed
        if archive_basis in {"archived_original_publication", "archived_snapshot"}:
            available = _exact_timestamp(data.get("available_at"))
        else:
            available = _live_availability(row)
        url, title = data.get("url"), data.get("title")
        if not reference or not available or not reference <= available <= as_of or not url or not title:
            continue
        if not published and archive_basis != "archived_snapshot":
            published = observed
        record = {"url": url, "title": title, "publisher": data.get("publisher") or row["source"],
                  "published_at": published.isoformat() if published else None,
                  "observed_at": observed.isoformat() if observed else None, "available_at": available.isoformat(),
                  "reference": reference, "available": available, "terms": _terms(title),
                  "availability_basis": archive_basis or "recorded_observation"}
        if url not in articles or available < articles[url]["available"]:
            articles[url] = record
    ordered = sorted(articles.values(), key=lambda article: (article["reference"], article["url"]))
    return [article["reference"] for article in ordered], ordered


def _terms(text: str) -> set[str]:
    return {HEADLINE_ALIASES.get(term, term) for term in re.findall(r"\b[^\W\d_]{3,}\b", text.casefold())
            if term not in STOPWORDS}


def _headline_query(title: str) -> tuple[set[str], set[str]]:
    lower_case_context = " ".join(term for term in title.split() if term.islower())
    return _terms(title), _terms(lower_case_context)


def _headline_overlap(query: tuple[set[str], set[str]], article_terms: set[str]) -> set[str]:
    market_terms, context = query
    overlap = market_terms & article_terms
    anchors = market_terms & HEADLINE_ANCHORS
    if len(overlap) < 2 or (anchors and not overlap & anchors) or (context and not overlap & context):
        return set()
    return overlap


def _news_features(index: tuple[list[datetime], list[dict]], title: str, as_of: datetime, *, relevance=None) -> tuple[bool, list[dict]]:
    dates, articles = index
    available = [article for article in articles[bisect_left(dates, as_of - NEWS_WINDOW):bisect_right(dates, as_of)]
                 if article["available"] <= as_of]
    query = _headline_query(title)
    matched = [(_headline_overlap(query, article["terms"]), article) for article in available]
    matched = sorted(((overlap, article) for overlap, article in matched
                      if overlap and (relevance is None or relevance(overlap))),
                     key=lambda item: (len(item[0]), item[1]["reference"], item[1]["url"]), reverse=True)
    evidence = []
    headlines = set()
    for overlap, article in matched:
        headline = article["title"].strip().casefold()
        if headline in headlines:
            continue
        headlines.add(headline)
        evidence.append({**{field: article[field] for field in ("url", "title", "publisher", "published_at", "observed_at", "available_at", "availability_basis")},
                         "matched_terms": sorted(overlap)})
        if len(evidence) == 5:
            break
    return bool(available and len(query[0]) >= 2), evidence


def _news_observations(samples: list[Example], news: tuple) -> list[tuple[Example, list[dict]]]:
    matched = []
    for sample in samples:
        covered, articles = _news_features(news, sample.title, sample.cutoff)
        if covered:
            matched.append((sample, articles))
    return matched


def _with_news_counts(rows: list[tuple[Example, list[dict]]]) -> list[tuple[Example, int]]:
    return [(sample, len(articles)) for sample, articles in rows]


def _with_counts(rows: list[Example]) -> list[tuple[Example, None]]:
    return [(sample, None) for sample in rows]


def _prediction_models(examples: list[Example], news: tuple) -> tuple[dict, dict, dict, list, list]:
    by_venue = defaultdict(list)
    for sample in examples:
        by_venue[sample.venue].append(sample)
    models, validation, addon_validation = {}, [], []
    pooled_model, pooled_venue, addon_predictions, addon_base, addon_venue = [], [], [], [], []
    category_scores, examples_with_headlines = defaultdict(list), []
    for venue, samples in sorted(by_venue.items()):
        train, holdout, boundary, purged = _split(samples)
        price_model = _fit(_with_counts(train)) if _adequate(train, training=True) else None
        predicted = [(_predict(price_model, sample.probability), sample.outcome) for sample in holdout] if price_model else []
        venue_predicted = [(sample.probability, sample.outcome) for sample in holdout] if price_model else []
        model_metrics, venue_metrics = _metrics(predicted), _metrics(venue_predicted)
        qualified = bool(price_model and _adequate(holdout, training=False) and _improves(model_metrics, venue_metrics))
        scheduled = all(sample.anchor == "scheduled_close" for sample in [*train, *holdout])
        status = "holdout_improvement" if qualified else "no_holdout_improvement" if price_model and _adequate(holdout, training=False) else "insufficient_holdout" if price_model else "insufficient_training"
        validation.append({"market_source": venue, "status": status, "train_count": len(train), "holdout_count": len(holdout),
                           "scored_count": len(predicted), "train_events": _summary(train)["event_groups"],
                           "holdout_events": _summary(holdout)["event_groups"], "purged_count": purged,
                           "cutoff_at": boundary.isoformat() if boundary else None, "model": model_metrics, "venue": venue_metrics,
                           "brier_skill": _skill(model_metrics, venue_metrics), "trained": bool(price_model),
                           "chronological_anchor": "scheduled_close" if scheduled else "retrospective_settlement"})
        pooled_model.extend(predicted)
        pooled_venue.extend(venue_predicted)
        for sample, (model_probability, _) in zip(holdout, predicted):
            category_scores[sample.category or "unclassified"].append((sample, model_probability))

        news_train, news_test = _news_observations(train, news), _news_observations(holdout, news)
        news_model = _fit(_with_news_counts(news_train)) if _adequate([sample for sample, _ in news_train], training=True) else None
        matched_price = _fit(_with_counts([sample for sample, _ in news_train])) if news_model else None
        news_predictions = [(_predict(news_model, sample.probability, len(articles)), sample.outcome) for sample, articles in news_test] if news_model else []
        news_baseline = [(_predict(matched_price, sample.probability), sample.outcome) for sample, _ in news_test] if matched_price else []
        news_venue = [(sample.probability, sample.outcome) for sample, _ in news_test] if news_model else []
        news_metrics, matched_metrics, news_venue_metrics = map(_metrics, (news_predictions, news_baseline, news_venue))
        matched_holdout_count = sum(bool(articles) for _, articles in news_test)
        enough_matched = matched_holdout_count >= MIN_NEWS_MATCHES
        scored_sample = bool(news_model and _adequate([sample for sample, _ in news_test], training=False))
        news_qualified = bool(scored_sample and enough_matched and _improves(news_metrics, matched_metrics)
                              and _improves(news_metrics, news_venue_metrics))
        news_status = "holdout_improvement" if news_qualified else "no_holdout_improvement" if scored_sample and enough_matched else "insufficient_sample"
        addon_validation.append({"market_source": venue, "status": news_status, "matched_holdout_contracts": matched_holdout_count,
                                 "training_count": len(news_train), "holdout_count": len(news_test), "scored_count": len(news_predictions),
                                 "model": news_metrics, "price_only": matched_metrics, "venue": news_venue_metrics})
        addon_predictions.extend(news_predictions)
        addon_base.extend(news_baseline)
        addon_venue.extend(news_venue)
        for sample, articles in news_test:
            if articles:
                examples_with_headlines.append({
                    "market_source": venue, "market_key": sample.key, "market_title": sample.title,
                    "category": sample.category, "cutoff_at": sample.cutoff.isoformat(),
                    "included_in_scored_holdout": bool(news_model), "matched_article_count": len(articles),
                    "evidence": articles[:3],
                })
        if price_model:
            all_news_samples = _news_observations(samples, news) if news_qualified else []
            models[venue] = {"price_weights": _fit(_with_counts(samples)), "news_weights": _fit(_with_news_counts(all_news_samples)) if all_news_samples else None,
                             "improved": qualified, "scheduled": scheduled,
                             "category_counts": Counter(sample.category for sample in samples)}

    model_metrics, venue_metrics = _metrics(pooled_model), _metrics(pooled_venue)
    aggregate = {"status": "holdout_improvement" if any(model["improved"] for model in models.values()) else "exploratory" if pooled_model else "insufficient_sample",
                 "train_count": sum(row["train_count"] for row in validation), "holdout_count": sum(row["holdout_count"] for row in validation),
                 "scored_count": len(pooled_model), "purged_count": sum(row["purged_count"] for row in validation),
                 "cutoff_at": min((row["cutoff_at"] for row in validation if row["cutoff_at"]), default=None),
                 "model": model_metrics, "venue": venue_metrics, "brier_skill": _skill(model_metrics, venue_metrics),
                 "by_venue": validation, "by_category": _category_validation(category_scores)}
    addon = {"status": "holdout_improvement" if any(row["status"] == "holdout_improvement" for row in addon_validation) else "exploratory" if addon_predictions else "insufficient_sample",
             "training_count": sum(row["training_count"] for row in addon_validation), "holdout_count": sum(row["holdout_count"] for row in addon_validation),
             "scored_count": len(addon_predictions), "model": _metrics(addon_predictions), "price_only": _metrics(addon_base),
             "venue": _metrics(addon_venue), "by_venue": addon_validation,
             "feature_model": NEWS_MODEL_NAME, "minimum_matched_holdout": MIN_NEWS_MATCHES,
             "timed_article_count": len(news[1]),
             "archived_snapshot_count": sum(article["availability_basis"] == "archived_snapshot" for article in news[1]),
             "matched_holdout_contracts": len(examples_with_headlines),
             "matched_holdout_examples": _headline_examples(examples_with_headlines)}
    return models, aggregate, addon, _calibration(pooled_model), _calibration(pooled_venue)


def _category_validation(categories: dict) -> list[dict]:
    records = []
    for category, scored in sorted(categories.items()):
        examples = [sample for sample, _ in scored]
        enough = _adequate(examples, training=False)
        model = _metrics([(probability, sample.outcome) for sample, probability in scored] if enough else [])
        venue = _metrics([(sample.probability, sample.outcome) for sample in examples] if enough else [])
        records.append({"category": category, "status": "sample_threshold_met" if enough else "insufficient_sample",
                        "scored_count": len(scored), "event_groups": _summary(examples)["event_groups"],
                        "model": model, "venue": venue, "brier_skill": _skill(model, venue)})
    return records


def _headline_examples(examples: list[dict]) -> list[dict]:
    ordered = sorted(examples, key=lambda row: (row["cutoff_at"], row["market_source"], row["market_key"]))
    first_by_category = {}
    for row in ordered:
        first_by_category.setdefault((row["market_source"], row["category"]), row)
    selected = list(first_by_category.values())[:8]
    selected_ids = {(row["market_source"], row["market_key"]) for row in selected}
    selected.extend(row for row in ordered if (row["market_source"], row["market_key"]) not in selected_ids)
    return selected[:8]


def _skill(model: dict, baseline: dict) -> float | None:
    score = baseline["brier_score"]
    return 1 - model["brier_score"] / score if score and model["brier_score"] is not None else None


def _active_forecasts(rows: list[dict], models: dict, news: tuple, as_of: datetime) -> list[dict]:
    markets = {}
    for row in rows:
        if row.get("domain") != "prediction" or row.get("kind") != "market":
            continue
        data = row["data"]
        identity = _quote_identity(row)
        observed = _exact_timestamp(row.get("observed_at"))
        if observed and observed <= as_of and (identity not in markets or observed > markets[identity][0]):
            markets[identity] = observed, data
    result = []
    for (venue, key), (observed, data) in sorted(markets.items()):
        close = _exact_timestamp(data.get("predicted_close") or data.get("close_time") or data.get("scheduled_close_at"))
        status = str(data.get("status") or "").casefold()
        if status not in {"active", "open", "trading"} or data.get("closed") or data.get("resolved") or data.get("active") is False:
            continue
        if (close and close <= as_of) or observed < as_of - timedelta(hours=48):
            continue
        title, category = str(data.get("title") or data.get("question") or ""), str(data.get("category") or "")
        venue_probability = _probability(data.get("probability", data.get("latest_probability")))
        covers_news, evidence = _news_features(news, title, observed)
        model = models.get(venue)
        near_cutoff = bool(close and close - HORIZON - QUOTE_WINDOW <= observed <= close - HORIZON and observed >= as_of - QUOTE_WINDOW)
        eligible = bool(venue_probability is not None and near_cutoff and model and model["category_counts"][category] >= 5)
        model_probability, model_name = None, "venue_quote"
        if eligible and model["improved"]:
            model_probability = _predict(model["price_weights"], venue_probability)
            model_name = MODEL_NAME
            if covers_news and model["news_weights"]:
                model_probability = _predict(model["news_weights"], venue_probability, len(evidence))
                model_name = NEWS_MODEL_NAME
        adopted = model_probability is not None and model["scheduled"]
        if adopted:
            forecast_status = "model_probability"
        elif model_probability is not None:
            forecast_status = "experimental_scheduled_close_proxy"
        elif venue_probability is None:
            forecast_status = "unquoted"
        elif not model:
            forecast_status = "insufficient_training"
        elif not near_cutoff:
            forecast_status = "outside_validated_horizon"
        elif not eligible:
            forecast_status = "unsupported_category"
        else:
            forecast_status = "no_holdout_improvement"
        result.append({"market_source": venue, "market_key": key, "event_key": data.get("event_key") or data.get("event_ticker"),
                       "market_title": title or key, "market_url": data.get("url"), "outcome": data.get("outcome") or "Yes",
                       "category": category, "observed_at": observed.isoformat(), "close_at": close.isoformat() if close else None,
                       "venue_probability": venue_probability, "model_probability": model_probability,
                       "probability": model_probability if adopted else venue_probability,
                       "model": model_name if adopted else "venue_quote", "candidate_model": model_name if model_probability is not None else None,
                       "status": forecast_status, "eligible": eligible, "evidence": evidence})
    return result


@dataclass
class ReturnFit:
    count: int = 0
    x: float = 0.0
    y: float = 0.0
    xx: float = 0.0
    xy: float = 0.0

    def add(self, previous: float, realized: float) -> None:
        self.count += 1
        self.x += previous
        self.y += realized
        self.xx += previous * previous
        self.xy += previous * realized

    def forecast(self, previous: float) -> float:
        variance = max(0, self.xx - self.x * self.x / self.count)
        covariance = self.xy - self.x * self.y / self.count
        slope = covariance / (variance + self.count * 0.05)
        return self.y / self.count + slope * (previous - self.x / self.count)


def _return_history(points: dict) -> dict:
    returns = {}
    ordered = sorted(points.items())
    is_adjusted = all(adjusted is not None and adjusted > 0 for _, (_, adjusted, _) in ordered)
    for (prior_day, previous), (day, current) in zip(ordered, ordered[1:]):
        previous_value, current_value = (previous[1], current[1]) if is_adjusted else (previous[0], current[0])
        if (day - prior_day).days <= 4 and previous_value > 0 and current_value > 0 and current[2]:
            returns[day] = (current_value / previous_value - 1) * 100
    return returns


def _walk_forward(returns: dict, as_of: datetime) -> dict | None:
    ordered = list(returns.items())
    if len(ordered) < MIN_QUANT_TRAIN + MIN_QUANT_HOLDOUT + 1:
        return None
    learn = [(previous, current) for (earlier, previous), (later, current) in zip(ordered, ordered[1:]) if (later - earlier).days <= 4]
    initial = min(len(learn) - MIN_QUANT_HOLDOUT, max(MIN_QUANT_TRAIN, int(len(learn) * 0.75)))
    if initial < MIN_QUANT_TRAIN:
        return None
    fit = ReturnFit()
    model_errors, zero_errors = [], []
    for index, (previous, actual) in enumerate(learn):
        if index >= initial:
            model_errors.append(abs(actual - fit.forecast(previous)))
            zero_errors.append(abs(actual))
        fit.add(previous, actual)
    last_day, latest_return = ordered[-1]
    model_mae, zero_mae = statistics.mean(model_errors), statistics.mean(zero_errors)
    improves = model_mae < zero_mae
    fresh = timedelta(0) <= as_of.date() - last_day <= timedelta(days=7)
    guess = fit.forecast(latest_return) if fresh else None
    return {
        "status": "holdout_improvement" if improves and fresh else "no_holdout_improvement" if fresh else "stale_history",
        "last_observed_at": last_day.isoformat(), "model_return_pct": guess,
        "next_return_pct": guess if improves else 0.0 if fresh else None,
        "baseline_return_pct": 0.0 if fresh else None, "model": "ridge_ar1" if improves and fresh else "no_change_baseline",
        "training_count": initial, "holdout_count": len(model_errors),
        "model_mae": model_mae, "baseline_mae": zero_mae,
    }


def _quantitative_forecasts(rows: list[dict], as_of: datetime) -> dict:
    daily, metadata = defaultdict(dict), {}
    instruments = defaultdict(list)
    for row in rows:
        if row.get("domain") != "quantitative" or not isinstance(row.get("data"), dict):
            continue
        data, kind = row["data"], row.get("kind")
        observed = _timestamp(row.get("observed_at"))
        if not observed or observed > as_of:
            continue
        key = str(data.get("series_key") or data.get("symbol") or row["key"])
        if kind == "instrument":
            for identifier in {key, str(row["key"])}:
                instruments[identifier].append(data)
        elif kind == "bar" and not data.get("is_partial"):
            close = _number(data.get("close", data.get("value")))
            if close is None or close <= 0:
                continue
            identity = row["source"], key
            comparable = data.get("previous_price_comparable") is not False and not data.get("corporate_action_marker")
            daily[identity][observed.date()] = close, _number(data.get("adjusted_close")), comparable
            if identity not in metadata or observed > metadata[identity][0]:
                metadata[identity] = observed, data
    histories = []
    sectors = defaultdict(dict)
    for (source, key), points in sorted(daily.items(), key=lambda item: (-len(item[1]), item[0]))[:300]:
        data = metadata[source, key][1]
        if str(data.get("asset_class") or "equity").lower() not in {"equity", "equities", "stock"} or key.startswith("^"):
            continue
        issuer = _matching_company(instruments[key], data.get("currency"))
        region = data.get("region") or issuer.get("region")
        sector = data.get("sector") if data.get("sector") not in {None, "Equities"} else issuer.get("sector")
        returns = _return_history(points)
        forecast = _walk_forward(returns, as_of)
        if forecast is not None:
            histories.append({"source": source, "key": key, "name": data.get("name") or issuer.get("name") or key,
                              "sector": sector, "region": region, "kind": "company", **forecast})
            if sector and region:
                sectors[source, region, sector][key] = returns
    for (source, region, sector), members in sorted(sectors.items()):
        if len(members) < 3:
            continue
        aligned = sorted(set.intersection(*(set(returns) for returns in members.values())))
        averages = {day: statistics.mean(returns[day] for returns in members.values()) for day in aligned}
        forecast = _walk_forward(averages, as_of)
        if forecast is not None:
            histories.append({"source": source, "key": f"{region}:{sector}", "name": sector,
                              "region": region, "sector": sector, "kind": "sector_cohort",
                              "coverage": "same observed companies on every included date", "members_count": len(members), **forecast})
    count = sum(history["holdout_count"] for history in histories)
    result = histories[:150]
    return {
        "status": "evaluated" if histories else "insufficient_sample",
        "method": "Completed-session chronological walk-forward ridge AR(1) vs zero-return baseline; sector rows cover fixed observed cohorts",
        "validation": {
            "series_count": len(histories), "holdout_count": count, "min_train": MIN_QUANT_TRAIN, "min_holdout": MIN_QUANT_HOLDOUT,
            "model_mae": sum(history["model_mae"] * history["holdout_count"] for history in histories) / count if count else None,
            "baseline_mae": sum(history["baseline_mae"] * history["holdout_count"] for history in histories) / count if count else None,
        },
        "forecasts": result,
    }


def learning_payload(rows: Iterable[dict], as_of: datetime, *, include_parameters: bool = False) -> dict:
    """Fit and evaluate on point-in-time records. Output forecasts are research-only."""
    if as_of.tzinfo is None:
        raise ValueError("as_of requires a timezone")
    records = list(rows)
    examples, rejected = _training_examples(records, as_of)
    news = _article_index(records, as_of)
    models, validation, news_addon, calibration, venue_calibration = _prediction_models(examples, news)
    training = {**_summary(examples), "venues": len({example.venue for example in examples}), "rejected": dict(rejected),
                "min_train": MIN_TRAIN, "min_holdout": MIN_HOLDOUT,
                "min_train_event_groups": MIN_TRAIN_EVENTS, "min_holdout_event_groups": MIN_HOLDOUT_EVENTS,
                "by_venue": [{"market_source": venue, **_summary([sample for sample in examples if sample.venue == venue]),
                              "trained": venue in models} for venue in sorted({sample.venue for sample in examples})]}
    return {
        "prediction": {
            "status": "trained" if models else "insufficient_training", "model": MODEL_NAME,
            "method": "Venue-logit recalibration with chronologically held-out settled outcomes, shared-event purging and same-contract venue baseline",
            "horizon_hours": 24, "quote_window_hours": 6, "training": training, "validation": validation,
            "news_addon": news_addon, "calibration": calibration, "venue_calibration": venue_calibration,
            "forecasts": _active_forecasts(records, models, news, as_of),
            **({"parameters": {venue: {key: model[key] for key in ("price_weights", "news_weights", "improved", "scheduled")}
                               for venue, model in models.items()}} if include_parameters else {}),
        },
        "quantitative": _quantitative_forecasts(records, as_of),
    }
