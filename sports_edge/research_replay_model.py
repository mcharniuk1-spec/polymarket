"""Point-in-time, paper-only online calibration with a frozen venue comparator."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from math import exp, isfinite, log, log1p, sqrt

from .research_scope import ACTIVE_CATEGORIES, normalize_category_id

MODEL = "venue_residual_online_logit_v1"
PENDING_LIMIT = 2_000
EVENT_LIMIT = 8_000
PENDING_RETENTION = timedelta(days=60)
MAX_QUOTE_AGE = timedelta(hours=2)
MIN_PAIRED = 30
MIN_CLASS = 5
MIN_BRIER_SKILL = 0.01
LOSS_EPSILON = 1e-6
WEIGHT_LIMIT = 2.0
SIGNAL_SCALES = {"odds_short": 0.1, "odds_long": 0.25, "quant_short": 0.05, "quant_long": 0.1}
SIGNALS = (*SIGNAL_SCALES, "news_count")
ATTRIBUTION_GROUPS = {"venue_trend": ("odds_short", "odds_long"), "quantitative": ("quant_short", "quant_long"),
                      "news": ("news_count",)}
FEATURE_NAMES = ("intercept", *SIGNALS, *ACTIVE_CATEGORIES)


def _clock(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime) or value.utcoffset() is None:
        return None
    return value.astimezone(timezone.utc)


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        amount = float(value)
    except (ValueError, OverflowError):
        return None
    return amount if isfinite(amount) else None


def _probability(value):
    value = _number(value)
    return value if value is not None and 0 <= value <= 1 else None


def _label(value):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, str) and value.strip().casefold() in {"yes", "no"}:
        return int(value.strip().casefold() == "yes")
    value = _probability(value)
    return int(value) if value in (0, 1) else None


def _text(value):
    value = value.strip() if isinstance(value, str) else ""
    return value if len(value) <= 256 else ""


def _identity(row):
    return _text(row.get("source")).casefold(), _text(row.get("key"))


def _norm(value, scale):
    return min(1.0, max(-1.0, value / scale))


def _features(row, category, now):
    data = row.get("features")
    data = data if isinstance(data, Mapping) else {}
    availability = row.get("features_available_at", data.get("available_at"))
    values = {}
    for key in SIGNALS:
        stamp = availability.get(key) if isinstance(availability, Mapping) else availability
        available = _clock(stamp)
        if stamp is not None and (available is None or available > now):
            continue
        value = _number(data.get(key))
        if value is None or (key == "news_count" and value < 0):
            continue
        values[key] = value
    scaled = tuple(_norm(values.get(k, 0), scale) for k, scale in SIGNAL_SCALES.items())
    news = min(log1p(values.get("news_count", 0)) / log(6), 1.0)
    return values, (1.0, *scaled, news, *(float(category == k) for k in ACTIVE_CATEGORIES))


def _prob_clip(p):
    return max(LOSS_EPSILON, min(1 - LOSS_EPSILON, p))


def _predict(weights, vector, quote):
    base = _prob_clip(quote if quote is not None else 0.5)
    adjustment = max(-1.25, min(1.25, sum(a * b for a, b in zip(weights, vector))))
    return 1 / (1 + exp(-(log(base / (1 - base)) + adjustment)))


def _loss(p, y):
    return -log(_prob_clip(p if y else 1 - p))


def _empty_score():
    return {"n": 0, "brier": 0.0, "log_loss": 0.0}


def _record(score, p, y):
    score["n"] += 1
    score["brier"] += (p - y) ** 2
    score["log_loss"] += _loss(p, y)


def _average(score):
    n = score["n"]
    return {"n": n, "brier_score": score["brier"] / n if n else None,
            "log_loss": score["log_loss"] / n if n else None}


def _initial_state():
    return {"schema": 1, "model": MODEL, "as_of": None, "weights": [0.0] * len(FEATURE_NAMES),
            "pending": [], "finished_events": [], "score": {name: _empty_score() for name in
                ("all_experimental", "selected", "selected_paired", "experimental", "venue")},
            "trained": 0, "yes": 0, "no": 0, "expired_pending": 0, "dropped_pending": 0,
            "discarded_event_ids": 0, "invalid_timing_pending": 0, "last_training_available_at": None}


def _official_results(resolutions, now):
    grouped = defaultdict(list)
    for row in resolutions:
        identity = _identity(row)
        outcome = _label(row.get("outcome"))
        resolved = _clock(row.get("resolved_at"))
        available = _clock(row.get("available_at"))
        if all(identity) and outcome is not None and resolved and available and resolved <= available < now:
            grouped[identity].append((available, resolved, outcome))
    accepted = {identity: min(rows) for identity, rows in grouped.items()
                if len({outcome for _, _, outcome in rows}) == 1}
    return accepted, set(grouped) - accepted.keys()


def _candidate_rows(candidates, now, known_closed):
    grouped = defaultdict(list)
    for row in candidates:
        source, key = _identity(row)
        close = _clock(row.get("close_at"))
        category = normalize_category_id(row.get("category"))
        if not (source and key and close and close > now and category) or (source, key) in known_closed:
            continue
        observed = _clock(row.get("quote_at"))
        receipt = row.get("quote_available_at")
        receipt_at = _clock(receipt)
        fresh = bool(observed and now - MAX_QUOTE_AGE <= observed <= now and
                     (receipt is None or (receipt_at and observed <= receipt_at <= now)))
        native_event = _text(row.get("event_key")) or key
        shared_event = _text(row.get("cross_venue_event_key"))
        event = f"shared:{shared_event}" if shared_event else f"{source}:{native_event}"
        features, vector = _features(row, category, now)
        grouped[source, key].append(({
            "source": source, "key": key, "category": category, "event_key": event,
            "forecast_at": now.isoformat(), "quote_at": observed.isoformat() if fresh else None,
            "close_at": close.isoformat(), "quote": _probability(row.get("quote")) if fresh else None,
            "yes_ask": _probability(row.get("yes_ask")) if fresh else None,
            "no_ask": _probability(row.get("no_ask")) if fresh else None, "features": features,
        }, vector))
    unique = []
    for rows in grouped.values():
        newest = max(row["quote_at"] or "" for row, _ in rows)
        latest = [pair for pair in rows if (pair[0]["quote_at"] or "") == newest]
        if all(pair == latest[0] for pair in latest):
            unique.append(latest[0])
    return sorted(unique, key=lambda pair: (pair[0]["quote"] is None, pair[0]["close_at"],
                                            pair[0]["source"], pair[0]["key"]))


def _update(state, results, now):
    scores = state["score"]
    scores = {name: dict(score) for name, score in scores.items()}
    state["score"] = scores
    attribution = {group: {part: dict(summary) for part, summary in parts.items()}
                   for group, parts in state.get("attribution", {}).items()}
    state["attribution"] = attribution
    pending = {(row["source"], row["key"]): row for row in state["pending"]}
    finished = dict(state["finished_events"])
    processed = 0
    for identity, (available, resolved, outcome) in sorted(results.items(), key=lambda pair: (*pair[1][:2], pair[0])):
        saved = pending.get(identity)
        if not saved:
            continue
        forecast_at = _clock(saved["forecast_at"])
        del pending[identity]
        if not forecast_at or resolved <= forecast_at:
            state["invalid_timing_pending"] += 1
            continue
        if saved["event_key"] in finished:
            continue
        finished[saved["event_key"]] = available.isoformat()
        processed += 1
        _record(scores["all_experimental"], saved["experimental_probability"], outcome)
        _record(scores["selected"], saved["probability"], outcome)
        if saved["quote"] is None:
            continue
        _record(scores["experimental"], saved["experimental_probability"], outcome)
        _record(scores["venue"], saved["quote"], outcome)
        _record(scores["selected_paired"], saved["probability"], outcome)
        for group, probability in saved.get("ablated_probabilities", {}).items():
            pair = attribution.setdefault(group, {key: _empty_score() for key in ("full", "without")})
            _record(pair["full"], saved["experimental_probability"], outcome)
            _record(pair["without"], probability, outcome)
        state["yes" if outcome else "no"] += 1
        rate = 0.20 / sqrt(1 + state["trained"] / 40)
        error = saved["experimental_probability"] - outcome
        state["weights"] = [max(-WEIGHT_LIMIT, min(WEIGHT_LIMIT, (1 - rate * 0.035) * old - rate * error * x))
                            for old, x in zip(state["weights"], saved["vector"])]
        state["trained"] += 1
        last_training = state["last_training_available_at"]
        state["last_training_available_at"] = max(last_training or "", available.isoformat())
    oldest = (now - PENDING_RETENTION).isoformat()
    retained = [row for row in pending.values() if row["forecast_at"] >= oldest]
    state["expired_pending"] += len(pending) - len(retained)
    events = sorted(finished.items(), key=lambda item: (item[1], item[0]), reverse=True)
    state["discarded_event_ids"] += max(0, len(events) - EVENT_LIMIT)
    state["finished_events"] = [list(event) for event in events[:EVENT_LIMIT]]
    return retained, processed


def _metrics(state):
    score = {name: _average(value) for name, value in state["score"].items()}
    experimental, venue = score["experimental"], score["venue"]
    enough = venue["n"] >= MIN_PAIRED and min(state["yes"], state["no"]) >= MIN_CLASS
    brier_skill = 1 - experimental["brier_score"] / venue["brier_score"] if venue["brier_score"] else None
    better = (enough and brier_skill is not None and brier_skill >= MIN_BRIER_SKILL
              and experimental["log_loss"] < venue["log_loss"])
    status = "challenger_qualified" if better else "venue_retained" if enough else "insufficient_sample"
    attribution = {}
    for group, parts in state.get("attribution", {}).items():
        full, without = (_average(parts[key]) for key in ("full", "without"))
        attribution[group] = {"n": full["n"], "full": full, "without": without,
                              "brier_improvement": without["brier_score"] - full["brier_score"],
                              "status": "paired_ablation" if full["n"] >= MIN_PAIRED else "insufficient_sample"}
    return {**score, "status": status, "attribution": attribution, "scored": score["all_experimental"]["n"], "trained": state["trained"],
            "pending": len(state["pending"]), "paired_yes": state["yes"], "paired_no": state["no"],
            "minimum_paired": MIN_PAIRED, "minimum_per_outcome": MIN_CLASS,
            "comparison": {"n": venue["n"], "brier_skill": brier_skill, "minimum_brier_skill": MIN_BRIER_SKILL}, "expired_pending": state["expired_pending"],
            "dropped_pending": state["dropped_pending"], "discarded_event_ids": state["discarded_event_ids"],
            "last_training_available_at": state["last_training_available_at"],
            "invalid_timing_pending": state["invalid_timing_pending"], "paper_only": True,
            "method": "Online regularized logit, scored on frozen earlier predictions; at most one sample per event, compared on the same quoted events."}


def replay_forecasts(previous_model, candidates, resolutions, *, as_of):
    """Return serializable state, paper forecasts and prequential scores for one slot.

    Callers supply original quote and feature observations, and venue-confirmed outcome
    labels with first availability. Features without explicit clocks rely on the caller's
    point-in-time join. Use ``cross_venue_event_key`` only for verified equivalent groups.
    Advancing slots checks old predictions before capturing new ones. The same slot can
    be evaluated again without changing training, pending rows or scores.
    """
    now = _clock(as_of)
    if now is None:
        raise ValueError("as_of must be a timezone-aware timestamp")
    state = dict(previous_model) if previous_model else _initial_state()
    if state.get("schema") != 1 or state.get("model") != MODEL:
        raise ValueError("unsupported replay model state")
    previous_slot = _clock(state["as_of"])
    if previous_slot is not None and previous_slot > now:
        raise ValueError("replay model slots must be chronological")
    results, conflicts = _official_results(resolutions, now)
    advance = previous_slot != now
    pending, processed = _update(state, results, now) if advance else (state["pending"], 0)
    metrics = _metrics(state)
    used_model = metrics["status"] == "challenger_qualified"
    forecasts, additions = [], []
    groups = {name for name, _ in state["finished_events"]} | {row["event_key"] for row in pending}
    suppressed = 0
    for row, vector in _candidate_rows(candidates, now, results.keys() | conflicts):
        quote = row["quote"]
        projected = _predict(state["weights"], vector, quote)
        probability, source = (projected, MODEL) if used_model and quote is not None else (
            (quote, "venue_quote") if quote is not None else (0.5, "neutral_0_5"))
        ablated = {}
        for group, names in ATTRIBUTION_GROUPS.items():
            masked = [0 if name in names else x for name, x in zip(FEATURE_NAMES, vector)]
            if masked != list(vector) and quote is not None:
                ablated[group] = _predict(state["weights"], masked, quote)
        row.update(probability=probability, experimental_probability=projected, ablated_probabilities=ablated, probability_source=source,
                   training_observations=state["trained"], feature_names=list(FEATURE_NAMES))
        forecasts.append(row)
        if not advance or not row["quote_at"]:
            continue
        if row["event_key"] in groups:
            suppressed += 1
            continue
        groups.add(row["event_key"])
        additions.append({key: row[key] for key in ("source", "key", "event_key", "forecast_at", "close_at", "quote",
                          "probability", "experimental_probability", "ablated_probabilities")} | {"vector": list(vector)})
    if advance:
        # Do not let a rush of new contracts displace previously frozen forecasts.
        retained = pending + additions
        state["pending"] = retained[:PENDING_LIMIT]
        state["dropped_pending"] += max(0, len(retained) - PENDING_LIMIT)
        state["as_of"] = now.isoformat()
    metrics.update(pending=len(state["pending"]), dropped_pending=state["dropped_pending"],
                   scored_this_slot=processed, group_suppressed=suppressed, conflicting_resolutions=len(conflicts),
                   unmatched_resolutions=len(results) - processed, same_slot=not advance)
    return state, forecasts, metrics
