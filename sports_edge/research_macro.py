"""Bounded one-period macro comparisons on country reference series."""

from __future__ import annotations

import calendar
import math
import statistics
from datetime import date, datetime
from typing import Iterable

from .research_country import INDICATORS, _index_points


COUNTRIES = ("UKR", "POL", "ROU", "MDA", "CZE", "DEU", "GBR", "USA", "CAN", "CHN", "JPN", "IND", "BRA", "ZAF", "AUS", "EMU")
METRICS = (
    ("NY.GDP.MKTP.KD.ZG", "annual"), ("FP.CPI.TOTL.ZG", "annual"), ("POLICY.RATE", "monthly"),
    ("NV.AGR.TOTL.KD.ZG", "annual"), ("NV.IND.TOTL.KD.ZG", "annual"),
    ("NV.IND.MANF.KD.ZG", "annual"), ("NV.SRV.TOTL.KD.ZG", "annual"),
    ("NBU.UAH.LOANS.NFC", "monthly"), ("NBU.UAH.DEPOSITS.NFC", "monthly"),
)
WINDOW = {"annual": 5, "monthly": 6}
MINIMUM = {"annual": 12, "monthly": 24}
MIN_HOLDOUT = {"annual": 4, "monthly": 6}
PERSISTENCE = "persistence"
SHRINKAGE = "trailing_mean_shrinkage"


def _scoped_rows(rows: Iterable[dict], countries):
    indicators = {indicator for indicator, _ in METRICS}
    for row in rows:
        data = row.get("data")
        if not isinstance(data, dict) or data.get("country") not in countries:
            continue
        indicator = data.get("indicator_id") or str(data.get("series_key") or row.get("key") or "").partition(":")[2]
        if indicator in indicators:
            yield row


def _completed_months(series: dict, indicator: str, today: date) -> dict:
    observed = dict(series.get((indicator, "monthly"), {}))
    for stamp, point in series.get((indicator, "daily"), {}).items():
        day = date.fromisoformat(stamp)
        if day.day == calendar.monthrange(day.year, day.month)[1]:
            observed[stamp] = {**point, "period": day.strftime("%Y-%m"), "time_precision": "month"}
    first_day = today.replace(day=1).isoformat()
    return {stamp: point for stamp, point in observed.items() if stamp < first_day}


def _ordinal(period: str, frequency: str) -> int:
    if frequency == "annual":
        return int(period)
    year, month = map(int, period.split("-"))
    return year * 12 + month - 1


def _next_period(period: str, frequency: str) -> str:
    successor = _ordinal(period, frequency) + 1
    if frequency == "annual":
        return str(successor)
    year, month = divmod(successor, 12)
    return f"{year:04d}-{month + 1:02d}"


def _consecutive_tail(observations: dict, frequency: str) -> list[dict]:
    series = []
    newest = None
    for stamp in sorted(observations, reverse=True):
        point = observations[stamp]
        ordinal = _ordinal(point["period"], frequency)
        if newest is not None and ordinal != newest - 1:
            break
        series.append(point)
        newest = ordinal
    return list(reversed(series))


def _predictions(history: list[float], window: int) -> tuple[float, float]:
    latest = history[-1]
    return latest, 0.75 * latest + 0.25 * statistics.mean(history[-window:])


def _mean_error(errors: list[float]) -> float:
    return statistics.mean(abs(error) for error in errors)


def _evaluate(series: list[dict], frequency: str, *, stale: bool = False) -> dict:
    sample_count = len(series)
    metadata = {"sample_count": sample_count, "status": "insufficient_sample", "selection_count": 0, "holdout_count": 0,
                "model": None, "forecast": None, "lower": None, "upper": None, "baseline_mae": None, "model_mae": None}
    if stale:
        return {**metadata, "status": "stale_reference"}
    if sample_count < MINIMUM[frequency]:
        return metadata
    values = [point["value"] for point in series]
    window = WINDOW[frequency]
    final_start = sample_count - max(MIN_HOLDOUT[frequency], sample_count // 4)
    earlier, final = ([], []), ([], [])
    for index in range(window, sample_count):
        errors = earlier if index < final_start else final
        for bucket, prediction in zip(errors, _predictions(values[index - window:index], window)):
            bucket.append(values[index] - prediction)
    chosen = int(_mean_error(earlier[1]) < _mean_error(earlier[0]))
    forecast = _predictions(values, window)[chosen]
    absolute_errors = sorted(abs(error) for error in earlier[chosen])
    radius = absolute_errors[math.ceil(0.8 * len(absolute_errors)) - 1]
    return {**metadata, "status": "evaluated", "model": (PERSISTENCE, SHRINKAGE)[chosen], "forecast": forecast,
            "lower": forecast - radius, "upper": forecast + radius, "baseline_mae": _mean_error(final[0]),
            "model_mae": _mean_error(final[chosen]), "shrinkage_mae": _mean_error(final[1]),
            "selection_count": len(earlier[0]), "holdout_count": len(final[0]), "holdout_start": series[final_start]["period"],
            "holdout_end": series[-1]["period"]}


def macro_forecasts(country_rows: Iterable[dict], as_of: datetime | date, *, focus=()) -> dict:
    """Select on earlier origins, evaluate on later origins, and report a one-period forecast."""
    today = as_of.date() if isinstance(as_of, datetime) else as_of
    codes = tuple(dict.fromkeys((*COUNTRIES, *focus)))
    indexed, countries = _index_points(_scoped_rows(country_rows, set(codes)), today)
    results = []
    for code in codes:
        if code not in indexed:
            continue
        values = indexed[code]
        for indicator, frequency in METRICS:
            if frequency == "monthly":
                observations = _completed_months(values, indicator, today)
            else:
                observations = {stamp: point for stamp, point in values.get((indicator, frequency), {}).items()
                                if int(point["period"]) < today.year}
            series = _consecutive_tail(observations, frequency)
            if not series:
                continue
            last = series[-1]
            label, _, unit, _, _ = INDICATORS[indicator]
            next_period = _next_period(last["period"], frequency)
            current_period = today.strftime("%Y" if frequency == "annual" else "%Y-%m")
            results.append({"country": code, "country_name": countries[code].get("name") or code, "indicator": indicator,
                            "label": label, "frequency": frequency, "unit": unit, "last_period": last["period"],
                            "last_value": last["value"], "next_period": next_period,
                            "reference_url": last["url"], "vintage": last["vintage"],
                            **_evaluate(series, frequency, stale=next_period < current_period)})
    ready = any(result["status"] == "evaluated" for result in results)
    return {"status": "evaluated" if ready else "insufficient_sample" if results else "no_data",
            "method": ("Rolling-origin comparison of persistence and fixed 25% shrinkage toward a trailing mean. Earlier errors select "
                       "the rule. A separate final chronological block measures MAE. Ranges use the 80th percentile of earlier absolute "
                       "errors. Only consecutive completed periods qualify. Annual comparisons are retrospective and use the latest World Bank revisions. "
                       "Historical first-release vintages are unavailable in this dataset."),
            "rows": results}
