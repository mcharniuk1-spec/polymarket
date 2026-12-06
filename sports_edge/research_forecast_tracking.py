"""Store point-in-time paper forecasts and score official outcomes after publication."""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from .research_insights import _timestamp
from .research_learning import _metrics, _probability

MONITOR_LIMIT = 1800
MIN_SCORED = 30
MIN_EVENT_GROUPS = 20
MAX_WINDOW_DAYS = 60


def due_forecasts(previous, as_of):
    """Reuse the fixed read budget for forecasts whose scheduled close passed."""
    due = []
    for row in previous:
        close = _timestamp(row.get("close_at"))
        if row.get("resolved_at") is None and close and close <= as_of:
            due.append({"source": row["source"], "key": row["key"], "status": "open", "close_at": close.isoformat()})
    return due


def track_forecasts(previous, decisions, resolutions, as_of):
    """Capture the first forecast 24–30 hours before scheduled close, without replacing it later."""
    retained = {}
    cutoff = as_of - timedelta(days=MAX_WINDOW_DAYS)
    for row in previous:
        past = _timestamp(row.get("forecast_at"))
        if past and cutoff <= past <= as_of:
            retained.setdefault((row["source"], row["key"]), row)

    for decision in decisions:
        key = (decision["source"], decision["key"])
        close = _timestamp(decision.get("close_at"))
        independent = decision.get("independent_forecast") or {}
        probability = _probability(independent.get("probability"))
        if key in retained or close is None or probability is None:
            continue
        if not timedelta(hours=24) <= close - as_of <= timedelta(hours=30):
            continue
        venue = decision.get("venue_reference") or {}
        venue_clock = _timestamp(venue.get("observed_at"))
        venue_probability = _probability(venue.get("probability")) if venue_clock and as_of - timedelta(hours=2) <= venue_clock <= as_of else None
        retained[key] = {"source": key[0], "key": key[1], "category": decision["category"],
                         "forecast_at": as_of.isoformat(), "close_at": close.isoformat(), "probability": probability,
                         "venue_probability": venue_probability, "model": independent.get("model"),
                         "event_key": str(decision.get("event_key") or key[1])}

    results = defaultdict(list)
    for row in resolutions:
        resolved = _timestamp(row.get("resolved_at"))
        label = {"yes": 1, "no": 0}.get(str(row.get("outcome")).lower())
        if resolved and resolved <= as_of and label is not None and row.get("evidence_url"):
            results[row["source"], row["key"]].append((resolved, label))

    for identity, row in retained.items():
        if row.get("resolved_at") is not None:
            continue
        past = _timestamp(row["forecast_at"])
        outcomes = [(stamp, label) for stamp, label in results[identity] if stamp > past]
        if len({label for _, label in outcomes}) == 1:
            stamp, label = min(outcomes)
            retained[identity] = {**row, "outcome": label, "resolved_at": stamp.isoformat()}

    # Keep the latest fixed-size window when provider catalog activity exceeds the bound.
    rows = sorted(retained.values(), key=lambda row: (row["forecast_at"], row["source"], row["key"]), reverse=True)
    overflow = max(0, len(rows) - MONITOR_LIMIT)
    rows = rows[:MONITOR_LIMIT]
    scored = [row for row in rows if row.get("resolved_at") is not None]
    common = [row for row in scored if row.get("venue_probability") is not None]
    event_groups = {(row["source"], row.get("event_key") or row["key"]) for row in common}
    result = {
        "status": "measured" if len(common) >= MIN_SCORED and len(event_groups) >= MIN_EVENT_GROUPS else "insufficient_sample",
        "captured": len(rows), "awaiting_resolution": len(rows) - len(scored), "scored_count": len(scored),
        "common_quote_count": len(common), "minimum": MIN_SCORED, "common_event_groups": len(event_groups),
        "minimum_event_groups": MIN_EVENT_GROUPS,
        "forecast": _metrics([(row["probability"], row["outcome"]) for row in scored]),
        "neutral": _metrics([(0.5, row["outcome"]) for row in scored]),
        "forecast_common": _metrics([(row["probability"], row["outcome"]) for row in common]),
        "venue": _metrics([(row["venue_probability"], row["outcome"]) for row in common]),
        "dropped_over_limit": overflow, "retention_days": MAX_WINDOW_DAYS,
        "method": "First saved forecast 24–30 hours before scheduled close; official final outcomes; quote comparison on the same contracts.",
    }
    return rows, result
