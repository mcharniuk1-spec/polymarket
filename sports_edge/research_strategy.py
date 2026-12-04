"""Chronological forecasting comparisons and hypothetical paper-strategy evaluation."""

from __future__ import annotations

import statistics
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Iterable
from urllib.parse import urlsplit

from .research_insights import _exact_timestamp, _number, _timestamp, _topics
from .research_learning import (
    Example,
    _article_index,
    _fit,
    _improves,
    _live_availability,
    _metrics,
    _news_features,
    _predict,
    _probability,
    _training_examples,
    _with_counts,
)


BASELINE = "venue_quote"
CALIBRATION = "venue_logit"
CATEGORY = "category_shrinkage"
MODELS = (BASELINE, CALIBRATION, CATEGORY)
MIN_TRAIN = 60
MIN_SELECTION = 25
MIN_FINAL = 30
MIN_FACTOR_OBSERVATIONS = 40
START_BANKROLL = 100.0
STAKE_FRACTION = 0.01
FEE = 0.005
SLIPPAGE = 0.005
THRESHOLDS = (0.01, 0.02, 0.04, 0.06)
MIN_SELECTION_POSITIONS = 8
HORIZONS = (("Short", 6), ("Daily", 24), ("Long", 168))


def _chronological(samples: list[Example]) -> tuple[list[Example], list[Example], list[Example], dict]:
    if not samples:
        return [], [], [], {"selection_start": None, "final_start": None, "purged_count": 0}
    selection_start = samples[len(samples) // 2].cutoff
    final_start = samples[3 * len(samples) // 4].cutoff
    final = [sample for sample in samples if sample.cutoff >= final_start]
    final_groups = {sample.event for sample in final}
    selection = [sample for sample in samples if selection_start <= sample.cutoff < final_start
                 and sample.known_outcome < final_start and sample.event not in final_groups]
    later_groups = final_groups | {sample.event for sample in selection}
    train = [sample for sample in samples if sample.cutoff < selection_start and sample.known_outcome < selection_start
             and sample.event not in later_groups]
    return train, selection, final, {"selection_start": selection_start.isoformat(), "final_start": final_start.isoformat(),
                                     "purged_count": len(samples) - len(train) - len(selection) - len(final)}


def _enough(samples: list[Example], minimum: int, min_groups: int) -> bool:
    positives = sum(sample.outcome for sample in samples)
    return len(samples) >= minimum and len({sample.event for sample in samples}) >= min_groups and min(positives, len(samples) - positives) >= 5


def _candidate_functions(samples: list[Example], *, train_models: bool) -> dict:
    predictions = {BASELINE: lambda sample: sample.probability}
    if not train_models:
        return predictions
    fitted = _fit(_with_counts(samples))
    residuals = defaultdict(list)
    for sample in samples:
        residuals[sample.category].append(sample.outcome - sample.probability)
    adjustments = {category: sum(values) / (len(values) + 35) for category, values in residuals.items() if len(values) >= 8}
    predictions[CALIBRATION] = lambda sample: _predict(fitted, sample.probability)
    predictions[CATEGORY] = lambda sample: max(0.001, min(0.999, sample.probability + adjustments.get(sample.category, 0)))
    return predictions


def _scores(predict, samples: list[Example]) -> dict:
    scores = _metrics([(predict(sample), sample.outcome) for sample in samples] if predict else [])
    return {"n": len(samples) if predict else 0, **scores}


def _model_report(train: list[Example], selection: list[Example], final: list[Example], boundaries: dict) -> tuple[dict, dict, list, list]:
    report, evaluation = [], []
    selection_predictions, final_predictions = [], []
    for source in sorted({sample.venue for sample in [*train, *selection, *final]}):
        earlier = [sample for sample in train if sample.venue == source]
        tuning = [sample for sample in selection if sample.venue == source]
        held_out = [sample for sample in final if sample.venue == source]
        train_qualified = _enough(earlier, MIN_TRAIN, 20)
        selection_qualified = train_qualified and _enough(tuning, MIN_SELECTION, 10)
        candidates = _candidate_functions(earlier, train_models=train_qualified)
        results = {name: _scores(candidates.get(name), tuning) for name in MODELS}
        eligible = [name for name in MODELS[1:] if selection_qualified and _improves(results[name], results[BASELINE])]
        chosen = min(eligible, key=lambda name: (results[name]["log_loss"], results[name]["brier_score"], name), default=BASELINE)
        report.append({**boundaries, "source": source, "selected": chosen, "train_count": len(earlier),
                       "selection_count": len(tuning), "final_count": len(held_out),
                       "status": "selected_candidate" if chosen != BASELINE else "retained_venue" if selection_qualified else "insufficient_sample",
                       "candidates": [{"model": name, **results[name]} for name in MODELS]})

        refitted = _candidate_functions([*earlier, *tuning], train_models=train_qualified)
        final_model = _scores(refitted[chosen], held_out)
        final_venue = _scores(refitted[BASELINE], held_out)
        final_qualified = _enough(held_out, MIN_FINAL, 10)
        improves = chosen != BASELINE and final_qualified and _improves(final_model, final_venue)
        status = "holdout_improvement" if improves else "insufficient_sample" if not final_qualified else "retained_venue" if chosen == BASELINE else "no_holdout_improvement"
        evaluation.append({"source": source, "status": status, "selected": chosen,
                           "default_forecast": chosen if improves and all(sample.anchor == "scheduled_close" for sample in [*earlier, *tuning, *held_out]) else BASELINE,
                           "final_count": len(held_out), "final_events": len({sample.event for sample in held_out}),
                           "model": final_model, "venue": final_venue,
                           "candidates": [{"model": name, **_scores(refitted.get(name), held_out)} for name in MODELS],
                           "anchor": "scheduled_close" if held_out and all(sample.anchor == "scheduled_close" for sample in held_out) else "retrospective_settlement"})
        selection_predictions.extend((sample, candidates[chosen](sample)) for sample in tuning)
        final_predictions.extend((sample, refitted[chosen](sample)) for sample in held_out)
    return {**boundaries, "by_venue": report}, {"by_venue": evaluation}, selection_predictions, final_predictions


def _paper_clocks(rows: list[dict]) -> dict:
    clocks = {}
    for row in rows:
        if row.get("domain") != "prediction" or row.get("kind") not in {"training_example", "market", "resolution"}:
            continue
        data = row.get("data") or {}
        venue = str(data.get("market_source") or row.get("source") or "")
        key = str(data.get("market_key") or row.get("key") or "")
        observed = _exact_timestamp(row.get("observed_at"))
        opened = _exact_timestamp(data.get("trade_open_at") or data.get("open_time") or data.get("opened_at"))
        closed = _exact_timestamp(data.get("trade_close_at") or data.get("close_time"))
        cutoff = _exact_timestamp(data.get("cutoff_at"))
        verified = bool(data.get("tradable_at_cutoff") is True and cutoff and row["kind"] == "training_example")
        if observed and (verified or opened and closed and opened < closed):
            available = _live_availability(row) or observed
            clocks.setdefault((venue, key), []).append((available, opened, closed, cutoff if verified else None, data.get("url")))
    return clocks


def _http_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value)
        if url.scheme == "https" and url.hostname and not url.username and not url.password:
            return value
    except ValueError:
        return None
    return None


def _simulate(scores: list, clocks: dict, threshold: float) -> dict:
    bankroll, peak, max_drawdown = START_BANKROLL, START_BANKROLL, 0.0
    positions, ledger, skips, used_groups = [], [], Counter(), set()
    staked, profit, wins = 0.0, 0.0, 0

    def settle(through: datetime | None) -> None:
        nonlocal bankroll, peak, max_drawdown, profit, wins
        positions.sort(key=lambda position: (position[0], position[1]["source"], position[1]["key"]))
        while positions and (through is None or positions[0][0] <= through):
            _, trade = positions.pop(0)
            payout = trade["stake"] / trade["entry_price"] if trade["won"] else 0.0
            bankroll += payout
            pnl = payout - trade["stake"]
            profit += pnl
            wins += int(trade["won"])
            equity = bankroll + sum(trade["stake"] for _, trade in positions)
            peak = max(peak, equity)
            max_drawdown = max(max_drawdown, (peak - equity) / peak)
            ledger.append({**trade, "payout": payout, "net_pnl": pnl, "settled_equity": equity})

    for sample, model in sorted(scores, key=lambda entry: (entry[0].cutoff, entry[0].venue, entry[0].key)):
        settle(sample.cutoff)
        provenance = [entry for entry in clocks.get((sample.venue, sample.key), ())
                      if entry[3] == sample.cutoff or (entry[0] <= sample.cutoff and entry[1] and entry[2] and entry[1] <= sample.cutoff < entry[2])]
        if not provenance:
            skips["unknown_trade_window"] += 1
            continue
        side = 1 if model >= sample.probability else 0
        expected, quoted = (model, sample.probability) if side else (1 - model, 1 - sample.probability)
        entry_price = quoted + FEE + SLIPPAGE
        if not 0.02 <= entry_price <= 0.98:
            skips["entry_price_out_of_bounds"] += 1
            continue
        if expected - entry_price < threshold:
            skips["insufficient_net_edge"] += 1
            continue
        if sample.event in used_groups:
            skips["already_simulated_event"] += 1
            continue
        equity = bankroll + sum(position["stake"] for _, position in positions)
        stake = min(bankroll, equity * STAKE_FRACTION)
        if stake <= 0:
            skips["unavailable_cash"] += 1
            continue
        used_groups.add(sample.event)
        bankroll -= stake
        staked += stake
        link = next((entry[4] for entry in provenance if _http_url(entry[4])), None)
        positions.append((sample.known_outcome, {"source": sample.venue, "key": sample.key, "title": sample.title,
                         "url": link, "category": sample.category, "side": "Yes" if side else "No",
                         "entry_at": sample.cutoff.isoformat(), "settled_at": sample.known_outcome.isoformat(),
                         "quote": quoted, "entry_price": entry_price, "stake": stake, "net_edge": expected - entry_price,
                         "won": sample.outcome == side}))
    settle(None)
    return {"evaluated_contracts": len(scores), "positions": len(ledger), "wins": wins, "staked": staked,
            "net_pnl": profit, "ending_bankroll": bankroll, "roi_pct": 100 * profit / staked if staked else None,
            "bankroll_return_pct": 100 * profit / START_BANKROLL, "max_drawdown_pct": 100 * max_drawdown,
            "ledger": ledger, "skips": dict(skips)}


def _paper_report(selection: list, final: list, rows: list[dict]) -> dict:
    assumptions = {"starting_bankroll": START_BANKROLL, "stake_fraction": STAKE_FRACTION, "fee_pp": 100 * FEE,
                   "slippage_pp": 100 * SLIPPAGE, "selection_minimum_positions": MIN_SELECTION_POSITIONS,
                   "entry_fill": "hypothetical quote plus fixed fee and slippage, after documented market-open checks",
                   "drawdown": "realized equity with outstanding stakes carried at cost"}
    clocks = _paper_clocks(rows)
    scenarios = []
    for threshold in THRESHOLDS:
        run = _simulate(selection, clocks, threshold)
        scenarios.append({"threshold_pp": threshold * 100, **{key: value for key, value in run.items() if key != "ledger"}})
    qualified = [run for run in scenarios if run["positions"] >= MIN_SELECTION_POSITIONS and run["net_pnl"] > 0]
    chosen = max(qualified, key=lambda run: (run["roi_pct"], -run["max_drawdown_pct"], run["positions"], run["threshold_pp"]), default=None)
    if not chosen:
        windows = sum(1 for sample, _ in final if (sample.venue, sample.key) in clocks)
        return {"status": "no_qualified_policy", "assumptions": assumptions, "metrics": {}, "ledger": [],
                "diagnostics": {"selection_candidates": scenarios, "final_contracts": len(final), "final_contracts_with_clock_records": windows}}
    out = _simulate(final, clocks, chosen["threshold_pp"] / 100)
    ledger = out.pop("ledger")
    return {"status": "simulated_holdout" if ledger else "no_simulated_fills", "assumptions": assumptions,
            "metrics": {"selected_threshold_pp": chosen["threshold_pp"], **out}, "ledger": ledger[-80:],
            "diagnostics": {"selection_candidates": scenarios, "final_contracts": len(final), "ledger_total": len(ledger)}}


def _horizons(rows: list[dict], samples: list[Example], as_of: datetime) -> list[dict]:
    seen = defaultdict(dict)
    targets = {hours for _, hours in HORIZONS if hours != 24}
    for row in rows:
        if row.get("domain") != "prediction" or row.get("kind") != "training_example":
            continue
        data = row.get("data") or {}
        observed, available = _exact_timestamp(row.get("observed_at")), _exact_timestamp(data.get("available_at"))
        cutoff, resolved = _exact_timestamp(data.get("cutoff_at")), _exact_timestamp(data.get("resolved_at"))
        label = data.get("resolved_yes")
        venue, key = data.get("market_source") or row.get("source"), data.get("market_key") or row.get("key")
        probability = _probability(data.get("probability"))
        if (not all((observed, available, cutoff, resolved, venue, key, data.get("event_key"), data.get("provenance")))
                or not observed <= available <= cutoff < resolved <= as_of or probability is None
                or type(label) not in {bool, int} or label not in {0, 1}):
            continue
        for hours in targets:
            if abs(resolved - cutoff - timedelta(hours=hours)) <= timedelta(minutes=5) and cutoff - observed <= timedelta(hours=max(1, hours / 4)):
                identity = venue, key
                latest = seen[hours].get(identity)
                if latest is None or latest[0] < observed:
                    seen[hours][identity] = observed, probability, int(label), resolved
    daily = {(sample.venue, sample.key): sample for sample in samples}
    output = []
    for label, hours in HORIZONS:
        if hours == 24:
            output.append({"label": label, "horizon_hours": hours, "examples": len(samples),
                           "matched_count": len(samples), "status": "available" if samples else "unavailable"})
            continue
        pairs = [(point, daily[key]) for key, point in seen[hours].items() if key in daily
                 and point[2] == daily[key].outcome and abs(point[3] - daily[key].known_outcome) <= timedelta(minutes=5)]
        qualified = len(pairs) >= MIN_FINAL
        output.append({"label": label, "horizon_hours": hours, "examples": len(seen[hours]), "matched_count": len(pairs),
                       "status": "venue_comparison" if qualified else "insufficient_matched_sample" if seen[hours] else "unavailable",
                       "venue": _metrics([(point[1], point[2]) for point, _ in pairs] if qualified else []),
                       "paired_daily_venue": _metrics([(sample.probability, sample.outcome) for _, sample in pairs] if qualified else []),
                       "method": "Descriptive venue comparison with the same contracts and outcomes at the 24-hour horizon."})
    return output


def _factor_screen(rows: list[dict], train: list[Example], as_of: datetime) -> dict:
    factors, labels = defaultdict(dict), {}
    for row in rows:
        if row.get("domain") != "quantitative" or row.get("kind") not in {"series", "bar"}:
            continue
        data = row.get("data") or {}
        observed, available = _timestamp(row.get("observed_at")), _live_availability(row)
        value = _number(data.get("close", data.get("value")))
        frequency = str(data.get("frequency") or "daily").casefold()
        if (value is None or not observed or not available or not observed <= available <= as_of or frequency not in {"d", "daily", "1d"}
                or data.get("vintage") == "latest_revision" or data.get("previous_price_comparable") is False or data.get("corporate_action_marker")):
            continue
        identity = row.get("source"), data.get("series_key") or row.get("key")
        unit = str(data.get("unit") or "").casefold()
        labels[identity] = data.get("name") or identity[1], unit
        prior = factors[identity].get(observed.date())
        if prior is None or available > prior[0]:
            factors[identity][observed.date()] = available, value
    results = []
    for (source, key), trend in sorted(factors.items(), key=lambda item: (-len(item[1]), str(item[0])))[:45]:
        if len(trend) < 15:
            continue
        name, unit = labels[source, key]
        topics = _topics(str(name))
        if not topics:
            continue
        is_rate = unit in {"percentage points", "percent", "%", "percent of gdp"}
        effective = []
        ordered = sorted(trend.items())
        for (prior_day, (previous_release, previous)), (day, (release, current)) in zip(ordered, ordered[1:]):
            if (day - prior_day).days <= 4 and (is_rate or previous > 0 and current > 0):
                change = current - previous if is_rate else (current / previous - 1) * 100
                effective.append((max(previous_release, release), day, change))
        effective.sort()
        availability = [item[0] for item in effective]
        matched = defaultdict(list)
        for sample in train:
            if not topics.intersection(_topics(sample.title)):
                continue
            index = bisect_right(availability, sample.cutoff) - 1
            if index >= 0:
                released, day, change = effective[index]
                if sample.cutoff - released <= timedelta(days=4) and (sample.cutoff.date() - day).days <= 4:
                    matched[sample.venue].append((change, 100 * (sample.outcome - sample.probability), day, sample.event, sample.outcome))
        for venue, pairs in sorted(matched.items()):
            positives = sum(pair[4] for pair in pairs)
            if len(pairs) < MIN_FACTOR_OBSERVATIONS or len({pair[2] for pair in pairs}) < 12 or len({pair[3] for pair in pairs}) < 20 or min(positives, len(pairs) - positives) < 5:
                continue
            predictor, response = [pair[0] for pair in pairs], [pair[1] for pair in pairs]
            if min(predictor) == max(predictor) or min(response) == max(response):
                continue
            result = statistics.linear_regression(predictor, response)
            results.append({"asset": name, "source": source, "asset_key": key, "market_source": venue,
                            "market_key": None, "topics": sorted(topics), "slope": result.slope,
                            "slope_unit": "residual probability points per one factor percentage point" if is_rate else "residual probability points per 1% factor change",
                            "correlation": statistics.correlation(predictor, response), "n": len(pairs),
                            "factor_days": len({pair[2] for pair in pairs}), "horizon_hours": 24, "status": "exploratory"})
    return {"status": "exploratory" if results else "insufficient_point_in_time_overlap", "rows": results[:20],
            "minimum_observations": MIN_FACTOR_OBSERVATIONS, "minimum_factor_days": 12,
            "method": "Descriptive training-cohort OLS and Pearson correlation of prior available factor changes and venue outcome residuals. Matched by shared topic."}


def _watchlist(rows: list[dict], as_of: datetime, learning: dict | None) -> list[dict]:
    active = {}
    compared = {(item.get("market_source"), str(item.get("market_key"))): item
                for item in (learning or {}).get("prediction", {}).get("forecasts", [])}
    articles = _article_index(rows, as_of)
    for row in rows:
        if row.get("domain") != "prediction" or row.get("kind") not in {"market", "resolution"}:
            continue
        data = row.get("data") or {}
        stamp = _exact_timestamp(row.get("observed_at"))
        available = _live_availability(row) or stamp
        identity = str(data.get("market_source") or row.get("source") or ""), str(data.get("market_key") or row.get("key") or "")
        if stamp and available and stamp <= available <= as_of and all(identity):
            existing = active.get(identity)
            if existing is None or (stamp, row["kind"] == "resolution") > (existing[0], existing[1] == "resolution"):
                active[identity] = stamp, row["kind"], data
    ranked = []
    for (source, key), (stamp, kind, data) in active.items():
        status = str(data.get("status") or "").casefold()
        quote = _probability(data.get("probability", data.get("latest_probability")))
        bid, ask = _probability(data.get("best_bid")), _probability(data.get("best_ask"))
        closes = _exact_timestamp(data.get("predicted_close") or data.get("trade_close_at") or data.get("close_time"))
        outcome = str(data.get("outcome") or "yes").casefold()
        url = _http_url(data.get("url"))
        if (kind == "resolution" or status not in {"active", "open", "trading"} or data.get("closed") or data.get("resolved")
                or data.get("active") is False or not closes or closes <= as_of or as_of - stamp > timedelta(hours=6)
                or not url or outcome != "yes" or quote is None or bid is None or ask is None or not 0 < bid <= quote <= ask < 1
                or ask - bid > 0.10):
            continue
        title = str(data.get("title") or data.get("question") or key)
        _, evidence = _news_features(articles, title, stamp)
        compared_row = compared.get((source, key), {})
        model_probability = _probability(compared_row.get("model_probability")) if (compared_row.get("status") == "model_probability"
            and _exact_timestamp(compared_row.get("observed_at")) == stamp and compared_row.get("venue_probability") == quote) else None
        reasons = ["Provider reported this contract open", "Recent quote and two-sided spread within 10 percentage points", "Recorded close remains in the future"]
        if evidence:
            reasons.append("Related headlines available by the quote timestamp")
        reasons.append("Validated comparable model estimate available" if model_probability is not None else "Venue quote retained")
        ranked.append({"source": source, "key": key, "title": title, "url": url, "category": data.get("category"),
                       "quote": quote, "model_probability": model_probability, "observed_at": stamp.isoformat(),
                       "close_at": closes.isoformat(), "spread_pp": 100 * (ask - bid), "volume_24h": _number(data.get("volume_24h")),
                       "reasons": reasons, "evidence": evidence[:3]})
    ranked.sort(key=lambda item: (-len(item["evidence"]), item["spread_pp"], -datetime.fromisoformat(item["observed_at"]).timestamp(), item["source"], item["key"]))
    return [{"rank": rank, **item} for rank, item in enumerate(ranked[:25], 1)]


def strategy_report(rows: Iterable[dict], as_of: datetime, learning: dict | None = None) -> dict:
    """Evaluate research candidates and paper policies without execution or future information."""
    if as_of.tzinfo is None:
        raise ValueError("as_of requires a timezone")
    records = list(rows)
    samples, rejected = _training_examples(records, as_of)
    train, selection, final, boundaries = _chronological(samples)
    comparison, evaluation, selection_scores, final_scores = _model_report(train, selection, final, boundaries)
    comparison.update(min_train=MIN_TRAIN, min_selection=MIN_SELECTION, min_final=MIN_FINAL)
    return {"status": "evaluated" if any(result["status"] != "insufficient_sample" for result in evaluation["by_venue"]) else "insufficient_sample",
            "as_of": as_of.isoformat(), "training_examples": len(samples), "rejected": dict(rejected),
            "method": "Fixed chronological training, model/threshold selection, and untouched final testing; later events and unavailable outcome labels purged from earlier stages.",
            "horizons": _horizons(records, samples, as_of), "selection": comparison, "evaluation": evaluation,
            "factors": _factor_screen(records, train, as_of), "paper": _paper_report(selection_scores, final_scores, records),
            "watchlist": _watchlist(records, as_of, learning)}
