"""Produce independently verifiable research summaries for the separate history dashboard."""

from __future__ import annotations

import argparse
import gzip
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean

from . import research_store as store
from .research_insights import _timestamp
from .research_learning import learning_payload


def _minute_rows(root: Path):
    for path in sorted(root.glob("prediction/*/*/*.jsonl.gz")):
        with gzip.open(path, "rt", encoding="utf-8") as file:
            for line in file:
                yield json.loads(line)


def minute_validation(rows) -> dict:
    """Compare a fitted change model to persistence, with exact consecutive candles."""
    groups = defaultdict(dict)
    rejected = defaultdict(set)
    delayed = defaultdict(set)
    conflicted = set()
    minute = timedelta(minutes=1)
    for row in rows:
        data = row.get("data") or {}
        if row.get("kind") != "odds":
            continue
        venue = str(data.get("market_source") or data.get("venue") or "").lower()
        market = data.get("market_key")
        stamp = _timestamp(row.get("observed_at"))
        basis = data.get("price_basis") or data.get("basis")
        value = data.get("probability")
        if (venue not in {"kalshi", "polymarket"} or not market or not basis or not stamp
                or type(value) not in {int, float} or not 0 <= value <= 1):
            continue
        if data.get("resolution_seconds") != 60:
            rejected[venue].add((market,stamp,data.get("outcome")))
            continue
        if stamp.second or stamp.microsecond:
            continue
        available = _timestamp(data.get("available_at"))
        if not available or not stamp <= available <= stamp + minute:
            delayed[venue].add((market,stamp,data.get("outcome")))
            continue
        group = (venue, str(basis), market, data.get("outcome"))
        points = groups[group]
        if stamp in points and points[stamp] != value:
            conflicted.add((group, stamp))
        points[stamp] = value

    for group, stamp in conflicted:
        groups[group].pop(stamp, None)
    datasets = defaultdict(list)
    for group, points in groups.items():
        venue, basis, market, _ = group
        for stamp, value in sorted(points.items()):
            previous, following = points.get(stamp - minute), points.get(stamp + minute)
            if previous is not None and following is not None:
                datasets[(venue, basis)].append((stamp, market, previous, value, following))

    output = []
    for (venue, basis), dataset in sorted(datasets.items()):
        times = sorted({row[0] for row in dataset})
        cutoff = times[min(len(times) - 1, (len(times) * 3) // 4)]
        train = [row for row in dataset if row[0] + minute < cutoff]
        holdout = [row for row in dataset if row[0] >= cutoff]
        training_markets = len({row[1] for row in train})
        holdout_markets = len({row[1] for row in holdout})
        ready = len(train) >= 120 and len(holdout) >= 30 and min(training_markets, holdout_markets) >= 2
        result = {"venue": venue, "basis": basis, "train_count": len(train), "holdout_count": len(holdout),
                  "train_markets": training_markets, "holdout_markets": holdout_markets,
                  "cutoff": cutoff.isoformat(), "status": "evaluated" if ready else "insufficient_sample"}
        if ready:
            products = sum((last - prior) * (following - last) for _, _, prior, last, following in train)
            squared = sum((last - prior) ** 2 for _, _, prior, last, _ in train)
            coefficient = max(-1, min(1, products / (squared + 0.001)))
            predicted = [min(1, max(0, last + coefficient * (last - prior)))
                         for _, _, prior, last, _ in holdout]
            result.update({
                "coefficient": coefficient,
                "model_mae_pp": 100 * mean(abs(estimate - row[4]) for estimate, row in zip(predicted, holdout)),
                "baseline_mae_pp": 100 * mean(abs(last - following) for _, _, _, last, following in holdout),
                "flat_baseline_observations": sum(last == following for _, _, _, last, following in holdout),
            })
        output.append(result)
    return {"rows": output, "unverified_frequency_rows": {venue: len(rows) for venue, rows in rejected.items()},
            "unverified_availability_rows": {venue: len(rows) for venue, rows in delayed.items()},
            "method": "Three consecutive verified 60-second closes form a sample. A forecast is issued one minute after the input timestamp. An earlier block fits one damped AR change coefficient. Boundary-crossing targets are purged. The final block compares absolute error with unchanged price by venue and quote basis. Observations of one contract are dependent."}


def _model_snapshot(now):
    from .research_country import _index_points, major_economies
    from .research_cycle import _prospective
    from .research_macro import macro_forecasts

    with store.connection(read_only=True) as conn:
        conn.execute("set transaction read only")
        rows = list(store.analysis_rows(conn))
        payload = learning_payload(rows, as_of=now)
        prospective = _prospective(conn)
        country_rows = list(store.report_country_rows(conn))
        indexed, metadata = _index_points(country_rows, now.date())
        major = major_economies(indexed, metadata, now.date())
        macro = macro_forecasts(country_rows, now, focus=(row["code"] for row in major["rows"]))
    prediction = payload.get("prediction", {})
    validation = prediction.get("validation", {})
    recent_forecasts = [row for row in prediction.get("forecasts", ())
                        if (stamp := _timestamp(row.get("observed_at"))) and now - timedelta(hours=6) <= stamp <= now]
    evaluated = [row for row in macro.get("rows", ()) if row.get("status") == "evaluated"]
    return {
        "as_of": now.isoformat(),
        "settlement": {key: validation.get(key) for key in ("status", "train_count", "holdout_count", "scored_count",
                         "purged_count", "model", "venue", "cutoff_at", "by_venue")},
        "equity": payload.get("quantitative", {}).get("validation", {}),
        "macro": {"series": len(evaluated), "countries": len({row["country"] for row in evaluated}),
                  "holdout_count": sum(row["holdout_count"] for row in evaluated),
                  "improved_series": sum(row["model_mae"] < row["baseline_mae"] for row in evaluated)},
        "news": {key: prediction.get("news_addon", {}).get(key) for key in ("status", "matched_holdout_contracts",
                 "holdout_count", "minimum_matched_holdout")},
        "prospective": {key: prospective.get(key) for key in ("status", "eligible", "minimum")},
        "fresh_paper_forecasts": len(recent_forecasts),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minute-archive", type=Path)
    parser.add_argument("--base-models", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.base_models is None:
        payload = _model_snapshot(datetime.now(timezone.utc))
    else:
        payload = json.loads(args.base_models.read_text(encoding="utf-8"))
    if args.minute_archive:
        payload["intraday"] = minute_validation(_minute_rows(args.minute_archive))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
