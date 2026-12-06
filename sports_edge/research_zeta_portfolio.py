"""Deterministic, virtual-only Zeta selection and settlement policy."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from hashlib import sha256
import json
from math import ceil
from urllib.parse import urlsplit

from .research_scope import normalize_category_id


POLICY_VERSION = "zeta-paper-v1"
STARTING_BANKROLL = Decimal("100.00")
STAKE = Decimal("0.50")
RESERVE = Decimal("10.00")
DAY_CAP = Decimal("10.00")
OPEN_CAP = Decimal("20.00")
CATEGORY_CAP = Decimal("8.00")
EVENT_CAP = STAKE
GROUP_CAP = Decimal("1.50")
MATURITY_CAP = Decimal("8.00")
TARGET = 0.50
MAX_QUOTE_AGE = timedelta(hours=2)
MAX_REVIEW_AGE = timedelta(hours=12)
MAX_EVIDENCE_AGE = timedelta(days=14)
MIN_TO_CLOSE = timedelta(hours=6)
MAX_TO_CLOSE = timedelta(days=30)
MAX_SPREAD = Decimal("0.08")
MIN_EDGE = Decimal("0.025")
FEE_ALLOWANCE = Decimal("0.005")
SLIPPAGE_ALLOWANCE = Decimal("0.005")
MIN_CONFIDENCE = Decimal("0.65")
MIN_LIQUIDITY = Decimal("1000")
MIN_ASK_SIZE = Decimal("10")
MIN_EVIDENCE = 2
PRICE_MIN = Decimal("0.02")
PRICE_MAX = Decimal("0.98")
CASH_PRECISION = Decimal("0.000001")
SIDES = ("Yes", "No")
FINAL_STATUSES = {"won", "lost", "void"}
VENUES = {"kalshi", "polymarket"}


def _decimal(value):
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        return None
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        return None
    return result if result.is_finite() else None


def _probability(value):
    result = _decimal(value)
    return result if result is not None and 0 <= result <= 1 else None


def _time(value):
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _url(value):
    if isinstance(value, str):
        try:
            parsed = urlsplit(value)
            if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password:
                return value
        except ValueError:
            pass
    return None


def _as_float(value):
    return None if value is None else float(value)


def _key(row):
    source = str(row.get("source") or row.get("market_source") or "").strip().lower()
    key = str(row.get("key") or row.get("market_key") or "").strip()
    return (source, key) if source and key else None


def _position_id(slot, source, key):
    identity = f"{slot}\0{source}\0{key}".encode()
    return f"zeta-{sha256(identity).hexdigest()[:24]}"


def _maturity(close_at):
    year, week, _ = close_at.isocalendar()
    return f"{year}-W{week:02}"


def _groups(row):
    values = row.get("risk_groups") or row.get("group_keys") or ()
    if not isinstance(values, (list, tuple, set)):
        return ()
    return tuple(sorted({value.strip().casefold() for value in values if isinstance(value, str) and value.strip()}))


def _domain(host):
    parts = host.removeprefix("www.").split(".")
    country_suffix = len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in {"ac", "co", "com", "edu", "go", "gov", "net", "org"}
    return ".".join(parts[-3 if country_suffix else -2:])


def _evidence(review, row, reviewed_at, as_of):
    supplied = review.get("evidence") or row.get("evidence") or row.get("news") or ()
    if not isinstance(supplied, (list, tuple)) or not reviewed_at:
        return [], 0
    evidence, seen, publisher_domains = [], set(), set()
    evidence_ids = review.get("evidence_ids")
    if isinstance(evidence_ids, (list, tuple, set)):
        evidence_ids = {str(value) for value in evidence_ids if isinstance(value, (str, int))}
    else:
        evidence_ids = None
    for item in supplied:
        if not isinstance(item, dict):
            continue
        link = _url(item.get("url"))
        identity = str(item.get("id") or item.get("evidence_id") or item.get("ref") or link or "").strip()
        stamp = _time(item.get("published_at") or item.get("observed_at"))
        available = _time(item["available_at"]) if item.get("available_at") is not None else stamp
        if (not identity or not link or identity in seen or (evidence_ids is not None and identity not in evidence_ids)
                or stamp is None or available is None or not as_of - MAX_EVIDENCE_AGE <= stamp <= available <= reviewed_at <= as_of):
            continue
        seen.add(identity)
        host = urlsplit(link).hostname.removeprefix("www.")
        publisher = str(item.get("publisher_id") or item.get("source_id") or item.get("publisher") or item.get("source") or host).strip().lower()
        publisher_domains.add((publisher, _domain(host)))
        evidence.append({"id": identity, "url": link, "published_at": stamp.isoformat(), "source_id": publisher})
    publishers = {publisher for publisher, _ in publisher_domains}
    domains = {domain for _, domain in publisher_domains}
    return sorted(evidence, key=lambda item: (item["published_at"], item["id"])), min(len(domains), len(publishers))


def _candidate_quote(row, side):
    if side == "Yes":
        return _probability(row.get("yes_bid")), _probability(row.get("yes_ask")), _decimal(row.get("yes_ask_size"))
    bid = _probability(row.get("no_bid"))
    ask = _probability(row.get("no_ask"))
    if row.get("complement_quote_supported") is True:
        yes_bid, yes_ask, _ = _candidate_quote(row, "Yes")
        bid = 1 - yes_ask if bid is None and yes_ask is not None else bid
        ask = 1 - yes_bid if ask is None and yes_bid is not None else ask
    return bid, ask, _decimal(row.get("no_ask_size"))


def _offer(row, probability, side):
    bid, ask, size = _candidate_quote(row, side)
    if bid is None or ask is None or bid > ask or ask == 0:
        return None
    adjusted = ask + FEE_ALLOWANCE + SLIPPAGE_ALLOWANCE
    expected = probability if side == "Yes" else 1 - probability
    spread = ask - bid
    liquidity = _decimal(row.get("liquidity"))
    good_liquidity = (liquidity is not None and liquidity >= MIN_LIQUIDITY) or (size is not None and size >= MIN_ASK_SIZE)
    reasons = []
    if spread > MAX_SPREAD:
        reasons.append("spread_too_wide")
    if not good_liquidity:
        reasons.append("liquidity_insufficient")
    if not PRICE_MIN <= adjusted <= PRICE_MAX:
        reasons.append("entry_price_out_of_bounds")
    edge = expected - adjusted
    if edge < MIN_EDGE:
        reasons.append("insufficient_net_edge")
    return {"side": side, "side_probability": expected, "venue_quote": ask, "spread": spread,
            "entry_price": adjusted, "limit_price": min(PRICE_MAX, max(0, expected - MIN_EDGE)),
            "net_edge": edge, "expected_pnl": STAKE * (expected / adjusted - 1), "reasons": reasons}


def _assess(row, identity, category, as_of):
    review = row.get("review") if isinstance(row.get("review"), dict) else {}
    quote_at = _time(row.get("quote_at") or row.get("observed_at"))
    close_at = _time(row.get("close_at") or row.get("trade_close_at"))
    opened_at = _time(row.get("trade_open_at") or row.get("open_at"))
    reviewed_at = _time(review.get("reviewed_at"))
    probability, confidence = _probability(review.get("probability")), _probability(review.get("confidence"))
    evidence, publishers = _evidence(review, row, reviewed_at, as_of)
    event = str(row.get("event_key") or "").strip().casefold()
    groups = _groups(row)
    reasons = []
    if identity[0] not in VENUES:
        reasons.append("venue_unsupported")
    active = row.get("active")
    status = str(row.get("market_status") or "").casefold()
    terminal = {"closed", "settled", "finalized", "resolved", "halted", "inactive", "pending"}
    if (active is False or status in terminal or (active is not True and status not in {"active", "open", "trading"})
            or (opened_at is not None and opened_at > as_of) or row.get("closed") is True):
        reasons.append("market_open_not_verified")
    quote_available = _time(row["quote_available_at"]) if row.get("quote_available_at") is not None else quote_at
    if quote_at is None or quote_available is None or not as_of - MAX_QUOTE_AGE <= quote_at <= quote_available <= as_of:
        reasons.append("quote_not_fresh")
    if close_at is None:
        reasons.append("maturity_unknown")
    elif not MIN_TO_CLOSE <= close_at - as_of <= MAX_TO_CLOSE:
        reasons.append("maturity_outside_window")
    if not event:
        reasons.append("event_identity_missing")
    qualified_review = review.get("status") == "validated" and probability is not None
    if not qualified_review:
        reasons.append("validated_review_missing")
    if reviewed_at is None or not as_of - MAX_REVIEW_AGE <= reviewed_at <= as_of:
        reasons.append("review_not_fresh")
    holdout_qualified = qualified_review and review.get("confidence") == "holdout_qualified"
    if qualified_review and not holdout_qualified and (confidence is None or confidence < MIN_CONFIDENCE):
        reasons.append("review_confidence_insufficient")
    supplied_sources = review.get("independent_source_count")
    if isinstance(supplied_sources, int) and not isinstance(supplied_sources, bool):
        publishers = min(publishers, supplied_sources)
    if len(evidence) < MIN_EVIDENCE or publishers < MIN_EVIDENCE:
        reasons.append("independent_evidence_insufficient")
    if row.get("rules_verified") is not True:
        reasons.append("rules_not_verified")
    if not _url(row.get("url")):
        reasons.append("market_link_missing")
    offers = [_offer(row, probability, side) for side in SIDES] if probability is not None else []
    offers = [offer for offer in offers if offer is not None]
    offer = max(offers, key=lambda item: (not item["reasons"], item["net_edge"], item["side"] == "Yes"), default=None)
    if offer:
        reasons.extend(offer["reasons"])
    elif probability is not None:
        reasons.append("executable_quote_missing")
    return {"source": identity[0], "key": identity[1], "market_key": identity[1], "title": str(row.get("title") or identity[1]),
            "url": _url(row.get("url")), "category": category, "event_key": event or None, "risk_groups": list(groups),
            "quote_at": quote_at.isoformat() if quote_at else None, "close_at": close_at.isoformat() if close_at else None,
            "reviewed_at": reviewed_at.isoformat() if reviewed_at else None, "probability": _as_float(probability),
            "confidence": _as_float(confidence), "confidence_label": "holdout_qualified" if holdout_qualified else None,
            "independent_source_count": max(0, publishers), "evidence": evidence,
            "maturity_week": _maturity(close_at) if close_at else None, "reason_codes": reasons,
            **{name: (_as_float(offer[name]) if name != "side" else offer[name]) if offer else None for name in (
                "side", "side_probability", "venue_quote", "spread", "entry_price", "limit_price", "net_edge", "expected_pnl")}}


def _settlement(position, supplied, as_of):
    opened = _time(position["opened_at"])
    candidates = set()
    for row in supplied:
        resolved = _time(row.get("resolved_at"))
        evidence = _url(row.get("evidence_url") or row.get("url"))
        outcome = str(row.get("outcome") or row.get("resolved_outcome") or "").capitalize()
        if resolved and opened < resolved <= as_of and evidence and outcome in {*SIDES, "Void"}:
            candidates.add((outcome, resolved, evidence))
    if len({outcome for outcome, _, _ in candidates}) != 1:
        return None
    outcome, resolved, evidence = min(candidates, key=lambda item: (item[1], item[2]))
    status = "void" if outcome == "Void" else "won" if outcome == position["side"] else "lost"
    entry_price = _decimal(position["entry_price"])
    payout = STAKE if status == "void" else (STAKE / entry_price).quantize(CASH_PRECISION, rounding=ROUND_DOWN) if status == "won" else Decimal("0.00")
    return {**position, "status": status, "settled_at": resolved.isoformat(), "resolved_outcome": outcome,
            "settlement_url": evidence, "payout": float(payout), "realized_pnl": float(payout - STAKE)}


def _ledger(ledger, as_of):
    positions = {}
    for row in ledger:
        if not isinstance(row, dict):
            raise ValueError("Every virtual ledger row must be an object")
        identity = _key(row)
        opened = _time(row.get("opened_at"))
        status = row.get("status")
        if opened is not None and opened > as_of:
            continue
        entry = _decimal(row.get("entry_price"))
        pos_id = row.get("position_id") or row.get("id")
        if (not identity or not opened or not pos_id or _decimal(row.get("stake")) != STAKE or entry is None
                or not PRICE_MIN <= entry <= PRICE_MAX or row.get("side") not in SIDES or status not in FINAL_STATUSES | {"open"}
                or not row.get("slot_id") or not row.get("category") or not row.get("event_key") or not row.get("maturity_week")):
            raise ValueError("Virtual ledger violates the Zeta position contract")
        if status in FINAL_STATUSES:
            settled = _time(row.get("settled_at"))
            if settled is None or not opened < settled:
                raise ValueError("Virtual ledger has an invalid settlement time")
            if settled > as_of:
                row = {**row, "status": "open", "payout": None, "realized_pnl": None}
            else:
                outcome = row.get("resolved_outcome")
                verified = _settlement(row, [{"outcome": outcome, "resolved_at": settled, "url": row.get("settlement_url")}], as_of)
                if not verified or verified["status"] != status or _decimal(verified["payout"]) != _decimal(row.get("payout")):
                    raise ValueError("Virtual ledger payout conflicts with official outcome")
                row = verified
        if pos_id in positions:
            old = positions[pos_id]
            fields = ("source", "key", "opened_at", "slot_id", "stake", "entry_price", "side", "event_key", "maturity_week")
            if any(row.get(name) != old.get(name) for name in fields) or (
                    row["status"] in FINAL_STATUSES and old["status"] in FINAL_STATUSES
                    and (row["status"], row.get("payout")) != (old["status"], old.get("payout"))):
                raise ValueError("Virtual ledger has conflicting position revisions")
            if old["status"] in FINAL_STATUSES:
                continue
        positions[pos_id] = row
    return positions


def _new_position(decision, slot, as_of):
    position = {field: decision[field] for field in ("source", "key", "title", "url", "category", "side", "event_key", "risk_groups",
                                                    "maturity_week", "close_at", "quote_at", "entry_price", "limit_price", "net_edge",
                                                    "expected_pnl", "venue_quote", "probability", "side_probability", "confidence",
                                                    "reviewed_at", "confidence_label", "independent_source_count", "evidence")}
    identity = _position_id(slot, decision["source"], decision["key"])
    return {**position, "position_id": identity, "id": identity, "slot_id": slot,
            "status": "open", "opened_at": as_of.isoformat(), "stake": float(STAKE), "virtual_shares": float(STAKE / _decimal(decision["entry_price"])),
            "execution_basis": "hypothetical_ask_with_cost_allowances", "paper_only": True}


def _quality_rows(candidates, as_of):
    by_identity = defaultdict(list)
    excludes = Counter()
    for row in candidates:
        if not isinstance(row, dict) or not _key(row):
            excludes["market_identity_missing"] += 1
            continue
        category = normalize_category_id(row.get("category"))
        if not category:
            excludes["category_out_of_scope"] += 1
            continue
        quote_at = _time(row.get("quote_at") or row.get("observed_at"))
        review = row.get("review") if isinstance(row.get("review"), dict) else {}
        review_at = _time(review.get("reviewed_at"))
        earliest = datetime.min.replace(tzinfo=timezone.utc)
        rank = (quote_at if quote_at and quote_at <= as_of else earliest, review_at if review_at and review_at <= as_of else earliest)
        by_identity[_key(row)].append((rank, row, category))
    decisions = []
    for identity, available in sorted(by_identity.items()):
        latest_rank = max(entry[0] for entry in available)
        freshest = [entry for entry in available if entry[0] == latest_rank]
        _, row, category = min(freshest, key=lambda entry: (entry[2], json.dumps(entry[1], sort_keys=True, default=str)))
        decision = _assess(row, identity, category, as_of)
        if any(other != row for _, other, _ in freshest):
            decision["reason_codes"].append("conflicting_candidate_snapshot")
        decisions.append(decision)
        excludes["duplicate_contract_snapshot"] += len(available) - 1
    return decisions, {name: count for name, count in sorted(excludes.items()) if count}


def _result_policy():
    return {"version": POLICY_VERSION, "starting_bankroll": float(STARTING_BANKROLL), "stake": float(STAKE),
            "reserve": float(RESERVE), "daily_cap": float(DAY_CAP), "open_cap": float(OPEN_CAP),
            "category_cap": float(CATEGORY_CAP), "event_cap": float(EVENT_CAP), "group_cap": float(GROUP_CAP),
            "maturity_week_cap": float(MATURITY_CAP), "coverage_target": TARGET, "min_evidence_sources": MIN_EVIDENCE,
            "minimum_confidence": float(MIN_CONFIDENCE), "minimum_edge": float(MIN_EDGE), "maximum_spread": float(MAX_SPREAD),
            "minimum_close_hours": MIN_TO_CLOSE.total_seconds() / 3600, "maximum_close_days": MAX_TO_CLOSE.days,
            "fee_allowance": float(FEE_ALLOWANCE), "slippage_allowance": float(SLIPPAGE_ALLOWANCE),
            "quote_max_age_hours": MAX_QUOTE_AGE.total_seconds() / 3600,
            "review_max_age_hours": MAX_REVIEW_AGE.total_seconds() / 3600,
            "entry_method": "Virtual best ask plus fixed probability-point allowances, bounded by the maximum positive-edge price.",
            "payout_method": "Settled only from an official outcome. Open stakes are carried at cost."}


def evaluate_portfolio(candidates: Iterable[dict], ledger: Iterable[dict] = (), *, as_of, slot_id=None,
                       resolutions: Iterable[dict] = (), processed_slots: Iterable[str] = ()) -> dict:
    """Evaluate one virtual portfolio slot. Callers persist returned positions by position ID."""
    now = _time(as_of)
    if now is None:
        raise ValueError("Zeta requires an offset-aware as_of time")
    slot = str(slot_id).strip() if slot_id is not None else now.replace(hour=now.hour // 6 * 6, minute=0, second=0, microsecond=0).isoformat()
    if not slot or len(slot) > 160 or "\0" in slot:
        raise ValueError("Invalid Zeta slot ID")
    state = _ledger(ledger, now)
    same_slot = {_key(position): position for position in state.values() if position["slot_id"] == slot}
    replay = bool(same_slot or slot in set(processed_slots))
    known = defaultdict(list)
    for outcome in resolutions:
        if isinstance(outcome, dict) and (identity := _key(outcome)):
            known[identity].append(outcome)
    settlements = []
    for position_id, position in sorted(state.items()):
        if position["status"] == "open" and (settled := _settlement(position, known[_key(position)], now)):
            settlements.append(settled)
            state[position_id] = settled
    state_values = list(state.values())
    open_positions = [position for position in state_values if position["status"] == "open"]
    realized = [position for position in state_values if position["status"] in FINAL_STATUSES]
    settled_payout = sum((_decimal(position["payout"]) for position in realized), Decimal("0.00"))
    cash = STARTING_BANKROLL - STAKE * len(state_values) + settled_payout
    day_spend = STAKE * sum(_time(position["opened_at"]).date() == now.date() for position in state_values)
    exposure = STAKE * len(open_positions)
    global_capacity = 0 if replay else max(0, int(min(cash - RESERVE, OPEN_CAP - exposure, DAY_CAP - day_spend) // STAKE))
    event_exposure = Counter(position["event_key"] for position in open_positions)
    category_exposure = Counter(position["category"] for position in open_positions)
    group_exposure = Counter(group for position in open_positions for group in _groups(position))
    maturity_exposure = Counter(position["maturity_week"] for position in open_positions)
    used_markets = {_key(position) for position in state_values}
    decisions, excluded = _quality_rows(candidates, now)
    eligible = sum(not decision["reason_codes"] for decision in decisions)
    approvals, new_positions = 0, []
    for decision in sorted(decisions, key=lambda item: (item["reason_codes"] != [], -(item["net_edge"] if item["net_edge"] is not None else -1),
                                                       -(item["confidence"] or 0), item["source"], item["key"])):
        identity = _key(decision)
        reason = decision["reason_codes"]
        event, category, maturity = decision["event_key"], decision["category"], decision["maturity_week"]
        groups = decision["risk_groups"]
        position = same_slot.get(identity)
        status, action = "rejected", "pass"
        if position:
            status, action = "already_processed", "paper_enter"
            reason.append("slot_position_already_recorded")
            approvals += 1
        elif not reason:
            risk_checks = (
                (replay, "slot_already_processed"), (identity in used_markets, "market_previously_simulated"),
                (cash - STAKE < RESERVE, "cash_reserve_cap"), (exposure + STAKE > OPEN_CAP, "open_exposure_cap"),
                (day_spend + STAKE > DAY_CAP, "daily_stake_cap"), ((category_exposure[category] + 1) * STAKE > CATEGORY_CAP, "category_cap"),
                ((event_exposure[event] + 1) * STAKE > EVENT_CAP, "event_cap"),
                (any((group_exposure[group] + 1) * STAKE > GROUP_CAP for group in groups), "correlation_group_cap"),
                ((maturity_exposure[maturity] + 1) * STAKE > MATURITY_CAP, "maturity_week_cap"),
            )
            reason.extend(code for failed, code in risk_checks if failed)
            if reason:
                status, action = ("already_processed", "pass") if replay else ("watch", "watch")
            else:
                position = _new_position(decision, slot, now)
                new_positions.append(position)
                used_markets.add(identity)
                cash -= STAKE
                day_spend += STAKE
                exposure += STAKE
                event_exposure[event] += 1
                category_exposure[category] += 1
                group_exposure.update(groups)
                maturity_exposure[maturity] += 1
                status, action = "approved", "paper_enter"
                approvals += 1
        decision.update(status=status, action=action, position_id=(position.get("position_id") or position.get("id")) if position else None,
                        reason=reason[0] if reason else "positive_edge_within_caps", stake=float(STAKE) if position else None)
        decision["factors"] = [{"name": name, "value": decision[field], "unit": unit} for name, field, unit in (
            ("Model probability", "probability", "probability"), ("Observed ask", "venue_quote", "USD"),
            ("Quoted spread", "spread", "probability"), ("Net edge", "net_edge", "probability"),
            ("Expected virtual P&L", "expected_pnl", "USD"), ("Independent publishers", "independent_source_count", "count"),
        ) if decision[field] is not None]
    analyzed = len(decisions)
    rate = approvals / analyzed if analyzed else None
    won = sum(position["status"] == "won" for position in realized)
    lost = sum(position["status"] == "lost" for position in realized)
    void = len(realized) - won - lost
    total_positions = len(state_values) + len(new_positions)
    settled_stake = STAKE * len(realized)
    pnl = settled_payout - settled_stake
    reserved_cash = max(Decimal("0"), min(cash, RESERVE))
    return {"status": "already_processed" if replay else "ready", "as_of": now.isoformat(), "slot_id": slot, "paper_only": True,
            "policy": _result_policy(),
            "portfolio": {"cash": float(cash), "reserved_cash": float(reserved_cash),
                          "available_cash": float(max(Decimal("0"), cash - reserved_cash)), "open_exposure": float(exposure),
                          "marked_equity": float(cash + exposure), "equity_basis": "open_stakes_at_cost",
                          "open_positions": len(open_positions) + len(new_positions),
                          "daily_staked": float(day_spend), "realized_pnl": float(pnl)},
            "coverage": {"analyzed": analyzed, "eligible": eligible, "approved": approvals, "approved_rate": rate,
                         "eligible_rate": eligible / analyzed if analyzed else None, "target": TARGET,
                         "meets_target": rate is not None and rate >= TARGET,
                         "target_status": "no_denominator" if rate is None else "met" if rate >= TARGET else "unmet",
                         "required_approvals": ceil(analyzed * TARGET), "approval_shortfall": max(0, ceil(analyzed * TARGET) - approvals),
                         "max_new_positions_by_global_caps": global_capacity,
                         "approval_upper_bound": approvals if replay else min(eligible, global_capacity),
                         "reason_counts": dict(sorted(Counter(code for item in decisions for code in item["reason_codes"]).items())),
                         "excluded_counts": excluded},
            "performance": {"settled": len(realized), "wins": won, "losses": lost, "voids": void, "win_rate_denominator": won + lost,
                            "win_rate": won / (won + lost) if won + lost else None, "realized_pnl": float(pnl),
                            "total_positions": total_positions, "total_staked": float(STAKE * total_positions),
                            "settled_stake": float(settled_stake), "settled_payout": float(settled_payout),
                            "settled_roi": float(pnl / settled_stake) if settled_stake else None},
            "decisions": decisions, "new_positions": new_positions, "settlements": settlements,
            "ledger": [*state_values, *new_positions]}
