"""Daily, source-qualified cross-market statistics for the paper research report."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from itertools import combinations, pairwise
from math import atanh, fsum, isfinite, sqrt, tanh
from statistics import mean

from .research_insights import _exact_timestamp, _number

WINDOW_DAYS = 90
ROLLING_WINDOW_DAYS = 30
MIN_CORRELATION = 12
MIN_TRAIN = 20
MIN_HOLDOUT = 8
MAX_SESSION_GAP = 4
MAX_SERIES = 12
MAX_PAIRS = 36
RATE_UNITS = {"%", "percent", "percentage points", "basis points", "bps"}
PRIORITY = ("SP500", "NASDAQCOM", "DCOILWTICO", "DGS10", "DGS2", "VIXCLS", "DFF", "NIKKEI225", "DTWEXBGS", "DEXUSEU")
INTERNAL_SOURCES = {"keyless-us-equity"}
RESTRICTED_DISTRIBUTION = {"private_internal_only", "exchange_license_review", "review_provider_terms", "provider_terms_apply"}


@dataclass(frozen=True)
class Point:
    day: date
    start_clock: datetime
    observed: datetime
    known: datetime
    value: float
    comparable: bool


@dataclass(frozen=True)
class Change:
    start: date
    end: date
    start_clock: datetime
    known: datetime
    value: float


def _timestamp(value):
    return _exact_timestamp(value) if value is not None else None


def _date(value):
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _observation(row, data, now):
    original = row.get("observed_at")
    observed = _timestamp(original)
    day = _date(data.get("session_date")) or (observed.date() if observed else _date(original))
    if day is None or day > now.date():
        return None, "invalid_or_future_date"
    day_start = datetime.combine(day, time.min, timezone.utc)
    observed = observed or day_start
    clocks = [clock for clock in (row.get("first_seen_at"), row.get("last_seen_at"),
              row.get("available_at"), data.get("available_at")) if clock is not None]
    parsed = [_timestamp(clock) for clock in clocks]
    if not parsed or any(clock is None for clock in parsed):
        return None, "unverified_availability"
    known = max(parsed)
    if not observed <= known <= now:
        return None, "not_available_at_cutoff"
    kind = row.get("kind")
    adjusted = _number(data.get("adjusted_close")) if kind == "bar" else None
    value = adjusted if adjusted is not None else _number(data.get("close") if kind == "bar" else data.get("value"))
    if value is None or not isfinite(value):
        return None, "invalid_value"
    unit = str(data.get("unit") or data.get("currency") or "")
    rate = unit.casefold() in RATE_UNITS or str(data.get("sector") or "").casefold() == "rates"
    basis = "adjusted_close" if adjusted is not None else "unadjusted_close" if kind == "bar" else "observed_level"
    basis_label = "percentage_point_change" if rate else "percent_return"
    # Provider daily reports commonly normalize date-only observations to UTC midnight.
    day_precision = (data.get("time_precision") == "day" or row.get("source") == "fred" or observed.time() == time.min)
    # For unknown venue timezones, use the earliest UTC boundary any local day could have.
    earliest = day_start if row.get("source") == "fred" else day_start - timedelta(hours=14)
    exact_start = earliest if day_precision else observed
    comparable = (data.get("previous_price_comparable") is not False and not data.get("corporate_action_marker"))
    point = Point(day, exact_start, observed, known, value, comparable)
    return (unit or None, basis, basis_label, point), None


def _series(rows, now):
    inputs, excluded = defaultdict(dict), Counter()
    seen = set()
    for row in rows:
        if not isinstance(row, Mapping) or not isinstance(row.get("data"), Mapping):
            excluded["invalid_row"] += 1
            continue
        data = row["data"]
        source, key = row.get("source"), row.get("key")
        if not isinstance(source, str) or not isinstance(key, str) or not source or not key:
            excluded["invalid_identity"] += 1
            continue
        if source in INTERNAL_SOURCES:
            excluded["internal_source"] += 1
            continue
        if str(data.get("distribution") or "") in RESTRICTED_DISTRIBUTION:
            excluded["restricted_distribution"] += 1
            continue
        if row.get("kind") != "bar" and str(data.get("frequency") or "").casefold() not in {"daily", "day", "d"}:
            excluded["not_daily"] += 1
            continue
        seen.add((source, key))
        result, error = _observation(row, data, now)
        if error:
            excluded[error] += 1
            continue
        unit, basis, transform, point = result
        versions = inputs[source, key, unit, basis, transform]
        current = versions.get(point.day)
        rank = (point.known, point.observed)
        if current is None or rank > current[0]:
            versions[point.day] = (rank, point, data)
        elif rank == current[0] and (current[1] is None or current[1] != point):
            versions[point.day] = (rank, None, {})
    selected = {}
    for (source, key, unit, basis, transform), versions in inputs.items():
        valid = [(point, data) for _, point, data in versions.values() if point is not None]
        excluded["conflicting_observations"] += len(versions) - len(valid)
        if not valid:
            continue
        last, data = max(valid, key=lambda pair: pair[0].day)
        url = data.get("url")
        series = {"source": source, "key": key, "name": data.get("name") or key, "sector": data.get("sector"),
                  "region": data.get("region"), "url": url if isinstance(url, str) and url.startswith("https://") else None,
                  "unit": unit, "basis": basis, "transform": transform, "latest": last,
                  "points": {point.day: point for point, _ in valid},
                  "breaks": sorted(point.day for point, _ in valid if not point.comparable)}
        priority = (last.day, basis == "adjusted_close", len(valid), unit or "")
        if (source, key) not in selected or priority > selected[source, key][0]:
            selected[source, key] = (priority, series)
    return [entry[1] for _, entry in sorted(selected.items())], len(seen), dict(excluded)


def _move(series, first, last):
    if not 0 < (last - first).days <= MAX_SESSION_GAP:
        return None
    breaks = series["breaks"]
    if bisect_right(breaks, first) != bisect_right(breaks, last):
        return None
    begin, end = series["points"][first], series["points"][last]
    rate = series["transform"] == "percentage_point_change"
    if rate:
        value = end.value - begin.value
        if (series["unit"] or "").casefold() in {"basis points", "bps"}:
            value /= 100
    elif begin.value > 0 and end.value > 0:
        value = (end.value / begin.value - 1) * 100
    else:
        return None
    return Change(first, last, begin.start_clock, max(begin.known, end.known), value) if isfinite(value) else None


def _pearson(points):
    if len(points) < MIN_CORRELATION:
        return None
    x, y = zip(*points)
    x_avg, y_avg = mean(x), mean(y)
    dx, dy = [v - x_avg for v in x], [v - y_avg for v in y]
    scales = max(map(abs, dx)), max(map(abs, dy))
    if not all(scales):
        return None
    dx, dy = [v / scales[0] for v in dx], [v / scales[1] for v in dy]
    ratio = fsum(a * b for a, b in zip(dx, dy)) / sqrt(fsum(a * a for a in dx) * fsum(b * b for b in dy))
    return max(-1.0, min(1.0, ratio))


def _correlation(points):
    n = len(points)
    r = _pearson(points)
    interval = None
    if r is not None:
        fisher = atanh(max(-0.999999, min(0.999999, r)))
        margin = 1.959964 / sqrt(n - 3)
        interval = [min(r, tanh(fisher - margin)), max(r, tanh(fisher + margin))]
    return {"n": n, "pearson_r": r, "ci_95": interval}


def _wilson(hits, n):
    z = 1.959964
    accuracy = hits / n
    denominator = 1 + z * z / n
    center = (accuracy + z * z / (2 * n)) / denominator
    width = z * sqrt(accuracy * (1 - accuracy) / n + z * z / (4 * n * n)) / denominator
    return [max(0.0, center - width), min(1.0, center + width)]


def _validate(rows, point_in_time):
    directional = [row for row in rows if row[1].value != 0]
    split = min(max(MIN_TRAIN, len(directional) * 7 // 10), len(directional))
    train, test = directional[:split], directional[split:]
    if test and point_in_time:
        first_test = test[0][1].start_clock
        train = [(x, y) for x, y in train if y.known <= first_test]
    result = {"status": "insufficient_sample", "train_n": len(train), "holdout_n": len(test),
              "accuracy": None, "baseline_accuracy": None, "accuracy_ci_95": None,
              "flat_target_n": len(rows) - len(directional),
              "holdout_start": test[0][1].end.isoformat() if test else None}
    if len(train) < MIN_TRAIN or len(test) < MIN_HOLDOUT:
        return result
    predictor = [left.value for left, _ in train]
    target = [right.value for _, right in train]
    if min(predictor) == max(predictor) or not (min(target) < 0 < max(target)):
        return {**result, "status": "constant_training_signal_or_direction"}
    x_avg, y_avg = mean(predictor), mean(target)
    x_scale, y_scale = max(map(abs, predictor)), max(map(abs, target))
    centered_x = [(value - x_avg) / x_scale for value in predictor]
    centered_y = [(value - y_avg) / y_scale for value in target]
    slope = fsum(x * y for x, y in zip(centered_x, centered_y)) / fsum(x * x for x in centered_x)
    majority = sum(value > 0 for value in target) * 2 >= len(target)
    hits = sum((y_avg / y_scale + slope * ((x.value - x_avg) / x_scale) > 0) == (y.value > 0) for x, y in test)
    baseline = sum(majority == (y.value > 0) for _, y in test)
    return {**result, "status": "evaluated", "accuracy": hits / len(test), "baseline_accuracy": baseline / len(test),
            "accuracy_ci_95": _wilson(hits, len(test))}


def _lagged(rows, index):
    pairs = [(before[index], after[1 - index]) for before, after in pairwise(rows)
             if before[index].end == after[1 - index].start]
    qualified = [(x, y) for x, y in pairs if x.known <= y.start_clock]
    return {"lag_sessions": 1,
            "point_in_time": {**_correlation([(x.value, y.value) for x, y in qualified]),
                              "validation": _validate(qualified, True)},
            "retrospective_date_alignment": {**_correlation([(x.value, y.value) for x, y in pairs]),
                                             "validation": _validate(pairs, False)}}


def _pair(left, right, today):
    common = sorted(left["points"].keys() & right["points"].keys())
    rows = []
    for previous, day in pairwise(common):
        if day < today - timedelta(days=WINDOW_DAYS - 1):
            continue
        a, b = _move(left, previous, day), _move(right, previous, day)
        if a is not None and b is not None:
            rows.append((a, b))
    if not rows:
        return None
    values = [(a.value, b.value) for a, b in rows]
    rolling = []
    last = rows[-1][0].end
    for week in reversed(range(8)):
        edge = last - timedelta(days=week * 7)
        start = edge - timedelta(days=ROLLING_WINDOW_DAYS - 1)
        moment = _correlation([(a.value, b.value) for a, b in rows if start <= a.end <= edge])
        rolling.append({"date": edge.isoformat(), **moment})
    return {"left": left["key"], "right": right["key"], "left_source": left["source"], "right_source": right["source"],
            "left_name": left["name"], "right_name": right["name"], "left_transform": left["transform"],
            "right_transform": right["transform"], "window_days": WINDOW_DAYS,
            "start": rows[0][0].end.isoformat(), "end": last.isoformat(), **_correlation(values),
            "rolling_window_days": ROLLING_WINDOW_DAYS, "rolling": rolling,
            "lagged": {"left_leads_right": _lagged(rows, 0), "right_leads_left": _lagged(rows, 1)}}


def _daily(series, today):
    point = series["latest"]
    dates = sorted(series["points"])
    change = _move(series, dates[-2], dates[-1]) if len(dates) > 1 else None
    return {**{k: series[k] for k in ("source", "key", "name", "unit", "basis", "sector", "region", "url")},
            "date": point.day.isoformat(), "value": point.value, "change": change.value if change else None,
            "change_unit": "percentage points" if series["transform"] == "percentage_point_change" else "percent",
            "available_at": point.known.isoformat(), "fresh": (today - point.day).days <= MAX_SESSION_GAP,
            "history_points": len(dates), "history_start": dates[0].isoformat()}


def _priority(series):
    key = series["key"]
    theme = PRIORITY.index(key) if key in PRIORITY else len(PRIORITY)
    return theme, -len(series["points"]), series["source"], key


def distinct_market_pairs(pairs):
    """Treat the same series IDs from alternative providers as one market pair."""
    unique = {}
    for pair in pairs:
        left, right = pair["left"], pair["right"]
        if left == right:
            continue
        key = tuple(sorted((left, right)))
        previous = unique.get(key)
        if previous is None or pair["end"] > previous["end"]:
            unique[key] = pair
    return list(unique.values())


def correlation_report(quantitative, as_of):
    """Align completed daily sessions and separate revised history from timed validation."""
    now = _timestamp(as_of)
    if now is None:
        raise ValueError("correlation as_of requires a timezone-aware timestamp")
    today = now.date()
    series, seen, excluded = _series(quantitative, now)
    energy_aliases = {"DCOILWTICO", "DCOILBRENTEU", "DHHNGSP"}
    preferred_energy = {}
    for row in series:
        if row["key"] in energy_aliases:
            previous = preferred_energy.get(row["key"])
            if previous is None or row["latest"].day > previous["latest"].day:
                preferred_energy[row["key"]] = row
    series = [row for row in series if row["key"] not in energy_aliases] + list(preferred_energy.values())
    series.sort(key=_priority)
    latest = [_daily(row, today) for row in series[:MAX_SERIES]]
    pair_rows = [_pair(a, b, today) for a, b in combinations(series[:MAX_SERIES], 2)]
    pairs = distinct_market_pairs(row for row in pair_rows if row and row["n"] >= MIN_CORRELATION)
    pairs.sort(key=lambda row: (row["pearson_r"] is None, -(abs(row["pearson_r"]) if row["pearson_r"] is not None else 0),
                                row["left"], row["right"]))
    return {"as_of": now.isoformat(), "status": "ready" if any(row["pearson_r"] is not None for row in pairs) else "insufficient_sample",
            "correlations": pairs[:MAX_PAIRS], "pairs_examined": len(pair_rows), "pairs_with_samples": len(pairs),
            "pair_display_limit": MAX_PAIRS,
            "minimum_aligned_sessions": MIN_CORRELATION,
            "daily": {"date": today.isoformat(), "series_seen": seen, "series_usable": len(series),
                      "latest": latest, "coverage": [{"source": source, "series": n} for source, n in
                      sorted(Counter(row["source"] for row in series).items())],
                      "excluded": excluded, "display_limit": MAX_SERIES},
            "method": "Pearson on same-interval daily percent returns or rate changes in percentage points; "
                      "intervals over four days are omitted. Rolling points use the trailing 30 calendar days. "
                      "Lagged comparisons use consecutive aligned intervals. Point-in-time validation requires the signal "
                      "by the next interval start and training outcomes available by the first holdout clock. Date-aligned revised "
                      "history is descriptive. Directional accuracy omits flat target moves and compares an earlier-sample "
                      "linear fit with its majority direction. "
                      "Fisher and Wilson 95% intervals assume independent samples and do not adjust for multiple comparisons. "
                      "These associations do not demonstrate causation."}
