"""Update an hourly, $100 virtual coverage experiment using timestamped receipts."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import research_store
from .research_insights import _timestamp
from .research_replay_book import ALLOWANCE, allocate_replay_slot
from .research_replay_inputs import REFERENCE, _published, contextualize, read_history, read_market_batch, snapshot_rounds
from .research_replay_recovery import DAYS, audit_receipts, recover, recovered_batches
from .research_replay_model import replay_forecasts
from .research_zeta import _collect, _write
from .research_zeta_portfolio import MAX_SPREAD

MAX_OPEN_REFRESH = 700
MAX_OVERDUE_REFRESH = 120
MARK_BATCH_SIZE = 30
MAX_PUBLISHED_POSITIONS = 1000
MAX_CONTINUITY_BYTES = 12 * 1024 * 1024
LICENSED_FRED_KEYS = {"SP500", "NASDAQCOM", "NASDAQ100", "DJIA", "VIXCLS", "DCOILWTICO", "DCOILBRENTEU", "DHHNGSP"}


def _licensed_price(row):
    return row.get("source") == "eia-energy" or row.get("source") == "fred" and row.get("key") in LICENSED_FRED_KEYS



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
              "mark_status", "probability", "side_probability", "ask", "nonpositive_edge", "official_outcome", "features",
              "quant_series", "probability_source", "news_links", "news_contribution_pp", "close_at", "evidence_count",
              "quote_available_at", "settlement_available_at", "quote_source", "entry_basis", "score", "coverage_experiment_only")}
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


def _retained_news(records, now):
    by_url = {}
    cutoff = now - timedelta(days=DAYS + 2)
    for row in records:
        data = row.get("data") or {}
        clock = _timestamp(row.get("first_seen_at"))
        url = data.get("url")
        if not url or not clock or not cutoff <= clock <= now:
            continue
        old = by_url.get(url)
        if old is not None and _timestamp(old["first_seen_at"]) <= clock:
            continue
        by_url[url] = {"domain": "news", "source": row["source"], "kind": "article", "key": row["key"],
                       "observed_at": row["observed_at"], "first_seen_at": row["first_seen_at"],
                       "data": {key: data[key] for key in ("url", "title", "publisher", "published_at", "time_precision",
                                "time_basis", "availability_basis", "available_at") if key in data}}
    return sorted(by_url.values(), key=lambda row: _timestamp(row["first_seen_at"]), reverse=True)[:9000]


def _ranked(candidates, decisions, now):
    by_id = {_identity(row): row for row in decisions}
    ranked = []
    for row in candidates:
        close, quote_at = _timestamp(row.get("close_at")), _timestamp(row.get("quote_at"))
        if not row.get("active") or not close or not quote_at or not now - timedelta(hours=2) <= quote_at <= now < close:
            continue
        if row.get("quote") is None or row.get("probability_source") is None:
            continue
        probability = row["probability"]
        offers = []
        status = row.get("book_executable") is not False
        for side, expected in (("yes", probability), ("no", 1 - probability)):
            ask = row.get(f"{side}_ask")
            entry = ask + float(ALLOWANCE) if ask is not None else None
            if status and entry is not None and 0 < ask < entry < 1:
                offers.append((expected - entry, side, expected, entry, ask))
        edge, side, chance, entry, ask = max(offers) if offers else (None, None, None, None, None)
        decision = by_id.get(_identity(row), {})
        result = {key: row.get(key) for key in ("source", "key", "title", "url", "category", "quote_at", "close_at",
                  "forecast_at", "probability", "probability_source", "event_key", "news_links", "quant_series",
                  "features", "features_available_at", "news_contribution_pp", "evidence_count", "liquidity", "volume_24h",
                  "yes_ask", "yes_bid", "no_ask", "no_bid")}
        result.update(status="paper" if decision.get("status") == "placed" else "watch",
                      reason=decision.get("reason") or ("reviewed_without_new_allocation" if offers else "quote_not_executable"),
                      book_executable=status,
                      side=side, side_probability=chance, entry_price=entry, ask=ask, net_edge=edge,
                      venue_probability=row["quote"], active=True, quote_available_at=now.isoformat(),
                      spread=ask - row[f"{side}_bid"] if ask is not None and row.get(f"{side}_bid") is not None else None)
        ranked.append(result)
    ranked.sort(key=lambda row: (row["net_edge"] is None, -(row["net_edge"] or 0), -row["evidence_count"],
                                 row["close_at"], row["source"], row["key"]))
    return ranked[:120]


def _shadow_report(rows, archived, outcomes, news, quantitative, now):
    shadow, quotes, history = None, {}, []
    clocks = [(clock, "recovered provider candles", candidates) for clock, candidates in recovered_batches(rows, now)]
    clocks.extend((_timestamp(batch["as_of"]), "archived decision receipt", batch["candidates"]) for batch in archived)
    unique = {}
    for clock, kind, candidates in clocks:
        if clock is not None and clock < now:
            unique[clock] = (kind, candidates)
    for clock, (kind, original) in sorted(unique.items()):
        candidates = [dict(row) for row in original]
        context = contextualize(candidates, news, clock, quotes, quantitative)
        shadow, forecasts, metrics = replay_forecasts(shadow, candidates, outcomes, as_of=clock)
        history.append({"as_of": clock.isoformat(), "kind": kind, "forecasted": len(forecasts),
                        "scored_this_round": metrics["scored_this_slot"], "trained": metrics["trained"], **context})
    if not shadow:
        return {"status": "no_timed_quotes", "rounds": []}
    _, _, metrics = replay_forecasts(shadow, [], outcomes, as_of=now)
    return {"status": "retrospective", "rounds": history, "model": metrics,
            "method": "Archived decisions and completed venue candles, scored in clock order with then-available outcomes. No historical virtual entries are created from recovered prices."}


def build_replay(batches, outcomes, news, quantitative, *, as_of, previous=None, refresh=True, forecast_archive=None):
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
        previously_quoted = len(state["quote_history"])
        context = contextualize(candidates, news, clock, state["quote_history"], quantitative)
        new_quotes = len(state["quote_history"]) - previously_quoted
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
            row["probability_source"] = model.get("probability_source") if model else None
            without_news = model.get("ablated_probabilities", {}).get("news") if model else None
            if without_news is not None and row["probability_source"] not in {"venue_quote", "neutral_0_5"}:
                row["news_contribution_pp"] = 100 * (row["probability"] - without_news)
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
                                                           target=0.5 if batch and batch.get("allocate", True) else 0)
        if batch:
            state["latest_ranked"] = _ranked(candidates, last_result["decisions"], clock)
            if forecast_archive is not None:
                decisions = {_identity(row): row for row in last_result["decisions"]}
                forecast_archive.extend({**{key: row.get(key) for key in ("source", "key", "title", "url", "category",
                    "quote", "quote_at", "close_at", "forecast_at", "probability", "probability_source", "features",
                    "quant_series", "news_links", "news_contribution_pp", "yes_ask", "no_ask", "yes_bid", "no_bid", "book_executable")},
                    "decision": decisions.get(_identity(row)), "time_safe_forecast": _identity(row) in projected,
                    "collection_kind": batch["kind"]} for row in candidates)
        if batch and batch.get("allocate", True):
            state["last_collection_at"] = clock.isoformat()
            c, p = last_result["coverage"], last_result["portfolio"]
            state["rounds"].append({"as_of": clock.isoformat(), "kind": batch["kind"], "run_url": batch.get("run_url"),
                      "reviewed": c["analyzed"], "forecasted": len(candidates), "time_safe_forecasted": len(forecasts), "target_count": c["required"],
                      "placed": c["placed"], "settled": len(last_result["settlements"]), "cash": p["cash_cents"] / 100,
                      "open_cost": p["open_cost_cents"] / 100, "marked_equity": p["marked_equity_cents"] / 100,
                      "trained": metrics.get("trained", 0), "model": metrics.get("model"),
                      "source_counts": dict(Counter(row["source"] for row in candidates)),
                      "source_health": dict(Counter(item.get("status", "unknown") for item in batch.get("source_health") or []
                                                    if isinstance(item, dict))),
                      "new_quoted_contracts": new_quotes,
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


def _live_quote(data, quotes):
    yes_bid, yes_ask, no_bid, no_ask = (quotes[field] for field in ("yes_bid", "yes_ask", "no_bid", "no_ask"))
    coherent = (None not in (yes_bid, yes_ask, no_bid, no_ask)
                and 0 < yes_bid <= yes_ask < 1 and 0 < no_bid <= no_ask < 1
                and yes_ask - yes_bid <= float(MAX_SPREAD) + 1e-8
                and no_ask - no_bid <= float(MAX_SPREAD) + 1e-8
                and abs(yes_bid + no_ask - 1) <= 0.02 and abs(yes_ask + no_bid - 1) <= 0.02
                and data.get("yes_ask_size") != 0 and data.get("no_ask_size") != 0)
    return ((yes_bid + yes_ask) / 2, True) if coherent else (data.get("probability"), False)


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
            quotes = _quotes(row, row)
            reference, executable = _live_quote(data, quotes)
            candidates[key] = {"source": key[0], "key": key[1], "title": data["title"], "url": data.get("url"),
                               "category": data["category"], "event_key": event, "quote_at": row["observed_at"],
                               "quote": reference, "close_at": data.get("predicted_close"), "book_executable": executable,
                               "active": active, "liquidity": data.get("liquidity"), "volume_24h": data.get("volume_24h"), **quotes}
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
    parser.add_argument("--reconcile", action="store_true", help="Refresh archive sources and decision receipts")
    parser.add_argument("--run-url")
    args = parser.parse_args()
    prior = args.prior.read_bytes() if args.prior.is_file() else b""
    previous = json.loads(prior) if prior else None
    if args.marks_only and not previous:
        parser.error("--marks-only requires an existing ledger")
    last = _timestamp((previous or {}).get("last_collection_at"))
    now = datetime.now(timezone.utc)
    analysis_state = (previous or {}).get("analysis") or {}
    archive = []
    if not args.marks_only or args.reconcile:
        cutoff = (now - timedelta(days=DAYS + 1)).replace(hour=0, minute=0, second=0, microsecond=0)
        if last is None:
            cutoff = None
        archive = [_published(data, clock, commit) for clock, commit, data in snapshot_rounds(args.ref, after=cutoff)]
    from psycopg import Error as DatabaseError

    try:
        with research_store.connection(read_only=True) as conn:
            conn.execute("set transaction read only")
            database_size = conn.execute("select pg_database_size(current_database())").fetchone()[0]
            batches, outcomes, news, quantitative = read_history(conn, after=last, ref=args.ref, marks_only=args.marks_only,
                                                                  archived=archive)
        database_status = "read_available"
    except (DatabaseError, RuntimeError):
        database_size, database_status = None, "read_unavailable"
        batches = [batch for batch in archive if last is None or _timestamp(batch["as_of"]) > last]
        outcomes, news, quantitative = [], [], []
    recovered = []
    if args.reconcile or (args.collect and analysis_state.get("date") != now.date().isoformat()):
        stored_positions = ((previous or {}).get("book") or {}).get("positions") or []
        print("Recovering public news, price series and recorded contracts.", flush=True)
        recovered, provider_status = recover(now, stored_positions)
        print(json.dumps({"recovery": provider_status}), flush=True)
        now = datetime.now(timezone.utc)
        for row in recovered:
            row["first_seen_at"] = row["last_seen_at"] = now.isoformat()
        kept = [{"source": row["source"], "key": row["key"], "observed_at": row["observed_at"],
                 "first_seen_at": row["first_seen_at"], "last_seen_at": row["last_seen_at"], "data": row["data"]}
                for row in recovered if row["domain"] == "quantitative" and row["data"].get("frequency") == "daily"
                and not _licensed_price(row)]
        analysis_state = {"date": now.date().isoformat(), "quantitative": kept, "provider_status": provider_status}
    quantitative.extend(analysis_state.get("quantitative") or [])
    quantitative.extend(row for row in recovered if _licensed_price(row))
    news.extend((previous or {}).get("collected_news") or [])
    archive_news = [row for row in recovered if row["domain"] == "news" and row["data"].get("availability_basis") == "archived_snapshot"]
    news.extend(archive_news)
    if args.collect:
        recent = [row for row in batches if _timestamp(row["as_of"]).replace(minute=0, second=0, microsecond=0) == now.replace(minute=0, second=0, microsecond=0)]
        if recent:
            # Fresh direct books and first-seen news are stronger than the old payload's single quoted side.
            batches = [row for row in batches if row not in recent]
        live, recent_news = _live_batch(now)
        live["run_url"] = args.run_url
        if last and last.replace(minute=0, second=0, microsecond=0) == _timestamp(live["as_of"]).replace(minute=0, second=0, microsecond=0):
            live.update(allocate=False, kind="same-hour analytical refresh")
        batches.append(live)
        now = _timestamp(live["as_of"])
        news.extend(recent_news)
    forecast_archive = []
    state, publication = build_replay(batches, outcomes, news, quantitative, as_of=now, previous=previous,
                                      refresh=not args.skip_direct, forecast_archive=forecast_archive)
    if args.collect:
        state["collected_news"] = _retained_news([*((previous or {}).get("collected_news") or []), *archive_news, *recent_news], now)
    if args.collect:
        state["last_source_health"] = live["source_health"]
    if state.get("last_source_health"):
        publication["sources"] = state["last_source_health"]
    args.output.mkdir(parents=True, exist_ok=True)
    if forecast_archive:
        with gzip.open(args.output / "forecast-receipts.jsonl.gz", "wt", encoding="utf-8") as file:
            file.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in forecast_archive)
    if not args.marks_only or args.reconcile:
        from .research_replay_correlations import correlation_report
        from .research_replay_delivery import decision_report

        known = _dedupe_labels([*(previous or {}).get("confirmed_outcomes", []), *outcomes])
        previous_audit = analysis_state.get("audit") or {}
        brief_rounds = list(state["rounds"])
        if args.collect and not live.get("allocate", True):
            brief_rounds.append({"as_of": live["as_of"], "run_url": live["run_url"], "kind": live["kind"],
                                 "reviewed": len(live["candidates"]), "reported_news": len(recent_news)})
        audit = audit_receipts(now, brief_rounds, archive, recovered, analysis_state.get("provider_status") or {})
        if recovered:
            analysis_state["shadow"] = _shadow_report(recovered, archive, known, news, quantitative, now)
            with gzip.open(args.output / "recovery-observations.jsonl.gz", "wt", encoding="utf-8") as file:
                file.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in recovered if not _licensed_price(row))
        elif previous_audit.get("retrospective"):
            audit["retrospective"] = previous_audit["retrospective"]
        analysis_state["audit"] = audit
        state["analysis"] = analysis_state
        correlations = analysis_state.get("daily_correlations") if not recovered else None
        if correlations is None:
            correlations = correlation_report(quantitative, now)
            for record in correlations.get("daily", {}).get("latest", []):
                if _licensed_price(record):
                    record["value"] = None
            analysis_state["daily_correlations"] = correlations
        brief = decision_report(publication, state.get("latest_ranked", []), news, correlations, audit, as_of=now)
        cap = os.environ.get("RESEARCH_MAX_DATABASE_MB") or "420"
        brief.update(paper_only=True, shadow=analysis_state.get("shadow"), provider_status=audit["provider_status"], runs=audit["runs"],
                     closed_hours=audit["closed_hours"], coverage=audit["coverage"],
                     ingestion={"status": database_status, "database_mib": round(database_size / 1024**2, 1) if database_size else None,
                                "cap_mib": int(cap) if cap.isdecimal() else 420})
        _write(args.output / "decision-brief.json", brief)
    _write(args.output / "paper-replay.json", publication)
    _write(args.output / "paper-replay-state.json", state, max_bytes=MAX_CONTINUITY_BYTES)
    (args.output / "prior.sha256").write_text(hashlib.sha256(prior).hexdigest() if prior else "empty", encoding="utf-8")
    print(json.dumps(publication["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
