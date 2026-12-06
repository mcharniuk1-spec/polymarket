"""Update an hourly, $100 virtual coverage experiment using timestamped receipts."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import research_store
from .research_insights import _timestamp
from .research_replay_book import allocate_replay_slot
from .research_replay_inputs import REFERENCE, contextualize, read_history, read_market_batch
from .research_replay_model import replay_forecasts
from .research_zeta import _collect, _write

MAX_OPEN_REFRESH = 700
MAX_OVERDUE_REFRESH = 120
MARK_BATCH_SIZE = 30
MAX_PUBLISHED_POSITIONS = 1000


def _identity(row):
    return row["source"], str(row["key"])


def _cached_refresh(state, candidates, known, now):
    current = {_identity(row) for row in candidates}
    past = {_identity(row) for row in known if _timestamp(row["available_at"]) <= now}
    pending = {_identity(row): row for row in (state.get("model") or {}).get("pending", [])}
    positions = [row for row in (state.get("book") or {}).get("positions", []) if row["status"] == "open"]
    monitored = {_identity(row): row for row in [*pending.values(), *positions]}
    overdue = [row for ident, row in monitored.items()
               if ident not in past and (close := _timestamp(row.get("close_at"))) and close <= now]
    overdue_ids = {_identity(row) for row in overdue}
    open_ids = {_identity(row) for row in positions}
    outside = [row for row in positions if _identity(row) not in current | overdue_ids | past]
    offset = int(now.timestamp()) // 3600
    selected = []
    # Quote open positions first. Rotate overdue unallocated forecasts separately.
    for group, budget in ((outside, MAX_OPEN_REFRESH), (overdue, MAX_OVERDUE_REFRESH)):
        group.sort(key=lambda row: (_identity(row) not in open_ids, _identity(row)))
        if group:
            start = offset * budget % len(group) if len(group) > budget else 0
            selected.extend((group + group)[start:start + min(budget, len(group))])
    batches = []
    for venue in ("kalshi", "polymarket"):
        group = [row for row in selected if row["source"] == venue]
        batches.extend((venue, group[i:i + MARK_BATCH_SIZE], now) for i in range(0, len(group), MARK_BATCH_SIZE))
    with ThreadPoolExecutor(max_workers=8) as pool:
        returned = list(pool.map(lambda args: read_market_batch(*args), batches)) if batches else []
    marks, settlements = [], []
    for old, resolution, mark in (item for group in returned for item in group):
        if resolution:
            settlements.append(resolution)
        if mark and old.get("category") and old.get("title"):
            marks.append({**{field: old.get(field) for field in ("title", "url", "category", "close_at", "event_key")},
                          **mark, "active": True, "mark_only": True})
    return settlements, marks, len(selected)


def _dedupe_labels(rows):
    distinct = {}
    for row in sorted(rows, key=lambda row: (row["available_at"], row["resolved_at"])):
        key = _identity(row), row["outcome"]
        distinct.setdefault(key, row)
    return list(distinct.values())


def _position(row):
    result = {key: row.get(key) for key in ("source", "key", "title", "url", "event_key", "category", "horizon",
              "side", "status", "entry_price", "opened_at", "quote_at", "mark_price", "mark_at", "mark_basis",
              "mark_status", "probability", "side_probability", "ask", "nonpositive_edge", "official_outcome")}
    result.update(stake=row["stake_cents"] / 100, edge=row.get("net_edge"),
                  mark_change_pp=round(100 * (row["mark_price"] - row["entry_price"]), 8) if row.get("mark_price") is not None else None,
                  market_value=row["mark_cents"] / 100 if row.get("mark_cents") is not None else None,
                  payout=row["payout_cents"] / 100 if row.get("payout_cents") is not None else None,
                  realized_pnl=row["realized_pnl_cents"] / 100 if row.get("realized_pnl_cents") is not None else None,
                  resolved_at=row.get("settled_at"), evidence_url=row.get("resolution_url"))
    return result


def _summary(state, final):
    ledger, rounds = state["book"], state["rounds"]
    p, performance = final["portfolio"], final["performance"]
    reviewed = sum(row["reviewed"] for row in rounds)
    return {"round_count": len(rounds), "funded_rounds": sum(bool(row["placed"]) for row in rounds),
            "reviewed": reviewed, "unique_reviewed": len(state["quote_history"]),
            "forecasted": sum(row["forecasted"] for row in rounds), "placed": performance["total_positions"],
            "open": performance["open"], "settled": performance["settled"], "won": performance["wins"],
            "lost": performance["losses"], "void": performance["voids"], "starting_cash": ledger["starting_cash_cents"] / 100,
            "cash": p["cash_cents"] / 100, "reserve": p["reserved_cash_cents"] / 100, "open_cost": p["open_cost_cents"] / 100,
            "marked_open_value": p["marked_open_value_cents"] / 100, "marked_equity": p["marked_equity_cents"] / 100,
            "cost_equity": p["cost_equity_cents"] / 100, "realized_pnl": performance["realized_pnl_cents"] / 100,
            "payout": performance["settled_payout_cents"] / 100, "total_staked": performance["total_staked_cents"] / 100,
            "settled_roi": performance["settled_roi"], "nonpositive_edge": performance["nonpositive_edge_positions"],
            **p["mark_status_counts"], "marked_at_bid": p["direct_bid_marks"], "marked_indicative": p["indicative_midpoint_marks"],
            "open_past_close": p["open_past_close"], "target": 0.5, "position_goal": 350,
            "total_quota": sum(row["target_count"] for row in rounds), "allocation_fraction": performance["total_positions"] / reviewed if reviewed else None}


def build_replay(batches, outcomes, news, quantitative, *, as_of, previous=None, refresh=True):
    state = previous or {"schema": 1, "virtual_only": True, "rounds": [], "book": None, "model": None,
                         "quote_history": {}, "confirmed_outcomes": []}
    state = {**state, "rounds": list(state["rounds"]), "quote_history": dict(state["quote_history"])}
    now = _timestamp(as_of)
    if state.get("schema") != 1 or state.get("virtual_only") is not True or not now:
        raise ValueError("Invalid replay state or clock")
    history = _timestamp(state.get("last_collection_at"))
    observed = [batch for batch in batches if (stamp := _timestamp(batch["as_of"])) and stamp <= now and (history is None or stamp > history)]
    work = [(batch, _timestamp(batch["as_of"])) for batch in observed]
    known = _dedupe_labels([*state.get("confirmed_outcomes", []), *outcomes])
    last_result = metrics = None
    last_round = _timestamp((state.get("book") or {}).get("last_slot_at"))
    candidates_now = work[-1][0]["candidates"] if work and now - work[-1][1] <= timedelta(hours=2) else []
    # A refresh-only observation can settle or mark positions but can't open an entry or count as a collection iteration.
    if not work or work[-1][1] < now:
        work.append((None, now))
    for batch, clock in work:
        if last_round and clock <= last_round:
            continue
        candidates = [dict(row) for row in batch["candidates"]] if batch else []
        # Recover a newly seen official resolution at actual read time, never in the historical pass.
        marks = []
        checks = 0
        if refresh and clock == now:
            official, marks, checks = _cached_refresh(state, candidates_now, known, now)
            known = _dedupe_labels([*known, *official])
        context = contextualize(candidates, news, clock, state["quote_history"], quantitative)
        state["model"], forecasts, metrics = replay_forecasts(state["model"], candidates, known, as_of=clock)
        projected = {_identity(row): row for row in forecasts}
        for row in candidates:
            model = projected.get(_identity(row))
            # The prior at 0.5 covers missing quotes for research. The allocator still requires an observed ask.
            midpoint = row.get("quote")
            if midpoint is not None:
                row["yes_midpoint"], row["no_midpoint"] = midpoint, 1 - midpoint
            row["probability"] = model["probability"] if model else 0.5
            row["forecast_at"] = clock.isoformat()
            row["score"] = min(0.90, 0.5 + 2 * abs(model["probability"] - (midpoint if midpoint is not None else 0.5))) if model else None
            row["evidence_count"] = row["news_count"] + int(bool(row.get("quant_series")))
        for row in marks:
            if row.get("quote") is not None:
                row["yes_midpoint"], row["no_midpoint"] = row["quote"], 1 - row["quote"]
        # At current time, preserve quote-derived marks from the latest complete collection and add verified direct reads.
        marked = {}
        for row in [*candidates_now, *marks] if batch is None else marks:
            if row.get("quote") is not None:
                row["yes_midpoint"], row["no_midpoint"] = row["quote"], 1 - row["quote"]
            marked[_identity(row)] = {**row, "probability": None, "mark_only": True}
        candidate_ids = {_identity(candidate) for candidate in candidates}
        polled = [row for ident, row in marked.items() if not batch or ident not in candidate_ids]
        state["book"], last_result = allocate_replay_slot(state["book"], [*candidates, *polled], known, as_of=clock,
                                                           target=0.5 if batch else 0)
        if batch:
            state["last_collection_at"] = clock.isoformat()
            c, p = last_result["coverage"], last_result["portfolio"]
            state["rounds"].append({"as_of": clock.isoformat(), "kind": batch["kind"], "run_url": batch.get("run_url"),
                      "reviewed": c["analyzed"], "forecasted": len(candidates), "target_count": c["required"],
                      "placed": c["placed"], "settled": len(last_result["settlements"]), "cash": p["cash_cents"] / 100,
                      "open_cost": p["open_cost_cents"] / 100, "marked_equity": p["marked_equity_cents"] / 100,
                      "trained": metrics.get("trained", 0), "model": metrics.get("model"),
                      "source_counts": dict(Counter(row["source"] for row in candidates)),
                      "reasons": c["reason_counts"], **context})
        state["last_direct_checks"] = checks
        if checks:
            state["last_successful_marks"] = len(marks)
            state["last_official_lookup_labels"] = len(official)
    if last_result is None:
        raise ValueError("The paper replay did not receive a later clock")
    tracked = {_identity(row) for row in (state["model"] or {}).get("pending", [])}
    tracked.update(_identity(row) for row in state["book"]["positions"])
    state["confirmed_outcomes"] = [row for row in known if _identity(row) in tracked]
    positions = sorted(state["book"]["positions"], key=lambda row: (row["status"] != "open", row["opened_at"]))
    out = {"schema": 1, "status": "ready", "as_of": now.isoformat(), "virtual_only": True, "paper_only": True,
           "mode": "chronological_coverage_experiment", "summary": _summary(state, last_result),
           "rounds": state["rounds"], "positions": [_position(row) for row in positions[:MAX_PUBLISHED_POSITIONS]],
           "positions_total": len(positions), "model": metrics, "horizons": last_result["by_horizon"],
           "policy": last_result["policy"], "direct_refreshes": state.get("last_direct_checks", 0),
           "direct_refresh_quotes": state.get("last_successful_marks", 0),
           "direct_refresh_resolutions": state.get("last_official_lookup_labels", 0),
           "limitations": ["Archived scans appear only where the original snapshot or timed forecast receipt survives.",
                           "The coverage experiment can open a simulated position with nonpositive estimated edge. The validated portfolio has a separate ledger.",
                           "Open equity uses the latest side bid when available, an indicative venue reference otherwise, and cost for unmarked positions.",
                           "Model weights update from resolved earlier event groups; no fee-bearing API, deposits or venue orders are involved."]}
    return state, out


def _live_batch(now):
    from .research_replay_inputs import CATEGORIES, _quotes

    rows, sources = _collect(now)
    clock = datetime.now(timezone.utc)
    candidates, news = {}, []
    for row in rows:
        kind, data = row.get("kind"), row["data"]
        if kind == "article":
            news.append(row)
        elif kind == "market" and data.get("category") in CATEGORIES and data.get("title"):
            published = "polymarket" != row["source"] or data.get("accepting_orders") is True
            active = published and str(data.get("status")).lower() in {"active", "open", "trading"}
            event = data.get("event_ticker") or data.get("event_key") or data.get("url") or row["key"]
            key = row["source"], str(row["key"])
            candidates[key] = {"source": key[0], "key": key[1], "title": data["title"], "url": data.get("url"),
                               "category": data["category"], "event_key": event, "quote_at": row["observed_at"],
                               "quote": data.get("probability"), "close_at": data.get("predicted_close"),
                               "active": active, **_quotes(row, row)}
    batch = {"as_of": clock.isoformat(), "kind": "hourly public collection", "candidates": list(candidates.values()),
             "source_health": sources, "reported_news": len(news)}
    return batch, news


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prior", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ref", default=REFERENCE)
    parser.add_argument("--skip-direct", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--marks-only", action="store_true", help="Refresh quotes and official results without a new allocation round")
    mode.add_argument("--collect", action="store_true", help="Gather the current venue books and news feeds")
    parser.add_argument("--run-url")
    args = parser.parse_args()
    prior = args.prior.read_bytes() if args.prior.is_file() else b""
    previous = json.loads(prior) if prior else None
    if args.marks_only and not previous:
        parser.error("--marks-only requires an existing ledger")
    last = _timestamp((previous or {}).get("last_collection_at"))
    with research_store.connection(read_only=True) as conn:
        conn.execute("set transaction read only")
        batches, outcomes, news, quantitative = read_history(conn, after=last, ref=args.ref, marks_only=args.marks_only)
    now = datetime.now(timezone.utc)
    if args.collect:
        recent = [row for row in batches if _timestamp(row["as_of"]).replace(minute=0, second=0, microsecond=0) == now.replace(minute=0, second=0, microsecond=0)]
        if recent:
            # Fresh direct books and first-seen news are stronger than the old payload's single quoted side.
            batches = [row for row in batches if row not in recent]
        live, recent_news = _live_batch(now)
        live["run_url"] = args.run_url
        batches.append(live)
        now = _timestamp(live["as_of"])
        news.extend(recent_news)
    state, publication = build_replay(batches, outcomes, news, quantitative, as_of=now, previous=previous, refresh=not args.skip_direct)
    if args.collect:
        state["last_source_health"] = live["source_health"]
    if state.get("last_source_health"):
        publication["sources"] = state["last_source_health"]
    args.output.mkdir(parents=True, exist_ok=True)
    _write(args.output / "paper-replay.json", publication)
    _write(args.output / "paper-replay-state.json", state)
    (args.output / "prior.sha256").write_text(hashlib.sha256(prior).hexdigest() if prior else "empty", encoding="utf-8")
    print(json.dumps(publication["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
