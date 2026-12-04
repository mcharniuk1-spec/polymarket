"""Train research models, retain paper forecasts and run bounded evidence reviews."""

from __future__ import annotations

import argparse
import json
import math
import os
from datetime import datetime, timezone

from . import research_store as store
from .research_assistant import AssistantUnavailable, accepted_reviews, evidence, request_review


EVALUATION_SOURCE = "research-learning"
FORECAST_SOURCE = "research-forecast"
REVIEW_SOURCE = "research-assistant"


def _record(source, kind, key, time, data):
    return {"domain": "prediction", "source": source, "kind": kind, "key": key,
            "observed_at": time.isoformat(), "data": data}


def _now():
    return datetime.now(timezone.utc)


def _prospective(conn):
    rows = conn.execute("""
        with resolved as (
            select distinct on (key) key, observed_at, data
            from prediction_research.observations where source='kalshi-resolved' and kind='resolution'
            order by key, observed_at desc
        )
        select predictions.data->>'model', (predictions.data->>'probability')::double precision,
               (predictions.data->>'venue_probability')::double precision,
               (resolved.data->>'resolved_outcome' = 'Yes')::int,
               coalesce(predictions.data->>'status','')
        from resolved cross join lateral (
            select data from prediction_research.observations as f
            where f.source=%s and f.kind='paper_forecast' and f.key='kalshi:' || resolved.key
              and f.data->>'outcome'='Yes'
              and f.observed_at between resolved.observed_at - interval '30 hours' and resolved.observed_at - interval '24 hours'
              and f.first_seen_at <= resolved.observed_at - interval '24 hours'
              and (f.data->>'observed_at')::timestamptz between resolved.observed_at - interval '30 hours' and f.observed_at
            order by f.observed_at desc limit 1
        ) as predictions
    """, (FORECAST_SOURCE,)).fetchall()
    count = len(rows)
    models = sorted({row[0] for row in rows})

    def scores(records, index):
        n = len(records)
        if n < 30:
            return {"n": n, "brier": None, "log_loss": None}
        p = [(row[index], row[3]) for row in records]
        return {"n": n, "brier": sum((prob - y) ** 2 for prob, y in p) / n,
                "log_loss": -sum(math.log(max(1e-6, min(1 - 1e-6, prob if y else 1 - prob))) for prob, y in p) / n}

    adopted = [row for row in rows if row[1] != row[2]]
    return {"status": "qualified" if count >= 30 else "insufficient_sample", "eligible": count,
            "eligible_model_adjustments": len(adopted), "minimum": 30,
            "forecast": scores(rows, 1), "venue": scores(rows, 2), "adjusted_forecasts": scores(adopted, 1),
            "models": [{"model": name, **scores([row for row in rows if row[0] == name], 1)} for name in models]}


def _news_coverage(conn, as_of):
    records = conn.execute("""
        select to_char(observed_at at time zone 'UTC','YYYY-MM-DD'), count(distinct coalesce(data->>'url', key)), count(distinct source)
        from news_research.observations where kind='article' and observed_at >= date_trunc('year',%s::timestamptz)
          and observed_at <= %s group by 1 order by 1
    """, (as_of, as_of)).fetchall()
    monthly = {}
    for day, articles, _ in records:
        item = monthly.setdefault(day[:7], {"month": day[:7], "days": 0, "articles": 0})
        item["days"] += 1
        item["articles"] += articles
    return {"as_of": as_of.isoformat(), "months": list(monthly.values()),
            "current_month_days": [{"date": day, "articles": articles, "sources": sources}
                                   for day, articles, sources in records if day.startswith(as_of.strftime('%Y-%m'))]}


def _forecast_rows(payload, now):
    from datetime import timedelta
    from .research_assistant import _timestamp

    for forecast in payload.get("prediction", {}).get("forecasts", []):
        quote_time = _timestamp(forecast.get("observed_at"))
        if quote_time is None or not now - timedelta(hours=6) <= quote_time <= now:
            continue
        venue, probability = forecast.get("venue_probability"), forecast.get("probability")
        source, key = forecast.get("market_source"), forecast.get("market_key")
        if not source or not key or any(not isinstance(p, (int, float)) or isinstance(p, bool) or not 0 <= p <= 1 for p in (venue, probability)):
            continue
        yield _record(FORECAST_SOURCE, "paper_forecast", f"{source}:{key}", now, forecast)


def train() -> dict:
    from .research_learning import learning_payload

    with store.connection() as conn:
        conn.execute("select pg_advisory_xact_lock(hashtext('polymarket-learning-snapshot'))")
        as_of = _now()
        rows = list(store.analysis_rows(conn))
        payload = learning_payload(rows, as_of=as_of)
        payload.update(generated_at=as_of.isoformat(), prospective=_prospective(conn), news_coverage=_news_coverage(conn, as_of))
        last_forecasts = conn.execute("""
            select distinct on (key) key, data
            from prediction_research.observations where source=%s and kind='paper_forecast'
              and observed_at >= %s::timestamptz - interval '12 hours'
            order by key, observed_at desc
        """, (FORECAST_SOURCE, as_of))
        compared = ("observed_at", "model", "probability", "venue_probability")
        prior = {key: tuple(data.get(field) for field in compared) for key, data in last_forecasts}
        forecasts = [row for row in _forecast_rows(payload, as_of)
                     if prior.get(row["key"]) != tuple(row["data"].get(field) for field in compared)]
        store.write_batch(conn, "prediction", forecasts)
        day = as_of.replace(hour=0, minute=0, second=0, microsecond=0)
        store.write_batch(conn, "prediction", [
            _record(EVALUATION_SOURCE, "evaluation_snapshot", "learning", day, payload),
            _record(EVALUATION_SOURCE, "training_run", "validation", as_of, {
                "generated_at": as_of.isoformat(), "forecast_records": len(forecasts),
                "training": payload.get("prediction", {}).get("training"),
                "validation": payload.get("prediction", {}).get("validation"),
            }),
        ])
    return {"status": "ready", "as_of": as_of.isoformat(), "forecast_records": len(forecasts),
            "prediction_status": payload.get("prediction", {}).get("status"),
            "retrospective_validation": payload.get("prediction", {}).get("validation"), "prospective": payload["prospective"],
            "news_months": len(payload["news_coverage"]["months"])}


def learning_state(conn):
    row = conn.execute("""
        select data from prediction_research.observations
        where source=%s and kind='evaluation_snapshot' and key='learning'
        order by data->>'generated_at' desc, observed_at desc limit 1
    """, (EVALUATION_SOURCE,)).fetchone()
    if not row:
        return {}
    result = row[0]
    result["training_history"] = [record[0] for record in conn.execute("""
        select data from prediction_research.observations where source=%s and kind='training_run'
        order by observed_at desc limit 14
    """, (EVALUATION_SOURCE,))]
    return result


def recent_reviews(conn):
    records = conn.execute("""
        select data from prediction_research.observations
        where source=%s and kind in ('assistant_run','assistant_status')
        order by observed_at desc limit 9
    """, (REVIEW_SOURCE,)).fetchall()
    return [record[0] for record in records]


def review() -> dict:
    snapshot = store.dashboard_payload()
    if not snapshot.get("generated_at"):
        return {"status": "no_snapshot", "attempted": False}
    packet = evidence(snapshot, automated=True)
    earlier = {}
    for run in snapshot.get("learning", {}).get("assistant_reviews", []):
        for item in run.get("reviews", []):
            previous_key = (item.get("source"), item.get("key"))
            earlier.setdefault(previous_key, {"at": run.get("at"), "direction": item.get("direction"),
                                              "proposed_probability": item.get("proposed_probability"),
                                              "conclusion": str(item.get("conclusion") or "")[:450]})
    for market in packet["markets"]:
        previous = earlier.get((market["source"], market["key"]))
        if previous:
            market["previous_paper_review"] = previous
    now = _now()
    slot = f"{now.date()}:{now.hour // 8}"
    reason = "not_configured" if not os.getenv("OPENAI_API_KEY", "").strip() else (
        "insufficient_matched_news" if not packet["markets"] else None
    )
    if reason:
        with store.connection() as conn:
            conn.execute("select pg_advisory_xact_lock(hashtext('polymarket-assistant-slot'))")
            previous = conn.execute("""select 1 from prediction_research.observations where source=%s
                                    and kind='assistant_status' and key=%s and data->>'status'=%s""",
                                    (REVIEW_SOURCE, slot, reason)).fetchone()
            if not previous:
                store.write_batch(conn, "prediction", [_record(REVIEW_SOURCE, "assistant_status", slot, now, {
                    "status": reason, "at": now.isoformat(), "evidence_method": "specific_headlines_v2", "reviews": [],
                })])
        return {"status": reason, "attempted": False}
    with store.connection() as conn:
        conn.execute("select pg_advisory_xact_lock(hashtext('polymarket-assistant-slot'))")
        prior = conn.execute("""select 1 from prediction_research.observations
                             where source=%s and kind='assistant_run' and key=%s""", (REVIEW_SOURCE, slot)).fetchone()
        if prior:
            return {"status": "slot_already_attempted", "attempted": False}
        store.write_batch(conn, "prediction", [_record(REVIEW_SOURCE, "assistant_run", slot, now, {"status": "started", "at": now.isoformat()})])
    try:
        result, usage = request_review(
            "Review each supplied paper-research market using at least two of its linked headlines. "
            "Revisit a supplied previous paper review when present. Summarize material updates, preserve disagreements "
            "and mark thin evidence. Provide optional bounded proposals only.", packet,
        )
        reviews = accepted_reviews(result, packet)
        report = {"status": "ready" if reviews else "insufficient_grounded_reviews", "summary": result["answer"][:3000],
                  "at": now.isoformat(), "snapshot_at": snapshot["generated_at"], "usage": usage, "reviews": reviews,
                  "evidence_method": "specific_headlines_v2"}
    except AssistantUnavailable as exc:
        report = {"status": str(exc), "at": now.isoformat(), "reviews": []}
    with store.connection() as conn:
        store.write_batch(conn, "prediction", [_record(REVIEW_SOURCE, "assistant_run", slot, now, report)])
    return {"status": report["status"], "attempted": True, "reviews": len(report["reviews"]), "usage": report.get("usage", {})}


def main():
    from .research import publish

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("train", "review"))
    args = parser.parse_args()
    try:
        result = train() if args.mode == "train" else review()
        publish(update_briefing=args.mode == "train")
        print(json.dumps(result, ensure_ascii=False))
        accepted = {"ready", "slot_already_attempted", "insufficient_matched_news"}
        return 0 if result["status"] in accepted else 2
    except Exception as exc:
        print(json.dumps({"status": "error", "reason": type(exc).__name__}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
