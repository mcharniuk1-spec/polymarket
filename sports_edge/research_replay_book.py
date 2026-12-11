"""Chronological virtual coverage experiment, separate from the qualified Zeta ledger."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal, ROUND_CEILING
from urllib.parse import urlsplit

from .research_scope import normalize_category_id
from .research_zeta_portfolio import FEE_ALLOWANCE, SLIPPAGE_ALLOWANCE, _decimal, _groups, _key, _probability, _time, _url


START_CENTS = 10_000
RESERVE_CENTS = 1_000
MIN_STAKE = 10
BASE_STAKE = 25
MAX_STAKE = 50
EVENT_CAP = 500
ALLOWANCE = FEE_ALLOWANCE + SLIPPAGE_ALLOWANCE
HORIZONS = ("through_24h", "24_to_48h", "2_to_7d", "over_7d")
SETTLED = {"won", "lost", "void"}
VENUES = {"kalshi", "polymarket"}
MAX_QUOTE_AGE = timedelta(hours=6)


def _horizon(remaining):
    return next((name for hours, name in zip((24, 48, 168), HORIZONS) if remaining <= timedelta(hours=hours)), HORIZONS[-1])


def _available(row, quote_at):
    value = row.get("quote_available_at", row.get("available_at"))
    return _time(value) if value is not None else quote_at


def _known(row, now):
    stamp = _time(row.get("quote_at") or row.get("observed_at"))
    available = _available(row, stamp)
    return (stamp, available) if stamp and available and stamp <= available <= now else None


def _assessed(rows, now):
    grouped = defaultdict(list)
    excluded = Counter()
    for row in rows:
        identity = _key(row) if isinstance(row, dict) else None
        if not identity:
            excluded["missing_identity"] += 1
            continue
        stamp = _time(row.get("quote_at") or row.get("observed_at"))
        available = _available(row, stamp)
        if any(value is not None and value > now for value in (stamp, available)):
            excluded["future_observation"] += 1
            continue
        category = normalize_category_id(row.get("category"))
        if identity[0] not in VENUES or not category:
            excluded["out_of_scope"] += 1
            continue
        grouped[identity].append((row, category, _known(row, now)))
    chosen = {}
    for identity, copies in sorted(grouped.items()):
        known = [value for value in copies if value[2] is not None]
        if not known:
            chosen[identity] = ({}, None, None, "no_known_quote_clock")
            continue
        clock = max(value[2] for value in known)
        candidates = [value for value in known if value[2] == clock]
        first = candidates[0]
        conflict = any(other != first[0] or category != first[1] for other, category, _ in candidates[1:])
        chosen[identity] = (*first, "conflicting_current_quote" if conflict else None)
    return chosen, dict(excluded)


def _offer(row, category, clock, now):
    quoted, available = clock
    close = _time(row.get("close_at") or row.get("trade_close_at"))
    if close is None or close <= now:
        return None, "missing_or_passed_close"
    state = str(row.get("market_status") or "").casefold()
    opened = _time(row.get("trade_open_at") or row.get("open_at"))
    if ((opened is not None and opened > now) or row.get("active") is False or row.get("closed") is True
            or state in {"closed", "halted", "resolved", "settled", "finalized", "pending"}):
        return None, "market_not_open"
    if now - quoted > MAX_QUOTE_AGE:
        return None, "stale_quote"
    if row.get("book_executable") is False:
        return None, "quote_not_executable"
    probability = _probability(row.get("probability"))
    p_clock = row.get("probability_available_at") or row.get("forecast_at") or row.get("model_as_of")
    if probability is None or (p_clock is not None and (not (known := _time(p_clock)) or known > now)):
        return None, "model_probability_unavailable"
    event = str(row.get("cross_venue_event_key") or row.get("event_key") or "").strip().casefold()
    if not event:
        return None, "event_group_missing"
    offers = []
    for side, expected in (("yes", probability), ("no", 1 - probability)):
        ask = _probability(row.get(f"{side}_ask"))
        if ask is not None and 0 < ask < 1 - ALLOWANCE:
            entry = ask + ALLOWANCE
            offers.append((expected - entry, side, expected, ask, entry))
    if not offers:
        return None, "executable_ask_missing"
    edge, side, side_probability, ask, entry = max(offers, key=lambda offer: (offer[0], offer[1] == "yes"))
    score = _probability(row.get("score"))
    score_clock = row.get("score_available_at")
    if score_clock is not None and (not (known := _time(score_clock)) or known > now):
        score = None
    strength = row.get("evidence_count")
    if type(strength) is not int or strength < 0:
        strength = 0
    desired = MAX_STAKE if score is not None and score >= Decimal("0.80") and strength >= 2 else BASE_STAKE
    if score is not None and score < Decimal("0.50"):
        desired = MIN_STAKE
    return {"category": category, "event_key": event, "risk_groups": list(_groups(row)),
            "horizon": _horizon(close - now), "close_at": close.isoformat(), "quote_at": quoted.isoformat(),
            "quote_available_at": available.isoformat(), "title": str(row.get("title") or row.get("key") or "")[:250],
            "url": _url(row.get("url")), "probability": float(probability), "side": side, "side_probability": float(side_probability),
            "ask": float(ask), "entry_price": float(entry), "net_edge": float(edge), "nonpositive_edge": edge <= 0,
            "score": float(score) if score is not None else None, "evidence_count": strength, "desired_stake_cents": desired,
            "probability_available_at": _time(p_clock).isoformat() if p_clock is not None else now.isoformat(),
            "features": row.get("features") or {}, "quant_series": row.get("quant_series"),
            "probability_source": row.get("probability_source"), "news_links": (row.get("news_links") or [])[:3],
            "news_contribution_pp": row.get("news_contribution_pp"),
            "quote_source": str(row.get("quote_source") or row.get("source") or "")}, None


def _official_outcomes(rows, now):
    resolved = defaultdict(list)
    for row in rows:
        if not isinstance(row, dict) or not (identity := _key(row)):
            continue
        stamp = _time(row.get("resolved_at") or row.get("settled_at"))
        available = _time(row.get("available_at") or row.get("label_available_at"))
        outcome = str(row.get("outcome") or row.get("resolved_outcome") or "").strip().casefold()
        link = _url(row.get("evidence_url") or row.get("url"))
        host = urlsplit(link).hostname if link else ""
        venue = f"{identity[0]}.com"
        provider_link = identity[0] in VENUES and (host == venue or host.endswith(f".{venue}"))
        if stamp and available and stamp <= available <= now and provider_link and outcome in {"yes", "no", "void"} and row.get("official") is not False:
            resolved[identity].append((outcome, stamp, available, link))
    return resolved


def _settlements(resolved, positions):
    updates, conflicts = [], 0
    for identity, position in positions.items():
        if position["status"] != "open":
            continue
        opened = _time(position["opened_at"])
        options = [item for item in resolved.get(identity, ()) if opened < item[1]]
        labels = {item[0] for item in options}
        if len(labels) != 1:
            conflicts += int(len(labels) > 1)
            continue
        outcome, stamp, available, link = min(options, key=lambda item: (item[2], item[1], item[3]))
        status = "void" if outcome == "void" else "won" if outcome == position["side"] else "lost"
        stake = position["stake_cents"]
        payout = stake if status == "void" else int(Decimal(stake) / _decimal(position["entry_price"])) if status == "won" else 0
        updated = {**position, "status": status, "payout_cents": payout, "realized_pnl_cents": payout - stake,
                   "settled_at": stamp.isoformat(), "settlement_available_at": available.isoformat(),
                   "resolution_url": link, "official_outcome": outcome}
        updated.update(mark_cents=None, mark_basis=None, mark_at=None, mark_available_at=None, mark_price=None, mark_status=None)
        positions[identity] = updated
        updates.append(updated)
    return updates, conflicts


def _mark(position, candidate, now):
    row, _, clock, conflict = candidate or ({}, None, None, None)
    if clock and not conflict and now - clock[0] <= MAX_QUOTE_AGE:
        side = position["side"]
        price = _probability(row.get(f"{side}_bid")) if row.get("book_executable") is not False else None
        basis = "direct_side_bid"
        if price is None or price == 0:
            price = _probability(row.get(f"{side}_midpoint", row.get(f"{side}_mid")))
            basis = "indicative_same_side_reference"
        if price is not None:
            value = int(Decimal(position["stake_cents"]) * price / _decimal(position["entry_price"]))
            entry = _decimal(position["entry_price"])
            return {"mark_cents": value, "mark_status": "better" if price > entry else "worse" if price < entry else "flat",
                    "mark_basis": basis, "mark_at": clock[0].isoformat(), "mark_available_at": clock[1].isoformat(), "mark_price": float(price)}
    return {"mark_cents": position["stake_cents"], "mark_status": "unmarked", "mark_basis": "cost_no_current_mark",
            "mark_at": None, "mark_available_at": None, "mark_price": None}


def _load(previous, now):
    previous = previous or {"cash_cents": START_CENTS, "positions": []}
    starting, cash = previous.get("starting_cash_cents", START_CENTS), previous.get("cash_cents")
    last = _time(previous.get("last_slot_at"))
    if type(starting) is not int or starting <= 0 or type(cash) is not int or cash < 0:
        raise ValueError("Invalid replay balances")
    if previous.get("last_slot_at") and (last is None or last > now):
        raise ValueError("Replay must proceed chronologically")
    positions = {}
    expected = starting
    for position in previous.get("positions", ()):
        key = _key(position)
        stake, status = position.get("stake_cents"), position.get("status")
        entry, opened = _probability(position.get("entry_price")), _time(position.get("opened_at"))
        if (not key or key in positions or type(stake) is not int or not MIN_STAKE <= stake <= MAX_STAKE or not opened or opened > now
                or status not in SETTLED | {"open"} or not entry or entry >= 1 or position.get("side") not in {"yes", "no"}):
            raise ValueError("Invalid or duplicated position in replay state")
        payout = position.get("payout_cents", 0)
        if status in SETTLED:
            expected_payout = stake if status == "void" else int(Decimal(stake) / entry) if status == "won" else 0
            available = _time(position.get("settlement_available_at"))
            settled = _time(position.get("settled_at"))
            if type(payout) is not int or payout != expected_payout or not (settled and available and opened < settled <= available <= now):
                raise ValueError("Invalid settlement in replay state")
        elif payout:
            raise ValueError("Open replay positions cannot have payouts")
        else:
            payout = 0
        positions[key] = dict(position)
        expected += payout - stake
    if expected != cash:
        raise ValueError("Replay cash does not reconcile to entry stakes and official payouts")
    return starting, cash, positions, last == now


def _performance(positions):
    rows = list(positions)
    settled = [row for row in rows if row["status"] in SETTLED]
    gains = sum(row["payout_cents"] for row in settled)
    paid = sum(row["stake_cents"] for row in settled)
    counts = Counter(row["status"] for row in rows)
    return {"total_positions": len(rows), "open": counts["open"], "settled": len(settled), "wins": counts["won"],
            "losses": counts["lost"], "voids": counts["void"], "total_staked_cents": sum(row["stake_cents"] for row in rows),
            "settled_stake_cents": paid, "settled_payout_cents": gains, "realized_pnl_cents": gains - paid,
            "settled_roi": (gains - paid) / paid if paid else None,
            "win_rate": counts["won"] / (counts["won"] + counts["lost"]) if counts["won"] + counts["lost"] else None,
            "nonpositive_edge_positions": sum(row["nonpositive_edge"] for row in rows)}


def allocate_replay_slot(previous, candidates, resolutions, *, as_of, target=.5):
    """Advance a virtual ledger using only evidence known at this replay clock."""
    now, ratio = _time(as_of), _probability(target)
    if now is None or ratio is None:
        raise ValueError("Replay requires an offset-aware clock and target between 0 and 1")
    starting, cash, positions, replayed = _load(previous, now)
    candidates, excluded = _assessed(candidates, now)
    official = _official_outcomes(resolutions, now)
    settlements, conflicts = _settlements(official, positions) if not replayed else ([], 0)
    cash += sum(row["payout_cents"] for row in settlements)
    exposure = Counter()
    for position in positions.values():
        if position["status"] == "open":
            for group in (f"event:{position['event_key']}", *(f"group:{key}" for key in position["risk_groups"])):
                exposure[group] += position["stake_cents"]
    analyzed = sum(not candidate.get("mark_only") for candidate, *_ in candidates.values())
    required = int((ratio * analyzed).to_integral_value(rounding=ROUND_CEILING))
    choices, decisions = [], []
    for identity, (candidate, category, clock, error) in candidates.items():
        if candidate.get("mark_only"):
            excluded["mark_refresh_only"] = excluded.get("mark_refresh_only", 0) + 1
            continue
        reason = error or ("official_outcome_already_known" if identity in official else None)
        result, reason = (None, reason) if reason else _offer(candidate, category, clock, now)
        if reason:
            decisions.append({"source": identity[0], "key": identity[1], "status": "excluded", "reason": reason})
        else:
            choices.append((identity, result))
    choices.sort(key=lambda pair: (HORIZONS.index(pair[1]["horizon"]), -pair[1]["net_edge"], -(pair[1]["score"] or 0), pair[0]))
    placements = []
    for identity, offer in choices:
        left = required - len(placements)
        groups = (f"event:{offer['event_key']}", *(f"group:{key}" for key in offer["risk_groups"]))
        event_budget = min(EVENT_CAP - exposure[group] for group in groups)
        spendable = max(0, cash - RESERVE_CENTS)
        reason = None
        if replayed:
            reason = "slot_already_processed"
        elif identity in positions:
            reason = "already_entered_contract"
        elif left <= 0:
            reason = "slot_coverage_target_met"
        elif spendable < MIN_STAKE:
            reason = "cash_reserve_cap"
        elif event_budget < MIN_STAKE:
            reason = "event_or_correlation_cap"
        if reason:
            decisions.append({"source": identity[0], "key": identity[1], "horizon": offer["horizon"], "status": "skipped", "reason": reason})
            continue
        stake = min(offer["desired_stake_cents"], event_budget, spendable, max(MIN_STAKE, spendable // left))
        position = {**offer, "source": identity[0], "key": identity[1], "position_id": f"{identity[0]}:{identity[1]}",
                    "status": "open", "opened_at": now.isoformat(), "stake_cents": stake,
                    "entry_basis": "paper_executable_ask_plus_allowances", "coverage_experiment_only": True}
        positions[identity] = position
        placements.append(position)
        cash -= stake
        for group in groups:
            exposure[group] += stake
        decisions.append({"source": identity[0], "key": identity[1], "horizon": offer["horizon"], "status": "placed",
                          "reason": "coverage_study_nonpositive_edge" if offer["nonpositive_edge"] else "positive_estimated_edge"})
    for identity, position in positions.items():
        if position["status"] == "open" and not replayed:
            position.update(_mark(position, candidates.get(identity), now))
    open_book = [position for position in positions.values() if position["status"] == "open"]
    open_cost = sum(row["stake_cents"] for row in open_book)
    open_mark = sum(row["mark_cents"] for row in open_book)
    marked_status = Counter(row["mark_status"] for row in open_book)
    mark_basis = Counter(row["mark_basis"] for row in open_book)
    count = analyzed
    reserved = min(cash, RESERVE_CENTS)
    by_horizon = {horizon: {**_performance(row for row in positions.values() if row["horizon"] == horizon),
                            "eligible_this_slot": sum(offer["horizon"] == horizon for _, offer in choices),
                            "placed_this_slot": sum(row["horizon"] == horizon for row in placements),
                            "settled_this_slot": sum(row["horizon"] == horizon for row in settlements)} for horizon in HORIZONS}
    state = {"starting_cash_cents": starting, "cash_cents": cash, "positions": list(positions.values()), "last_slot_at": now.isoformat()}
    return state, {"as_of": now.isoformat(), "virtual_only": True, "coverage_experiment_only": True, "slot_replayed": replayed,
                   "coverage": {"analyzed": count, "eligible": len(choices), "placed": len(placements), "required": required,
                                "rate": len(placements) / count if count else None, "target": float(ratio),
                                "meets_target": bool(count and len(placements) >= required) if not replayed else None,
                                "shortfall": max(0, required - len(placements)) if not replayed else None,
                                "excluded_counts": excluded, "reason_counts": dict(Counter(item["reason"] for item in decisions)),
                                "nonpositive_edge_placements": sum(row["nonpositive_edge"] for row in placements)},
                   "portfolio": {"cash_cents": cash, "reserved_cash_cents": reserved, "available_cash_cents": cash - reserved,
                                 "open_cost_cents": open_cost, "marked_open_value_cents": open_mark, "marked_equity_cents": cash + open_mark,
                                 "cost_equity_cents": cash + open_cost, "unrealized_pnl_cents": open_mark - open_cost,
                                 "open_past_close": sum(_time(row["close_at"]) <= now for row in open_book),
                                 "mark_status_counts": {key: marked_status[key] for key in ("better", "worse", "flat", "unmarked")},
                                 "direct_bid_marks": mark_basis["direct_side_bid"], "indicative_midpoint_marks": mark_basis["indicative_same_side_reference"],
                                 "direct_bid_coverage": mark_basis["direct_side_bid"] / len(open_book) if open_book else None},
                   "performance": _performance(positions.values()), "by_horizon": by_horizon, "settlement_conflicts": conflicts,
                   "placements": placements, "settlements": settlements, "decisions": decisions,
                   "policy": {"starting_cash_cents": starting, "reserve_target_cents": RESERVE_CENTS, "stake_range_cents": [MIN_STAKE, MAX_STAKE],
                              "base_stake_cents": BASE_STAKE, "event_and_group_cap_cents": EVENT_CAP,
                              "fee_and_slippage_allowance": float(ALLOWANCE), "nonpositive_edge_allowed": True}}
