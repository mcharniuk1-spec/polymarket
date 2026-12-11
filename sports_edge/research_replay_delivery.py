"""Assemble the public, paper-only replay decision brief from dated evidence."""

from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from urllib.parse import urlsplit

from .research_insights import _number
from .research_learning import _article_index, _exact_timestamp, _probability
from .research_replay_book import MAX_QUOTE_AGE, SETTLED, VENUES, _known, _offer

RANK_LIMIT = 120
OUTCOME_LIMIT = 8
RECEIPT_LIMIT = 24
NEWS_LIMIT = 10
METHOD = (
    "Rank current forecasts by the best observed side after modeled fee and slippage allowances. "
    "Paper entries and settlements come from the persisted virtual ledger. "
    "Headline links show dated topical evidence. Correlations describe historical co-movement."
)


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _rows(value):
    return (row for row in value if isinstance(row, dict)) if isinstance(value, (tuple, list)) else iter(())


def _url(value):
    if not isinstance(value, str) or len(value) > 2048 or any(ord(char) < 33 for char in value):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password:
            return value
    except ValueError:
        pass
    return None


def _stamp(value):
    parsed = _exact_timestamp(value)
    return parsed.isoformat() if parsed else None


def _identity(row):
    source, key = row.get("source"), row.get("key") or row.get("market_key")
    return (source, str(key)) if source in VENUES and isinstance(key, (str, int)) and key else None


def _link(row, clock):
    url, title = _url(row.get("url")), row.get("title")
    available = _exact_timestamp(row.get("available_at"))
    published = _exact_timestamp(row.get("published_at"))
    observed = _exact_timestamp(row.get("observed_at"))
    reference = published or observed
    if not url or not isinstance(title, str) or not title or not available or not reference:
        return None
    if not reference <= available <= clock:
        return None
    matched = row.get("matched_terms")
    return {"url": url, "title": title[:300], "publisher": row.get("publisher"),
            "published_at": _stamp(published), "available_at": _stamp(available),
            "availability_basis": row.get("availability_basis"),
            "matched_terms": [word[:80] for word in (matched if isinstance(matched, (list, tuple)) else ()) if isinstance(word, str)][:10]}


def _ledger(publication):
    if not publication or publication.get("paper_only", publication.get("virtual_only")) is not True:
        return {}, {}
    primary = {identity: row for row in _rows(publication.get("positions")) if (identity := _identity(row))}
    # Older retained paper reports can put their actual ledger under the portfolio or a legacy wrapper.
    legacy = _mapping(publication.get("legacy"))
    old = [publication.get("legacy_positions"), legacy.get("positions"), legacy.get("ledger"),
           _mapping(publication.get("portfolio")).get("positions")]
    fallback = {identity: row for blob in old for row in _rows(blob) if (identity := _identity(row))}
    return primary, fallback


def _from_ledger(row, identity, now):
    status = row.get("status")
    if status not in SETTLED:
        return None
    opened = _exact_timestamp(row.get("opened_at"))
    clock = _exact_timestamp(row.get("settled_at") or row.get("resolved_at"))
    known = _exact_timestamp(row.get("settlement_available_at") or row.get("label_available_at"))
    if any(moment and moment > now for moment in (opened, clock, known)):
        return None
    if (opened and clock and opened > clock) or (clock and known and clock > known):
        return None
    amounts = {}
    for key in ("stake", "payout", "realized_pnl"):
        public, cents = _number(row.get(key)), row.get(f"{key}_cents")
        if public is not None and type(cents) is int and abs(cents - round(public * 100)) > 0:
            return None
        amounts[key] = round(public * 100) if public is not None else cents if type(cents) is int else None
    stake, payout, pnl = (amounts[key] for key in ("stake", "payout", "realized_pnl"))
    if None in (stake, payout, pnl) or stake <= 0 or payout < 0 or payout - stake != pnl:
        return None
    resolution_url = _url(row.get("evidence_url") or row.get("resolution_url") or row.get("settlement_url"))
    quote = _exact_timestamp(row.get("quote_at"))
    quote_seen = _exact_timestamp(row.get("quote_available_at"))
    quote_known = bool(opened and quote and quote <= (quote_seen or quote) <= opened)
    feature_time = row.get("features_available_at") or row.get("probability_available_at") or row.get("forecast_at")
    feature_at = _exact_timestamp(feature_time)
    features_known = bool(opened and (not feature_time or feature_at and feature_at <= opened))
    features = {str(key)[:80]: numeric for key, value in _mapping(row.get("features")).items()
                if features_known and (numeric := _number(value)) is not None}
    evidence = {field: list({link["url"]: link for article in _rows(row.get(field))
                            if opened and (link := _link(article, opened))}.values())[:5]
                for field in ("news_links", "evidence")}
    edge = _number(row.get("edge", row.get("net_edge")))
    return {"source": identity[0], "key": identity[1], "status": status, "title": row.get("title") or identity[1],
            "url": _url(row.get("url")), "side": row.get("side"), "category": row.get("category"),
            "opened_at": _stamp(opened), "settled_at": _stamp(clock), "resolved_at": _stamp(clock),
            "resolution_url": resolution_url, "evidence_url": resolution_url, "official_outcome": row.get("official_outcome") or row.get("resolved_outcome"),
            "stake": stake / 100, "payout": payout / 100, "realized_pnl": pnl / 100,
            "entry_price": _probability(row.get("entry_price")), "entry_basis": row.get("entry_basis"),
            "quote_at": _stamp(quote) if quote_known else None,
            "quote_available_at": _stamp(quote_seen) if quote_known else None,
            "quote_source": row.get("quote_source") if quote_known else None,
            "probability": _probability(row.get("probability")) if features_known else None,
            "side_probability": _probability(row.get("side_probability")) if features_known else None,
            "probability_source": row.get("probability_source") if features_known else None,
            "edge": edge if features_known else None, "net_edge": edge if features_known else None,
            "features": features, "quant_series": row.get("quant_series") if features_known else None,
            "news_contribution_pp": _number(row.get("news_contribution_pp")) if features_known and evidence["news_links"] else None,
            "coverage_experiment_only": row.get("coverage_experiment_only"), **evidence}


def _settled(primary, fallback, publication, now):
    persisted = {identity: (fact, "replay") for identity, row in primary.items()
                 if (fact := _from_ledger(row, identity, now))}
    for identity, row in fallback.items():
        fact = _from_ledger(row, identity, now)
        same_status = identity not in primary or primary[identity].get("status") == row.get("status")
        if fact and identity not in persisted and same_status:
            persisted[identity] = fact, "legacy"
    results = [dict(row, source_ledger=source) for row, source in persisted.values()]
    winning = sorted((row for row in results if row["realized_pnl"] > 0),
                     key=lambda row: (-row["realized_pnl"], row["source"], row["key"]))
    losing = sorted((row for row in results if row["realized_pnl"] < 0),
                    key=lambda row: (row["realized_pnl"], row["source"], row["key"]))
    source = {source for _, source in persisted.values()}
    header = _mapping(publication.get("summary"))
    covered = len(results)
    expected = header.get("settled")
    partial = (type(expected) is int and expected > covered)
    return {"status": "partial" if partial else "ready" if covered else "unavailable", "count": covered,
            "published_count": expected if type(expected) is int else None,
            "best": winning[:OUTCOME_LIMIT], "worst": losing[:OUTCOME_LIMIT],
            "source": "replay_and_legacy" if len(source) > 1 else next(iter(source), None),
            "wins": sum(row["status"] == "won" for row in results), "losses": sum(row["status"] == "lost" for row in results),
            "flat": covered - len(winning) - len(losing),
            "official_source_count": sum(bool(row["resolution_url"]) for row in results)}


def _supplied_offer(row, known, now):
    """Use a persisted runner assessment when its quote and arithmetic are coherent."""
    side = str(row.get("side") or "").casefold()
    entry, probability = _probability(row.get("entry_price")), _probability(row.get("probability"))
    side_probability, edge = _probability(row.get("side_probability")), _number(row.get("net_edge"))
    close = _exact_timestamp(row.get("close_at") or row.get("trade_close_at"))
    opened = _exact_timestamp(row.get("trade_open_at") or row.get("open_at"))
    market_state = str(row.get("market_status") or "").casefold()
    if (known is None or now - known[0] > MAX_QUOTE_AGE or close is None or close <= now
            or side not in {"yes", "no"} or entry is None or probability is None
            or (opened and opened > now) or market_state in {"closed", "halted", "resolved", "settled", "finalized", "pending"}
            or row.get("book_executable") is False or row.get("active") is False or row.get("closed") is True):
        return None
    expected = probability if side == "yes" else 1 - probability
    if edge is None or abs(edge - (expected - entry)) > 1e-6:
        return None
    if side_probability is not None and abs(side_probability - expected) > 1e-6:
        return None
    return {"side": side, "side_probability": expected, "net_edge": edge, "entry_price": entry,
            "nonpositive_edge": edge <= 0}


def _rank(ranked, positions, now):
    output = {}
    clocks = {}
    for row in _rows(ranked):
        identity = _identity(row)
        quoted = _exact_timestamp(row.get("quote_at"))
        available = _exact_timestamp(row.get("quote_available_at") or row.get("available_at"))
        forecast = _exact_timestamp(row.get("forecast_at") or row.get("probability_available_at"))
        assessed = forecast or available or quoted
        if not identity or any(moment and moment > now for moment in (quoted, available, forecast)):
            continue
        old = positions.get(identity, {})
        opened = _exact_timestamp(old.get("opened_at"))
        ledger_status = old.get("status") if opened and opened <= now else None
        if ledger_status in SETTLED or row.get("mark_only"):
            continue
        known = _known(row, now)
        offer, why = _offer(row, row.get("category"), known, now) if known else (None, "no_known_quote_clock")
        offer = offer or _supplied_offer(row, known, now)
        status = "open" if ledger_status == "open" else "watch"
        reason = row.get("decision_reason") or row.get("reason") or (why if not offer else None)
        if not reason:
            reason = "persisted_paper_position" if status == "open" else "nonpositive_modeled_edge" if offer and offer["nonpositive_edge"] else "no_persisted_paper_entry"
        linked = {link["url"]: link for article in _rows(row.get("news_links"))
                  if assessed and (link := _link(article, assessed))}
        links = list(linked.values())[:5]
        feature_at = _exact_timestamp(row.get("features_available_at"))
        features_known = feature_at is None or assessed is not None and feature_at <= assessed
        quant = row.get("quant_series") if features_known else None
        evidence_count = len(links) + int(bool(quant))
        close = _exact_timestamp(row.get("close_at") or row.get("trade_close_at"))
        features = _mapping(row.get("features"))
        move = _number(row.get("quote_move", features.get("odds_short"))) if known and features_known else None
        quote = _probability(row.get("quote")) if known else None
        venue = _probability(row.get("venue_probability")) if known else None
        result = {"source": identity[0], "key": identity[1], "title": row.get("title") or identity[1],
                  "url": _url(row.get("url")), "category": row.get("category"), "event_key": row.get("event_key"),
                  "close_at": _stamp(close), "quote_at": _stamp(quoted), "quote_available_at": _stamp(available),
                  "forecast_at": _stamp(forecast), "probability": _probability(row.get("probability")), "status": status,
                  "reason": str(reason)[:160], "news_links": links, "quant_series": quant, "evidence_count": evidence_count,
                  "assessment_status": row.get("status"), "features": features if features_known else {},
                  "probability_source": row.get("probability_source"), "probability_source": row.get("probability_source"),
                  "quote": quote if quote is not None else venue,
                  "venue_probability": venue if venue is not None else quote,
                  "quote_move": move if move is not None and -1 <= move <= 1 else None,
                  "news_contribution_pp": _number(row.get("news_contribution_pp")) if links and features_known else None,
                  "side": offer.get("side") if offer else old.get("side") if status == "open" else None,
                  "side_probability": offer.get("side_probability") if offer else None,
                  "net_edge": offer.get("net_edge") if offer else None, "entry_price": offer.get("entry_price") if offer else None,
                  "paper_side": old.get("side") if status == "open" else None,
                  "paper_entry_price": _probability(old.get("entry_price")) if status == "open" else None,
                  "stake": _number(old.get("stake")) if status == "open" else None,
                  **{field: _probability(row.get(field)) if known else None for field in ("yes_ask", "no_ask", "yes_bid", "no_bid")}}
        version = assessed.isoformat() if assessed else ""
        if identity not in clocks or version > clocks[identity]:
            output[identity] = result
            clocks[identity] = version
    return sorted(output.values(), key=lambda row: (row["net_edge"] is None, -(row["net_edge"] or 0),
                                                     -row["evidence_count"], row["source"], row["key"]))


def _news(ranked, news, now):
    links = {}
    for row in ranked:
        for article in row["news_links"]:
            by_article = links.setdefault(article["url"], {**article, "market_count": 0, "events": {}})
            group = (row["source"], row.get("event_key") or row["key"])
            by_article["market_count"] += 1
            by_article["events"].setdefault(group, {field: row[field] for field in ("source", "key", "title", "url")})
    _, indexed = _article_index([row for row in _rows(news) if row.get("source")], now)
    daily = [article for article in indexed if article["available"].date() == now.date() and _url(article.get("url"))]
    publishers = Counter(article["publisher"] for article in daily if article["publisher"])
    columns = {"linked_articles": len(links), "linked_markets": sum(bool(row["news_links"]) for row in ranked),
               "available": len(daily), "publishers": dict(publishers), "publisher_count": len(publishers)}
    for article in daily:
        link = _link(article, now)
        if link and link["url"] not in links:
            links[link["url"]] = {**link, "market_count": 0, "events": {}}
    rows = sorted(links.values(), key=lambda row: (len(row["events"]), row["available_at"], row["url"]), reverse=True)
    return columns, [{**{key: value for key, value in row.items() if key != "events"},
                      "event_count": len(row["events"]), "linked_markets": list(row["events"].values())[:5],
                      "basis": "linked_headline" if row["events"] else "observed_timing"} for row in rows[:NEWS_LIMIT]]


def _receipt_clock(row):
    clock = _exact_timestamp(row.get("as_of") or row.get("slot_at") or row.get("scheduled_at") or row.get("created_at") or row.get("hour"))
    if clock or not row.get("date"):
        return clock
    try:
        day = date.fromisoformat(row["date"])
        return datetime(day.year, day.month, day.day, row.get("hour", 0), tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _receipt(row):
    fields = ("reviewed", "forecasted", "placed", "settled", "reason", "slot_id", "date", "hour", "workflow",
              "id", "name", "news", "quantitative", "prediction", "status", "conclusion", "publication",
              "reported_news", "matched_news")
    return {"as_of": _stamp(_receipt_clock(row)) if row.get("hour") is not None else
            _stamp(row.get("as_of") or row.get("slot_at") or row.get("scheduled_at") or row.get("created_at")),
            "kind": row.get("kind") or row.get("status"),
            "run_url": _url(row.get("run_url") or row.get("html_url") or row.get("url")),
            **{name: row[name] for name in fields if name in row}}


def _receipts(rounds, audit, now):
    groups = defaultdict(list)
    for row in rounds:
        kind = str(row.get("kind", "")).casefold()
        receipt = _receipt(row)
        if kind in {"published hourly scan", "hourly public collection"} and receipt["run_url"]:
            groups["observed"].append(row)
        elif "stored forecast" in kind or "retrospective" in kind:
            groups["retrospective"].append(row)
    output = {"status": audit.get("status") or ("ready" if audit else "archive_only" if groups else "unavailable"),
              "coverage": _mapping(audit.get("coverage"))}
    for kind in ("observed", "missing", "retrospective", "runs"):
        explicit = audit.get(kind)
        payload = explicit.get("rows") if isinstance(explicit, dict) else explicit
        rows = list(_rows(payload)) if isinstance(payload, (list, tuple)) else groups[kind]
        eligible = [row for row in rows if (clock := _receipt_clock(row)) is None or clock <= now]
        eligible.sort(key=lambda row: _stamp(_receipt_clock(row)) or "", reverse=True)
        reported = explicit.get("count") if isinstance(explicit, dict) else audit.get(kind + "_count")
        if type(explicit) is int:
            reported = explicit
        count = len(eligible) if kind != "missing" or explicit is not None else None
        if type(reported) is int and reported >= 0:
            count = max(len(eligible), reported - (len(rows) - len(eligible)))
        output[kind] = {"count": count, "rows": [_receipt(row) for row in eligible[:RECEIPT_LIMIT]]}
    return output


def _daily(rounds, ranked, news, correlations, now):
    today = [row for row in rounds if _exact_timestamp(row.get("as_of")).date() == now.date()]
    current = [row for row in ranked if (clock := _exact_timestamp(row["quote_at"])) and clock.date() == now.date()]
    venues = Counter()
    for row in today:
        venues.update({source: count for source, count in _mapping(row.get("source_counts")).items() if type(count) is int})
    if not venues:
        venues.update(row["source"] for row in current)
    totals = {field: sum(row[field] for row in today if type(row.get(field)) is int)
              for field in ("reviewed", "forecasted", "placed", "settled")}
    if not today:
        totals["reviewed"] = len(current)
        totals["forecasted"] = sum(row["probability"] is not None for row in current)
    moves = sorted((row for row in current if row["quote_move"] is not None),
                   key=lambda row: (-abs(row["quote_move"]), row["source"], row["key"]))[:5]
    market = {"status": "ready" if today or current else "unavailable", **totals, "round_count": len(today),
              "venues": dict(venues), "categories": dict(Counter(row["category"] for row in current if row["category"])),
              "moves": [{field: row[field] for field in ("source", "key", "title", "url", "quote_at", "quote", "quote_move")} for row in moves],
              "narrative": "Daily round totals count repeat reviews. Odds moves compare dated quotes." if today else
              "Latest same-day quotes are shown. No daily collection receipt is available." if current else "No dated market receipt for this UTC date."}
    news = {**news, "status": "ready" if news["available"] or news["linked_articles"] else "unavailable",
            "narrative": "Linked headlines share dated topical evidence. Timing-only items show recent observations."}
    quant = _mapping(correlations.get("daily") or correlations.get("daily_summary"))
    has_series = bool(quant.get("series_usable") or quant.get("latest"))
    quant = {"status": "ready" if has_series else "unavailable",
             "narrative": "Latest completed daily observations may have different publication dates by source." if has_series
             else "No separate daily quantitative summary is available.", **quant}
    return {"status": "ready" if market["status"] == "ready" or news["status"] == "ready" or quant["status"] == "ready" else "unavailable",
            "date": now.date().isoformat(), "market": market, "news": news, "quantitative": quant}


def decision_report(publication, ranked, news, correlations, workflow_audit, *, as_of):
    """Return a bounded public overview. The caller supplies source records and the cutoff."""
    now = _exact_timestamp(as_of)
    if not now:
        raise ValueError("An exact report clock is required")
    publication, correlations, audit = map(_mapping, (publication, correlations, workflow_audit))
    publication_at = _exact_timestamp(publication.get("as_of"))
    if (publication_at and publication_at > now) or publication.get("paper_only", publication.get("virtual_only")) is False:
        publication = {}
    primary, legacy = _ledger(publication)
    round_rows = [row for row in _rows(publication.get("rounds"))
                  if (clock := _exact_timestamp(row.get("as_of"))) and clock <= now]
    rank = _rank(ranked, {**legacy, **primary}, now)
    settled = _settled(primary, legacy, publication, now)
    news_counts, headlines = _news(rank, news, now)
    daily = _daily(round_rows, rank, news_counts, correlations, now)
    return {"schema": 1, "as_of": now.isoformat(), "paper_only": True,
            "status": "ready" if rank or round_rows or settled["count"] or headlines or daily["status"] == "ready" else "unavailable",
            "summary": _mapping(publication.get("summary")), "model": _mapping(publication.get("model")),
            "analysis_method": METHOD, "correlations": correlations,
            "ranked": {"status": "ready" if rank else "unavailable", "count": len(rank),
                       "open_count": sum(row["status"] == "open" for row in rank), "rows": rank[:RANK_LIMIT]},
            "settled": settled, "daily": daily, "receipts": _receipts(round_rows, audit, now),
            "top_news": {"status": "ready" if headlines else "unavailable", "rows": headlines},
            "limitations": ["Ranked watch rows carry forecasts and may lack executable quotes or a paper entry.",
                            "Settled ranks cover positions with compatible persisted dollar amounts. Unpublished positions can limit coverage.",
                            "An unknown missing-receipt count means the expected schedule was unavailable."]}
